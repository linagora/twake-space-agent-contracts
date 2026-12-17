"""mail.email.label.v1: a label of the user put on emails of theirs, or taken off, one email at a
time or several at once."""

from typing import Annotated, Self

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from twake_space_agent_contracts.caller import CallerDependency, User
from twake_space_agent_contracts.mail import EXAMPLE_ID, EmailId, email_named
from twake_space_agent_contracts.mail.batch import OTHER_ID, EmailIds, for_several, in_one_call
from twake_space_agent_contracts.mail.keywords import (
    OUTCOMES,
    KeywordChanges,
    change_all,
    change_one,
)
from twake_space_agent_contracts.mail.tmail import JMAP_ID, OwnLabel, OwnLabels, TMail
from twake_space_agent_contracts.previews import Language, Previewing, one_line, quoted


class LabelRef(BaseModel):
    """One of the user's own labels, and whether it goes on or off: exactly one of label_id and
    label_name."""

    model_config = ConfigDict(
        extra="forbid",
        # So that the gateway, which checks each body against the document, refuses the others too
        json_schema_extra={"oneOf": [{"required": ["label_id"]}, {"required": ["label_name"]}]},
    )

    # Left out rather than null: the document does not offer null
    label_id: (
        Annotated[
            str,
            Field(pattern=JMAP_ID, description="The id of the label, as list_labels gives it."),
        ]
        | SkipJsonSchema[None]
    ) = None
    label_name: (
        Annotated[
            str,
            Field(
                min_length=1,
                max_length=255,
                description="The name of the label, whatever its case, such as Clients.",
            ),
        ]
        | SkipJsonSchema[None]
    ) = None
    applied: bool = Field(
        description="True to put the label on the emails, false to take it off them."
    )

    @model_validator(mode="after")
    def _exactly_one(self) -> Self:
        if (self.label_id is None) == (self.label_name is None):
            raise PydanticCustomError("exactly_one", "give exactly one of label_id and label_name")
        return self

    def label(self, labels: OwnLabels) -> OwnLabel:
        """The one of the user's own labels it names."""
        if self.label_id is not None:
            return labels.with_id(self.label_id)
        assert self.label_name is not None
        return labels.named(self.label_name)


class LabelEmails(LabelRef):
    """Emails of the user, and a label of theirs."""

    email_ids: EmailIds


class Labeled(BaseModel):
    """An email of the user, and the label put on it or taken off it."""

    email_id: str
    label_id: str
    label_name: str
    applied: bool


class LabeledEmails(KeywordChanges):
    """Emails of the user, the label put on them or taken off them, and what became of each."""

    label_id: str
    label_name: str
    applied: bool


# What a preview tells the owner, in each language, for one email: putting the label, taking it off
_LABEL: dict[Language, tuple[str, str]] = {
    "fr": (
        "Étiqueter {email} : il reçoit l'étiquette {label}",
        "Retirer l'étiquette {label} {email}",
    ),
    "en": ("Label {email}: it gets the label {label}", "Remove the label {label} from {email}"),
}
# And for that many emails
_LABEL_SEVERAL: dict[Language, tuple[tuple[str, str], tuple[str, str]]] = {
    "fr": (
        (
            "Étiqueter 1 mail : il reçoit l'étiquette {label}",
            "Étiqueter {count} mails : ils reçoivent l'étiquette {label}",
        ),
        (
            "Retirer l'étiquette {label} de 1 mail",
            "Retirer l'étiquette {label} de {count} mails",
        ),
    ),
    "en": (
        (
            "Label 1 email: it gets the label {label}",
            "Label {count} emails: they get the label {label}",
        ),
        (
            "Remove the label {label} from 1 email",
            "Remove the label {label} from {count} emails",
        ),
    ),
}


def _quoted(label: OwnLabel, language: Language) -> str:
    return quoted(one_line(label.display_name), language)


