"""mail.email.mark.v1: emails of the user marked as read or unread, starred or not, one at a time
or several at once."""

from typing import Annotated, Self

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.config import JsonDict
from pydantic.json_schema import SkipJsonSchema
from pydantic.types import JsonValue
from pydantic_core import PydanticCustomError

from twake_space_agent_contracts.caller import CallerDependency, User
from twake_space_agent_contracts.mail import EXAMPLE_ID, EmailId, email_named
from twake_space_agent_contracts.mail.batch import OTHER_ID, EmailIds, for_several, in_one_call
from twake_space_agent_contracts.mail.keywords import (
    OUTCOMES,
    KeywordChanges,
    Patch,
    change_all,
    change_one,
)
from twake_space_agent_contracts.mail.tmail import TMail
from twake_space_agent_contracts.previews import Language, Previewing

SEEN = "$seen"
FLAGGED = "$flagged"
WATCHED = frozenset({SEEN, FLAGGED})
"""The only keywords a mark changes, which the digest of a preview covers whichever is asked."""


def _shapes(*beside: str) -> JsonDict:
    """The shapes a body takes: the fields beside, and one mark or both, so that the gateway,
    which checks each body against the document, refuses a body that asks for none."""
    shapes: list[JsonValue] = []
    for marks in (["read"], ["flagged"], ["read", "flagged"]):
        keys: list[JsonValue] = [*beside, *marks]
        properties: JsonDict = {key: {} for key in [*beside, *marks]}
        shapes.append({"required": keys, "properties": properties, "additionalProperties": False})
    return {"oneOf": shapes}


class Mark(BaseModel):
    """What to mark an email as: read or unread, starred or not, at least one of them."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_shapes())

    # Left out rather than null: the document does not offer null
    read: (
        Annotated[bool, Field(description="True to mark as read, false as unread.")]
        | SkipJsonSchema[None]
    ) = None
    flagged: (
        Annotated[bool, Field(description="True to star, false to remove the star.")]
        | SkipJsonSchema[None]
    ) = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.read is None and self.flagged is None:
            raise PydanticCustomError("something", "give read, flagged or both")
        return self

    @property
    def patch(self) -> Patch:
        """The keywords it sets, and those it takes away."""
        patch: Patch = {}
        if self.read is not None:
            patch[f"keywords/{SEEN}"] = True if self.read else None
        if self.flagged is not None:
            patch[f"keywords/{FLAGGED}"] = True if self.flagged else None
        return patch

    @property
    def change(self) -> list[bool | None]:
        return [self.read, self.flagged]


class MarkEmails(Mark):
    """Emails of the user, and what to mark them as."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_shapes("email_ids"))

    email_ids: EmailIds


class Marked(BaseModel):
    """An email of the user, and what it was marked as: null for what the call left alone."""

    email_id: str
    read: bool | None
    flagged: bool | None


class MarkedEmails(KeywordChanges):
    """Emails of the user, what they were marked as, and what became of each."""

    read: bool | None
    flagged: bool | None


# How a preview words each mark, in each language: read or not, starred or not
_READ: dict[Language, tuple[str, str]] = {
    "fr": ("lu", "non lu"),
    "en": ("read", "unread"),
}
_STARRED: dict[Language, tuple[str, str]] = {
    "fr": ("avec une étoile", "sans étoile"),
    "en": ("starred", "not starred"),
}
_MARK: dict[Language, tuple[str, str, str]] = {
    "fr": (
        "Marquer {email} : {state}",
        "Marquer 1 mail : {state}",
        "Marquer {count} mails : {state}",
    ),
    "en": ("Mark {email}: {state}", "Mark 1 email: {state}", "Mark {count} emails: {state}"),
}


def _state(mark: Mark, language: Language) -> str:
    """What the emails become, as the owner reads it."""
    parts = []
    if mark.read is not None:
        parts.append(_READ[language][not mark.read])
    if mark.flagged is not None:
        parts.append(_STARRED[language][not mark.flagged])
    return ", ".join(parts)


def router(tmail: TMail, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/mail/emails", tags=["mail.email.mark.v1"])

    @routes.post(
        "/{email_id}/mark",
        operation_id="mark_email",
        summary="Mark an email of the user as read or unread, starred or not",
        description=(
            "Marks an email of the user you act for as read or unread with read, and starred or "
            "not with flagged: give one of them or both, and the other is left as it is. "
            f"{for_several('mark_emails', 'mark_email')} It changes nothing else, and can be "
            "undone with the opposite mark. Example, for an email that list_emails gave with "
            f"the id {EXAMPLE_ID}, to mark it read: email_id={EXAMPLE_ID}, "
            'body={"read": true}.'
        ),
        response_model=Marked,
        # The mark can be undone: the owner's consent to write in Mail covers it. It tells what
        # it would do, for when the owner is asked.
        openapi_extra={"x-twake-risk": "low", "x-twake-preview": True},
    )
    async def mark_email(
        email_id: EmailId,
        mark: Mark,
        user: Annotated[User, Depends(caller)],
        preview: Previewing,
    ) -> Marked | JSONResponse:
        placement = await tmail.placement(user, email_id)

        def summary(language: Language) -> str:
            return _MARK[language][0].format(
                email=email_named(placement, language), state=_state(mark, language)
            )

        previewed = await change_one(
            tmail, user, placement, mark.patch, WATCHED, mark.change, summary, preview
        )
        return previewed or Marked(email_id=email_id, read=mark.read, flagged=mark.flagged)

    @routes.post(
        "/mark",
        operation_id="mark_emails",
        summary="Mark several emails of the user as read or unread, starred or not, in one call",
        description=(
            "Marks several emails of the user you act for as read or unread with read, and "
            "starred or not with flagged, in one call: give one of them or both, and the other "
            f"is left as it is. To mark several emails, {in_one_call('mark_email')}. {OUTCOMES} "
            "The marks can be undone with the opposite mark. Example, for two emails that "
            f"list_emails gave with the ids {EXAMPLE_ID} and {OTHER_ID}, to mark them read: "
            f'body={{"email_ids": ["{EXAMPLE_ID}", "{OTHER_ID}"], "read": true}}.'
        ),
        response_model=MarkedEmails,
        # The marks can be undone: the owner's consent to write in Mail covers it, as it covers
        # marking emails one at a time. It tells what it would do, for when the owner is asked.
        openapi_extra={"x-twake-risk": "low", "x-twake-preview": True},
    )
    async def mark_emails(
        marks: MarkEmails, user: Annotated[User, Depends(caller)], preview: Previewing
    ) -> MarkedEmails | JSONResponse:
        placements = await tmail.placements(user, marks.email_ids)

        def head(language: Language, count: int) -> str:
            _, one, several = _MARK[language]
            return (one if count == 1 else several).format(
                count=count, state=_state(marks, language)
            )

        done = await change_all(
            tmail,
            user,
            placements,
            marks.email_ids,
            marks.patch,
            WATCHED,
            marks.change,
            head,
            preview,
        )
        if isinstance(done, JSONResponse):
            return done
        return MarkedEmails(
            read=marks.read, flagged=marks.flagged, counts=done.counts, emails=done.emails
        )

    return routes
