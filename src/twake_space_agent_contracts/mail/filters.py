"""mail.filter.create.v1: a rule added to the user's filter, which files, marks or labels the
mail that reaches them from then on."""

from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from twake_space_agent_contracts.caller import CallerDependency, User
from twake_space_agent_contracts.mail.tmail import JMAP_ID, Mailbox, OwnLabel, TMail
from twake_space_agent_contracts.previews import (
    Language,
    Previewing,
    digest_of,
    one_line,
    quoted,
)

MOST_CONDITIONS = 10
"""How many conditions a rule has at most."""

Field_ = Literal["from", "to", "cc", "recipient", "subject"]
Comparator = Literal["contains", "not-contains", "exactly-equals", "not-exactly-equals"]
Combiner = Literal["AND", "OR"]


class Condition(BaseModel):
    """What a mail must hold for the rule to apply: one of its fields, compared to a value."""

    model_config = ConfigDict(extra="forbid")

    field: Annotated[
        Field_,
        Field(
            description="The header of the mail: from, to, cc, recipient for To or Cc, or subject."
        ),
    ]
    comparator: Annotated[
        Comparator,
        Field(description="How it is compared, whatever the case of the text."),
    ]
    value: Annotated[str, Field(min_length=1, max_length=1000, description="The text.")]


class Action(BaseModel):
    """What the rule does to a mail it applies to: file it in one of the user's own mailboxes,
    mark it read, star it, put one of their labels on it; at least one of them."""

    model_config = ConfigDict(extra="forbid")

    # Left out rather than null: the document does not offer null
    mailbox_id: (
        Annotated[
            str,
            Field(
                pattern=JMAP_ID, description="The id of the mailbox, as list_mailboxes gives it."
            ),
        ]
        | SkipJsonSchema[None]
    ) = None
    mailbox_name: (
        Annotated[
            str,
            Field(
                min_length=1,
                max_length=200,
                description="The name of the mailbox, whatever its case, such as Projects.",
            ),
        ]
        | SkipJsonSchema[None]
    ) = None
    mark_as_seen: (
        Annotated[Literal[True], Field(description="True to mark the mail as read.")]
        | SkipJsonSchema[None]
    ) = None
    star: (
        Annotated[Literal[True], Field(description="True to star the mail.")] | SkipJsonSchema[None]
    ) = None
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

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if self.mailbox_id is not None and self.mailbox_name is not None:
            raise PydanticCustomError(
                "at_most_one", "give at most one of mailbox_id and mailbox_name"
            )
        if self.label_id is not None and self.label_name is not None:
            raise PydanticCustomError("at_most_one", "give at most one of label_id and label_name")
        if not any(
            value is not None
            for value in (
                self.mailbox_id,
                self.mailbox_name,
                self.mark_as_seen,
                self.star,
                self.label_id,
                self.label_name,
            )
        ):
            raise PydanticCustomError("something", "give at least one thing the rule does")
        return self


class NewRule(BaseModel):
    """A rule to add to the user's filter."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
        Field(description="What the rule is for, such as Invoices."),
    ]
    conditions: Annotated[
        list[Condition],
        Field(
            min_length=1,
            max_length=MOST_CONDITIONS,
            description=f"What a mail holds for the rule to apply: 1 to {MOST_CONDITIONS}.",
        ),
    ]
    combiner: Annotated[
        Combiner,
        Field(description="AND when all the conditions must hold, OR when one is enough."),
    ] = "AND"
    action: Action


class CreatedRule(BaseModel):
    """A rule added to the user's filter."""

    id: str
    name: str


# What a preview tells the owner, in each language: the rule, how its conditions combine, and what
# it does to a mail
_RULE: dict[Language, tuple[str, str, str, str]] = {
    "fr": (
        "Créer la règle de tri {name} : elle s'appliquera à chaque mail qui arrivera ensuite,"
        " et tes autres règles ne changent pas",
        "Si tous ces critères sont vrais :",
        "Si l'un de ces critères est vrai :",
        "Alors :",
    ),
    "en": (
        "Create the filter rule {name}: it applies to each mail that arrives from then on, and"
        " your other rules do not change",
        "If all these hold:",
        "If one of these holds:",
        "Then:",
    ),
}
_FIELDS: dict[Language, dict[str, str]] = {
    "fr": {
        "from": "l'expéditeur",
        "to": "le destinataire (À)",
        "cc": "le destinataire en copie",
        "recipient": "un destinataire (À ou Cc)",
        "subject": "l'objet",
    },
    "en": {
        "from": "the sender",
        "to": "the To recipient",
        "cc": "the Cc recipient",
        "recipient": "a recipient (To or Cc)",
        "subject": "the subject",
    },
}
_COMPARATORS: dict[Language, dict[str, str]] = {
    "fr": {
        "contains": "contient",
        "not-contains": "ne contient pas",
        "exactly-equals": "est exactement",
        "not-exactly-equals": "n'est pas exactement",
    },
    "en": {
        "contains": "contains",
        "not-contains": "does not contain",
        "exactly-equals": "is exactly",
        "not-exactly-equals": "is not exactly",
    },
}
_DOES: dict[Language, tuple[str, str, str, str]] = {
    "fr": (
        "- le ranger dans le dossier {mailbox}",
        "- le marquer comme lu",
        "- lui mettre une étoile",
        "- lui mettre l'étiquette {label}",
    ),
    "en": (
        "- file it in the folder {mailbox}",
        "- mark it as read",
        "- star it",
        "- put the label {label} on it",
    ),
}


