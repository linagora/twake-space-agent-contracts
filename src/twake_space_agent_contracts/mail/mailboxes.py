"""mail.mailboxes.read.v1: the user's own mailboxes; mail.mailbox.create.v1: a new one."""

from typing import Annotated, Self

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

from twake_space_agent_contracts.caller import CallerDependency, User
from twake_space_agent_contracts.mail.tmail import (
    JMAP_ID,
    CreatedMailbox,
    Mailbox,
    Mailboxes,
    TMail,
    same_name,
)
from twake_space_agent_contracts.previews import (
    Language,
    Previewing,
    digest_of,
    one_line,
    quoted,
)
from twake_space_agent_contracts.problems import Problem


class MailboxList(BaseModel):
    mailboxes: list[Mailbox]


class NewMailbox(BaseModel):
    """A mailbox to create, at the top of the user's own or in one of them: at most one of
    parent_id and parent_name."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^.]+$"),
        Field(description="The name of the new mailbox, without a dot, such as Clients."),
    ]
    # Left out rather than null: the document does not offer null
    parent_id: (
        Annotated[
            str,
            Field(
                pattern=JMAP_ID,
                description="The id of the mailbox it goes in, as list_mailboxes gives it.",
            ),
        ]
        | SkipJsonSchema[None]
    ) = None
    parent_name: (
        Annotated[
            str,
            Field(
                min_length=1,
                max_length=200,
                description="The name of the mailbox it goes in, whatever its case.",
            ),
        ]
        | SkipJsonSchema[None]
    ) = None

    @model_validator(mode="after")
    def _at_most_one_parent(self) -> Self:
        if self.parent_id is not None and self.parent_name is not None:
            raise PydanticCustomError(
                "at_most_one", "give at most one of parent_id and parent_name"
            )
        return self

    def parent(self, mailboxes: Mailboxes) -> Mailbox | None:
        """The one of the user's own mailboxes it goes in, none for the top."""
        if self.parent_id is not None:
            return mailboxes.with_id(self.parent_id)
        if self.parent_name is not None:
            return mailboxes.named(
                self.parent_name, "create the mailbox there with create_mailbox and its parent_id"
            )
        return None


# What a preview of the creation tells the owner, in each language: at the top, or in a mailbox
_CREATE: dict[Language, tuple[str, str]] = {
    "fr": (
        "Créer le dossier {name} à la racine de tes dossiers",
        "Créer le dossier {name} dans le dossier {parent}",
    ),
    "en": (
        "Create the folder {name} at the top of your folders",
        "Create the folder {name} inside the folder {parent}",
    ),
}


def _refuse_taken(mailboxes: Mailboxes, name: str, parent: Mailbox | None) -> None:
    """Refuses a name that a mailbox of the same parent has already, whatever its case."""
    parent_id = None if parent is None else parent.id
    for mailbox in mailboxes.mailboxes:
        if mailbox.parent_id == parent_id and same_name(mailbox.name, name):
            raise Problem(
                status=409,
                code="mailbox_exists",
                title="Mailbox exists",
                detail=f"The user has a mailbox named {mailbox.name} there already: {mailbox.id}.",
            )


def router(tmail: TMail, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/mail", tags=["mail.mailboxes.read.v1"])

    @routes.get(
        "/mailboxes",
        operation_id="list_mailboxes",
        summary="List the user's mailboxes",
        description=(
            "Lists the mailboxes of the user you act for: their own only, never one shared with "
            "them or delegated to them. role names the special ones, such as inbox, sent, "
            "drafts, archive, trash and spam; parent_id is the mailbox a mailbox sits in. Pass a "
            "mailbox's id as mailbox to list_emails or search_emails, such as the id of the one "
            "whose role is inbox to list the inbox. Example: (no parameters)."
        ),
    )
    async def list_mailboxes(user: Annotated[User, Depends(caller)]) -> MailboxList:
        return MailboxList(mailboxes=await tmail.mailboxes(user))

    return routes


def create_router(tmail: TMail, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/mail", tags=["mail.mailbox.create.v1"])

    @routes.post(
        "/mailboxes",
        operation_id="create_mailbox",
        summary="Create a mailbox of the user",
        description=(
            "Creates a mailbox, a folder, for the user you act for: at the top of their own "
            "mailboxes, or in one of them, which you name by parent_id, its id as list_mailboxes "
            "gives it, or by parent_name, its name whatever its case: a name that several of "
            "their mailboxes have is refused, and you ask the user which one they mean. The name "
            "takes 1 to 200 characters and no dot. A mailbox of that name in the same place "
            "already is refused with the code mailbox_exists. A mailbox is never renamed nor "
            "deleted by a contract. Example, for a folder "
            'Clients in the user\'s mailbox named Projects: body={"name": "Clients", '
            '"parent_name": "Projects"}.'
        ),
        status_code=201,
        response_model=CreatedMailbox,
        # The user can delete the mailbox in a click: the owner's consent to write in Mail covers
        # it. It tells what it would do, for when the owner is asked.
        openapi_extra={"x-twake-risk": "low", "x-twake-preview": True},
    )
    async def create_mailbox(
        mailbox: NewMailbox, user: Annotated[User, Depends(caller)], preview: Previewing
    ) -> CreatedMailbox | JSONResponse:
        mailboxes = await tmail.own_mailboxes(user)
        parent = mailbox.parent(mailboxes)
        _refuse_taken(mailboxes, mailbox.name, parent)
        # What the owner allows: that name, in that mailbox as it is named now
        digest = digest_of(mailbox.name, None if parent is None else [parent.id, parent.name])
        if preview.asked:
            top, inside = _CREATE[preview.language]
            name = quoted(one_line(mailbox.name), preview.language)
            summary = (
                top.format(name=name)
                if parent is None
                else inside.format(
                    name=name, parent=quoted(one_line(parent.name), preview.language)
                )
            )
            return preview.answer(summary, digest)
        preview.check(digest)
        return await tmail.create_mailbox(user, mailbox.name, parent)

    return routes
