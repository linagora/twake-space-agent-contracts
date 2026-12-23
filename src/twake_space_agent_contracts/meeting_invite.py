"""calendar.meeting.invite.v1: the user invites more people to a meeting they organize, and
Calendar mails those people alone."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from twake_space_agent_contracts.calendar import Calendar, CalendarEvent
from twake_space_agent_contracts.calendar_previews import when_it_takes_place
from twake_space_agent_contracts.caller import CallerDependency, User
from twake_space_agent_contracts.event_create import LONGEST_TITLE
from twake_space_agent_contracts.event_reads import _event_not_found
from twake_space_agent_contracts.invitations import EXAMPLE_UID
from twake_space_agent_contracts.meeting_create import LONGEST_EMAIL, _addresses, _who
from twake_space_agent_contracts.previews import Language, Previewing, digest_of, one_line, quoted
from twake_space_agent_contracts.problems import Problem

MOST_INVITED = 10


# The UID comes in the body, as for answering an invitation: the gateway routes a path parameter as
# one segment, and a UID may hold slashes
class MoreAttendees(BaseModel):
    """The people to invite to a meeting the user organizes, by the UID of its event."""

    model_config = ConfigDict(extra="forbid")

    uid: Annotated[
        str,
        Field(
            min_length=1,
            description="The UID of the meeting, as create_meeting or list_calendar_events gives "
            "it.",
        ),
    ]
    attendees: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=LONGEST_EMAIL)]],
        Field(
            min_length=1,
            max_length=MOST_INVITED,
            description=f"The emails of the people to invite, 1 to {MOST_INVITED}, such as "
            "alice@example.com: each of them the meeting does not invite yet is mailed an "
            "invitation.",
        ),
    ]


class MeetingAttendees(BaseModel):
    """Whom the meeting invites once the call is made."""

    uid: str
    added: list[str] = Field(
        description="The emails the call invited, lowercased: empty when the meeting invited each "
        "of them already, and nobody was mailed."
    )
    attendees: list[str] = Field(
        description="The emails the meeting invites now, lowercased, but for the user's own."
    )


@dataclass(frozen=True)
class _Words:
    """What a preview of inviting more people tells the owner, in one language."""

    untitled: str
    invite: str
    already: str
    nothing: str
    told: str


_WORDS: dict[Language, _Words] = {
    "fr": _Words(
        untitled="la réunion sans titre",
        invite="Inviter {who} à {title}",
        already="Rien n'est envoyé à {who}, que la réunion invite déjà.",
        nothing="Rien à envoyer : {title} invite déjà {who}",
        told="Twake Agenda leur envoie une invitation par mail, y compris aux personnes "
        "extérieures à ton organisation.",
    ),
    "en": _Words(
        untitled="the untitled meeting",
        invite="Invite {who} to {title}",
        already="Nothing is sent to {who}, whom the meeting invites already.",
        nothing="Nothing to send: {title} invites {who} already",
        told="Twake Calendar emails each of them an invitation, people outside your organization "
        "included.",
    ),
}


def _summary(
    event: CalendarEvent,
    new: list[str],
    invited: list[str],
    zone: ZoneInfo | None,
    language: Language,
) -> str:
    """What inviting them does, as the owner reads it: whom it invites to which meeting, when it
    takes place, in their zone, and who it invites already, whom nothing is sent to."""
    words = _WORDS[language]
    title = one_line(event.title, LONGEST_TITLE)
    shown = quoted(title, language) if title else words.untitled
    when = when_it_takes_place(event, zone, language)
    at = [when] if when is not None else []
    if not new:
        nothing = words.nothing.format(title=shown, who=_who(invited, language))
        return ", ".join([nothing, *at]) + "."
    lines = [", ".join([words.invite.format(who=_who(new, language), title=shown), *at])]
    if invited:
        lines.append(words.already.format(who=_who(invited, language)))
    return "\n".join([*lines, words.told])


def _refused(status: int, code: str, title: str, detail: str) -> Problem:
    return Problem(status=status, code=code, title=title, detail=detail)


def _check(event: CalendarEvent | None, owner: str) -> CalendarEvent:
    """The meeting to invite people to: one of the user's calendars holds it, they organize it, and
    it is neither cancelled nor repeating."""
    if event is None:
        raise _event_not_found()
    if not event.organized_by(owner):
        raise _refused(
            409,
            "not_organizer",
            "Not the organizer",
            "The user does not organize this event: only its organizer invites people to it, and"
            " an event nobody organizes, which invites nobody, is no meeting. Nothing was changed"
            " or sent.",
        )
    if event.cancelled:
        raise _refused(
            409,
            "meeting_cancelled",
            "Meeting cancelled",
            "The user cancelled this meeting: nobody is invited to it. Nothing was changed or"
            " sent.",
        )
    if event.repeats:
        raise _refused(
            409,
            "recurring_meeting",
            "Recurring meeting",
            "The meeting repeats, or holds several occurrences of a series: the user invites people"
            " to it in Calendar. Nothing was changed or sent.",
        )
    return event


def router(calendar: Calendar, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/calendar", tags=["calendar.meeting.invite.v1"])

    @routes.post(
        "/meetings/attendees",
        operation_id="add_meeting_attendees",
        summary="Invite more people to a meeting the user organizes",
        description=(
            f"Invites 1 to {MOST_INVITED} more people by email to a meeting the user you act for "
            "organizes, named by its UID: Calendar mails an invitation to each of them, people "
            "outside the user's organization too, and asks each to answer. Nothing else in the "
            "meeting changes, and the people it invited before are mailed nothing. A person it "
            "invites already is left as they are: when it invites them all, the call changes "
            "nothing and mails nobody. A meeting the user does not organize is refused with "
            "not_organizer, a cancelled one with meeting_cancelled, and one that repeats with "
            "recurring_meeting; one that changed in Calendar while the call wrote is refused "
            "with event_changed, and the call can be made again. "
            f'Example: body={{"uid": "{EXAMPLE_UID}", "attendees": ["alice@example.com"]}}.'
        ),
        response_model=MeetingAttendees,
        # Mails other people, outsiders too: the owner confirms each call, shown whom it invites
        openapi_extra={"x-twake-risk": "high", "x-twake-preview": True},
    )
    async def add_meeting_attendees(
        more: MoreAttendees,
        user: Annotated[User, Depends(caller)],
        preview: Previewing,
    ) -> MeetingAttendees | JSONResponse:
        owner = user.email.lower()
        addresses = _addresses(more.attendees, owner)
        event = _check(await calendar.find_event(user, more.uid), owner)
        invited = event.invitees
        new = [address for address in addresses if address not in invited]
        # What the owner allows: these people invited to the meeting as the calendar holds it
        digest = digest_of(event.href, event.jcal, addresses)
        if preview.asked:
            zone = await calendar.time_zone(user)
            already = [address for address in addresses if address in invited]
            summary = _summary(event, new, already, zone, preview.language)
            return preview.answer(summary, digest)
        preview.check(digest)
        # Conditional, so that a change the organizer makes in Calendar meanwhile is not lost
        if new:
            await calendar.replace_event(user, event.inviting(new, datetime.now(UTC)))
        return MeetingAttendees(uid=more.uid, added=new, attendees=sorted(invited | set(new)))

    return routes