def _summary(
    rule: NewRule, mailbox: Mailbox | None, label: OwnLabel | None, language: Language
) -> str:
    """What the rule does, as the owner reads it: when it applies, then what it does."""
    created, every, any_, then = _RULE[language]
    lines = [
        created.format(name=quoted(one_line(rule.name), language)),
        every if rule.combiner == "AND" else any_,
    ]
    lines += [
        f"- {_FIELDS[language][condition.field]} {_COMPARATORS[language][condition.comparator]}"
        f" {quoted(one_line(condition.value), language)}"
        for condition in rule.conditions
    ]
    filing, reading, starring, labeling = _DOES[language]
    does = [
        filing.format(mailbox=quoted(one_line(mailbox.name), language)) if mailbox else None,
        reading if rule.action.mark_as_seen else None,
        starring if rule.action.star else None,
        labeling.format(label=quoted(one_line(label.display_name), language)) if label else None,
    ]
    return "\n".join([*lines, then, *(line for line in does if line)])


def _stored(rule: NewRule, mailbox: Mailbox | None, label: OwnLabel | None) -> dict[str, Any]:
    """The rule as TMail stores it, without its id: only what the contract offers, and nothing
    that rejects or forwards mail."""
    return {
        "name": rule.name,
        "conditionGroup": {
            "conditionCombiner": rule.combiner,
            "conditions": [condition.model_dump() for condition in rule.conditions],
        },
        "action": {
            "appendIn": {"mailboxIds": [] if mailbox is None else [mailbox.id]},
            "markAsSeen": bool(rule.action.mark_as_seen),
            "markAsImportant": bool(rule.action.star),
            "reject": False,
            "withKeywords": [] if label is None else [label.keyword],
        },
    }


def router(tmail: TMail, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/mail", tags=["mail.filter.create.v1"])

    @routes.post(
        "/filters",
        operation_id="create_filter_rule",
        summary="Add a rule to the user's filter, which sorts the mail that reaches them",
        description=(
            "Adds a filter rule to the filter of the user you act for, after the rules they "
            "have, which stay as they are. From then on, it applies to each mail that reaches "
            "them, unseen: it is for a standing sort, never for the mail already there, which "
            "move_emails, label_emails and mark_emails sort. conditions holds 1 to "
            f"{MOST_CONDITIONS} tests on from, to, cc, recipient (To or Cc) or subject, "
            "each contains, not-contains, exactly-equals or not-exactly-equals a text, whatever "
            "its case; combiner AND, by default, wants all of them, OR one of them. action says "
            "what the rule does, at least one of: mailbox_id or mailbox_name, to file the mail in "
            "one of the user's own mailboxes, as move_email names them; mark_as_seen; star; "
            "label_id or label_name, to put one of the user's labels on it, as label_email names "
            "them. A mailbox or a label the user does not have is answered mailbox_not_found or "
            "label_not_found. A rule never rejects nor forwards mail. The user can change or "
            "delete the rule in Twake Mail. Example, to file the mail from billing@ in the user's "
            'mailbox named Projects: body={"name": "Invoices", "conditions": [{"field": "from", '
            '"comparator": "contains", "value": "billing@"}], "action": {"mailbox_name": '
            '"Projects"}}.'
        ),
        status_code=201,
        response_model=CreatedRule,
        # A rule acts on mail the owner has not seen yet, and keeps acting: the owner is asked
        # each time, and is told what the rule would do.
        openapi_extra={"x-twake-risk": "high", "x-twake-preview": True},
    )
    async def create_filter_rule(
        rule: NewRule, user: Annotated[User, Depends(caller)], preview: Previewing
    ) -> CreatedRule | JSONResponse:
        action = rule.action
        mailbox: Mailbox | None = None
        if action.mailbox_id is not None:
            mailbox = (await tmail.own_mailboxes(user)).with_id(action.mailbox_id)
        elif action.mailbox_name is not None:
            mailbox = (await tmail.own_mailboxes(user)).named(
                action.mailbox_name, "add the rule with create_filter_rule and its mailbox_id"
            )
        label: OwnLabel | None = None
        if action.label_id is not None:
            label = (await tmail.labels(user)).with_id(action.label_id)
        elif action.label_name is not None:
            label = (await tmail.labels(user)).named(action.label_name)
        stored = _stored(rule, mailbox, label)
        # What the owner allows: that rule, with the mailbox and the label it names as they are
        digest = digest_of(
            stored,
            None if mailbox is None else mailbox.name,
            None if label is None else label.display_name,
        )
        if preview.asked:
            return preview.answer(_summary(rule, mailbox, label, preview.language), digest)
        preview.check(digest)
        return CreatedRule(id=await tmail.add_filter_rule(user, stored), name=rule.name)

    return routes
