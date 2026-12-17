"""mail.labels.read.v1: the user's own labels; mail.label.create.v1: a new one."""

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.json_schema import SkipJsonSchema

from twake_space_agent_contracts.caller import CallerDependency, User
from twake_space_agent_contracts.mail.tmail import Label, TMail
from twake_space_agent_contracts.previews import (
    Language,
    Previewing,
    digest_of,
    one_line,
    quoted,
)

LabelName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
    Field(description="The name of the label, such as Clients."),
]
"""A label's name: what TMail takes, 255 characters at most."""


class LabelList(BaseModel):
    labels: list[Label]


class NewLabel(BaseModel):
    """A label to create."""

    model_config = ConfigDict(extra="forbid")

    name: LabelName
    # Left out rather than null: the document does not offer null
    color: (
        Annotated[
            str,
            Field(
                pattern=r"^#[0-9A-Fa-f]{6}$",
                description="The color of the label as #rrggbb, such as #00ccdd.",
            ),
        ]
        | SkipJsonSchema[None]
    ) = None


# What a preview of the creation tells the owner, in each language: the label, then its color
_CREATE: dict[Language, tuple[str, str]] = {
    "fr": ("Créer l'étiquette {name}", " de couleur {color}"),
    "en": ("Create the label {name}", ", colored {color}"),
}


def router(tmail: TMail, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/mail", tags=["mail.labels.read.v1"])

    @routes.get(
        "/labels",
        operation_id="list_labels",
        summary="List the user's labels",
        description=(
            "Lists the labels of the user you act for, the tags they put on their emails: id, "
            "name and color, as #rrggbb or null. Pass a label's id as label_id, or its name as "
            "label_name, to label_email, label_emails or create_filter_rule. Example: (no "
            "parameters)."
        ),
    )
    async def list_labels(user: Annotated[User, Depends(caller)]) -> LabelList:
        return LabelList(labels=[label.label for label in (await tmail.labels(user)).labels])

    return routes


def create_router(tmail: TMail, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/mail", tags=["mail.label.create.v1"])

    @routes.post(
        "/labels",
        operation_id="create_label",
        summary="Create a label of the user",
        description=(
            "Creates a label for the user you act for, a tag they can put on their emails with "
            "label_email or label_emails. The name takes 1 to 255 characters; the color is "
            "optional, as #rrggbb. A name that one of their labels has already, whatever its "
            "case, is refused with the code label_exists: use that label. A label is never "
            "renamed nor deleted by a contract. Example, for a label Clients in blue: "
            'body={"name": "Clients", "color": "#00ccdd"}.'
        ),
        status_code=201,
        response_model=Label,
        # The user can delete the label in a click: the owner's consent to write in Mail covers
        # it. It tells what it would do, for when the owner is asked.
        openapi_extra={"x-twake-risk": "low", "x-twake-preview": True},
    )
    async def create_label(
        label: NewLabel, user: Annotated[User, Depends(caller)], preview: Previewing
    ) -> Label | JSONResponse:
        (await tmail.labels(user)).refuse_taken(label.name)
        # What the owner allows: that name, in that color
        digest = digest_of(label.name, label.color)
        if preview.asked:
            created, colored = _CREATE[preview.language]
            summary = created.format(name=quoted(one_line(label.name), preview.language))
            if label.color is not None:
                summary += colored.format(color=label.color)
            return preview.answer(summary, digest)
        preview.check(digest)
        return await tmail.create_label(user, label.name, label.color)

    return routes