def router(tmail: TMail, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/mail/emails", tags=["mail.email.label.v1"])

    @routes.post(
        "/{email_id}/labels",
        operation_id="label_email",
        summary="Put a label of the user on an email of theirs, or take it off",
        description=(
            "Puts one of the user's labels on an email of the user you act for, or takes it off "
            "with applied=false, and leaves their other labels and marks alone. "
            f"{for_several('label_emails', 'label_email')} Name the label by label_id, its id as "
            "list_labels gives it, or by label_name, its name whatever its case: a name that "
            "several of their labels have is refused, and you ask the user which one they mean. "
            "A label the user does not have is answered label_not_found: create_label makes it. "
            "The label can be taken off again. Example, for an email that list_emails gave with "
            f"the id {EXAMPLE_ID}, to put the user's label named Clients on it: "
            f'email_id={EXAMPLE_ID}, body={{"label_name": "Clients", "applied": true}}.'
        ),
        response_model=Labeled,
        # The label can be taken off: the owner's consent to write in Mail covers it. It tells
        # what it would do, for when the owner is asked.
        openapi_extra={"x-twake-risk": "low", "x-twake-preview": True},
    )
    async def label_email(
        email_id: EmailId,
        body: LabelRef,
        user: Annotated[User, Depends(caller)],
        preview: Previewing,
    ) -> Labeled | JSONResponse:
        placement = await tmail.placement(user, email_id)
        label = body.label(await tmail.labels(user))

        def summary(language: Language) -> str:
            email = email_named(placement, language)
            if language == "fr" and not body.applied:
                # "de le mail" is "du mail"
                email = "du " + email.removeprefix("le ")
            return _LABEL[language][not body.applied].format(
                email=email, label=_quoted(label, language)
            )

        patch = {f"keywords/{label.keyword}": True if body.applied else None}
        change = [label.id, label.display_name, body.applied]
        previewed = await change_one(
            tmail, user, placement, patch, frozenset({label.keyword}), change, summary, preview
        )
        return previewed or Labeled(
            email_id=email_id,
            label_id=label.id,
            label_name=label.display_name,
            applied=body.applied,
        )

    @routes.post(
        "/labels",
        operation_id="label_emails",
        summary="Put a label of the user on several emails of theirs, or take it off, in one call",
        description=(
            "Puts one of the user's labels on several emails of the user you act for in one "
            "call, or takes it off them with applied=false, and leaves their other labels and "
            f"marks alone: to label several emails, {in_one_call('label_email')}. Name the label "
            "as label_email does, by label_id or by label_name. A label the user does not have "
            f"is answered label_not_found, and no email changes. {OUTCOMES} The label can be "
            "taken off again. Example, for two emails that list_emails gave with the ids "
            f"{EXAMPLE_ID} and {OTHER_ID}, to put the user's label named Clients on them: "
            f'body={{"email_ids": ["{EXAMPLE_ID}", "{OTHER_ID}"], "label_name": "Clients", '
            '"applied": true}.'
        ),
        response_model=LabeledEmails,
        # The label can be taken off: the owner's consent to write in Mail covers it, as it covers
        # labeling emails one at a time. It tells what it would do, for when the owner is asked.
        openapi_extra={"x-twake-risk": "low", "x-twake-preview": True},
    )
    async def label_emails(
        body: LabelEmails, user: Annotated[User, Depends(caller)], preview: Previewing
    ) -> LabeledEmails | JSONResponse:
        placements = await tmail.placements(user, body.email_ids)
        label = body.label(await tmail.labels(user))

        def head(language: Language, count: int) -> str:
            one, several = _LABEL_SEVERAL[language][not body.applied]
            return (one if count == 1 else several).format(
                count=count, label=_quoted(label, language)
            )

        patch = {f"keywords/{label.keyword}": True if body.applied else None}
        change = [label.id, label.display_name, body.applied]
        done = await change_all(
            tmail,
            user,
            placements,
            body.email_ids,
            patch,
            frozenset({label.keyword}),
            change,
            head,
            preview,
        )
        if isinstance(done, JSONResponse):
            return done
        return LabeledEmails(
            label_id=label.id,
            label_name=label.display_name,
            applied=body.applied,
            counts=done.counts,
            emails=done.emails,
        )

    return routes
