"""calendar.invitation.accept.v1 and calendar.invitation.decline.v1: the user accepts or declines
an invitation they received, as themselves."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from twake_space_agent_contracts.calendar import INVITATION_UID, Calendar, CalendarEvent, Partstat
from twake_space_agent_contracts.calendar_previews import when_it_takes_place
from twake_space_agent_contracts.caller import CallerDependency, User
from twake_space_agent_contracts.previews import (
    Language,
    Preview,
    Previewing,
    digest_of,
    one_line,
    person,
    quoted,
)
from twake_space_agent_contracts.problems import Problem

EXAMPLE_UID = "5c4e9f2a-7b1d-4c3e-9a8f-2d6b0e1f3a7c"
"""The UID of an event, for the worked call."""


# In the body, which holds any text iCalendar allows in a UID, slashes included: the gateway
# routes a path parameter as one segment
class Invitation(BaseModel):
    """The invitation to answer, by the UID of its event."""

    model_config = ConfigDict(extra="forbid")

    uid: Annotated[
        str,
        Field(min_length=1, description=f"The UID of the invitation to answer. {INVITATION_UID}"),
    ]
    series: Annotated[
        bool,
        Field(
            description="true to answer for the whole series of a recurring invitation once the "
            "user said so: the series and each of its occurrences neither over nor cancelled, "
            "those answered already included; false by default, which refuses a recurring "
            "invitation. An occurrence the user was invited to without the rest of its series is "
            "answered either way."
        ),
    ] = False


class Answer(BaseModel):
    """The user's answer to the invitation, as their calendar now has it: accepted. Its name is
    the one accept_invitation published it under before declining came."""

    uid: str
    partstat: Literal["ACCEPTED"]


class Declined(BaseModel):
    """The user's answer to the invitation, as their calendar now has it: declined."""

    uid: str
    partstat: Literal["DECLINED"]


# What a preview of each answer tells the owner, in each language
_ANSWERS: dict[Partstat, dict[Language, str]] = {
    "ACCEPTED": {"fr": "Accepter {what}", "en": "Accept {what}"},
    "DECLINED": {"fr": "Refuser {what}", "en": "Decline {what}"},
}


@dataclass(frozen=True)
class _Words:
    """What a preview of answering tells the owner, in one language."""

    untitled: str
    series: str
    untitled_series: str
    first_time: str
    invited_by: str
    told: str
    may_not_tell: str


_WORDS: dict[Language, _Words] = {
    "fr": _Words(
        untitled="l'invitation sans titre",
        series="toute la série {title}",
        untitled_series="toute la série sans titre",
        first_time="{when} la première fois",
        invited_by="invitation de {organizer}",
        told="Twake Agenda prévient l'organisateur.",
        may_not_tell="Au moins une occurrence est annulée : Twake Agenda pourrait ne pas prévenir"
        " l'organisateur.",
    ),
    "en": _Words(
        untitled="the untitled invitation",
        series="the whole series {title}",
        untitled_series="the whole untitled series",
        first_time="{when} the first time",
        invited_by="an invitation from {organizer}",
        told="Twake Calendar tells the organizer.",
        may_not_tell="At least one occurrence is cancelled: Twake Calendar may not tell the"
        " organizer.",
    ),
}


def _summary(
    event: CalendarEvent,
    partstat: Partstat,
    zone: ZoneInfo | None,
    language: Language,
    *,
    whole_series: bool,
) -> str:
    """What answering the invitation does, as the owner reads it: the answer, for the whole series
    or not, the event's title, which its organizer wrote, when it takes place, the first time for a
    series, who organizes it, and whether Calendar tells them. The title and the time are those of
    the earliest DTSTART the copy writes that takes place, wherever it holds it, neither RRULE nor
    RDATE read; the time in the user's zone, else in UTC; with none, the title alone."""
    words = _WORDS[language]
    first = event.earliest(zone or ZoneInfo("UTC"))
    title = one_line(first.title)
    if not title:
        what = words.untitled_series if whole_series else words.untitled
    elif whole_series:
        what = words.series.format(title=quoted(title, language))
    else:
        what = quoted(title, language)
    parts = [_ANSWERS[partstat][language].format(what=what)]
    when = when_it_takes_place(first, zone, language)
    if when is not None:
        parts.append(words.first_time.format(when=when) if whole_series else when)
    organizer = person(*event.organizer, language)
    if organizer is not None:
        parts.append(words.invited_by.format(organizer=organizer))
    # esn-sabre may send the organizer no reply for a copy that holds a cancelled occurrence
    told = words.may_not_tell if event.holds_cancelled else words.told
    return ", ".join(parts) + "\n" + told


async def _answer[Reply: (Answer, Declined)](
    calendar: Calendar,
    invitation: Invitation,
    user: User,
    preview: Preview,
    partstat: Partstat,
    reply: type[Reply],
    now: Callable[[], datetime],
) -> Reply | JSONResponse:
    """The user's answer to the invitation, given in their calendar, as the operation that gives
    it replies; or, when the harness asks, what giving it would do."""
    event = await calendar.find_event(user, invitation.uid)
    # No copy of the user's own, or one that does not invite them, is answered alike, before
    # anything else is checked: the contract never tells that an event exists
    if event is None or not event.invites(user.email):
        raise Problem(
            status=404,
            code="invitation_not_found",
            title="Invitation not found",
            detail="No invitation to an event of this UID was sent to this user.",
        )
    # The invitation itself, not an occurrence cancelled alone: esn-sabre would not tell the
    # organizer, and the owner is not asked about the whole series of a cancelled event
    if event.cancelled:
        raise Problem(
            status=409,
            code="invitation_cancelled",
            title="Invitation cancelled",
            detail="The organizer cancelled the event, the whole series if it repeats, or each"
            " occurrence of it the user was invited to: there is nothing to answer.",
        )
    # A UID names a whole series, not which of its occurrences the invitation is about: the user
    # answers for all of them, or in Calendar. An occurrence they were invited to alone is all
    # their copy holds, which they answer as an event that does not repeat.
    if event.repeats and not invitation.series:
        raise Problem(
            status=409,
            code="recurring_invitation",
            title="Recurring invitation",
            detail="The invitation repeats, or holds several occurrences of a series: once the user"
            " said yes to answering for the whole series, call again with series true; else they"
            " answer it in Calendar.",
        )
    whole_series = invitation.series and event.repeats
    # The user's zone: a preview tells the times in it, and the days of the occurrences of a whole
    # series, and their times in no zone the IANA database has, end in it
    zone = await calendar.time_zone(user) if whole_series or preview.asked else None
    # From now on, as Twake Calendar answers a whole series
    series_from = now() if whole_series else None
    answered = event.answered_by(user.email, partstat, series_from=series_from, zone=zone)
    # esn-sabre tells the organizer of a participation that changes, and of no other: an answer
    # that changes nothing would tell nobody, and its reply would say that the calendar holds it
    if answered.jcal == event.jcal:
        raise Problem(
            status=409,
            code="nothing_to_answer",
            title="Nothing to answer",
            detail="Answering would change nothing in the user's calendar, and Calendar would tell"
            " the organizer nothing: the user gave that answer already wherever the call gives it,"
            " or each occurrence their copy holds without the series is over or cancelled.",
        )
    # What the owner allows: the answer to the event as their calendar holds it, where it is, and
    # for a whole series the zone its days and floating times end in, the user's or none for UTC.
    # Not the occurrences over by then, which only time changes, not the organizer.
    over_in = zone.key if whole_series and zone is not None else None
    digest = digest_of(event.href, event.jcal, partstat, over_in)
    if preview.asked:
        summary = _summary(answered, partstat, zone, preview.language, whole_series=whole_series)
        return preview.answer(summary, digest)
    preview.check(digest)
    # Conditional, so that the organizer's change esn-sabre delivers to the copy meanwhile is kept
    await calendar.replace_event(user, answered)
    return reply.model_validate({"uid": invitation.uid, "partstat": partstat})


def _accept(calendar: Calendar, caller: CallerDependency, now: Callable[[], datetime]) -> APIRouter:
    routes = APIRouter(
        prefix="/contracts/v1/calendar/invitations", tags=["calendar.invitation.accept.v1"]
    )

    @routes.post(
        "/accept",
        operation_id="accept_invitation",
        summary="Accept an invitation on the user's behalf",
        description=(
            "Accepts an invitation that the user you act for received, named by the UID of its "
            "event in Calendar: their own participation becomes accepted in their calendar, and "
            "Calendar tells the organizer; it may not when the user's copy of the event holds a "
            "cancelled occurrence. Nothing else in the event changes. Call it only once "
            "the user has said yes to this very invitation. A recurring invitation is refused "
            "with recurring_invitation unless series is true, which accepts the series and each "
            "of its occurrences neither over nor cancelled: set it only once the user has said "
            "yes to the whole series; one occurrence apart from the others, they answer in "
            "Calendar. An occurrence the user was invited to without the rest of its series is "
            "accepted as an invitation that does not repeat. A cancelled invitation is refused "
            "with invitation_cancelled, and one already accepted wherever the call would accept "
            "it, or whose occurrences are each over or cancelled, with nothing_to_answer: the "
            "organizer would not be told. One the organizer changes while the call writes is "
            "refused with event_changed, and the call can be made again. "
            f'Example: body={{"uid": "{EXAMPLE_UID}"}}.'
        ),
        response_model=Answer,
        # The user's own answer, though Calendar tells the organizer: the owner's consent to write
        # in Calendar covers it, and they are not asked to confirm each one. It tells what it
        # would do, for when they are.
        openapi_extra={"x-twake-risk": "low", "x-twake-preview": True},
    )
    async def accept_invitation(
        invitation: Invitation,
        user: Annotated[User, Depends(caller)],
        preview: Previewing,
    ) -> Answer | JSONResponse:
        return await _answer(calendar, invitation, user, preview, "ACCEPTED", Answer, now)

    return routes


def _decline(
    calendar: Calendar, caller: CallerDependency, now: Callable[[], datetime]
) -> APIRouter:
    routes = APIRouter(
        prefix="/contracts/v1/calendar/invitations", tags=["calendar.invitation.decline.v1"]
    )

    @routes.post(
        "/decline",
        operation_id="decline_invitation",
        summary="Decline an invitation on the user's behalf",
        description=(
            "Declines an invitation that the user you act for received, named by the UID of its "
            "event in Calendar: their own participation becomes declined in their calendar, and "
            "Calendar tells the organizer, without a comment; it may not when the user's copy of "
            "the event holds a cancelled occurrence. Nothing else in the event changes. "
            "Call it only once the user has said no to this very invitation. A recurring "
            "invitation is refused with recurring_invitation unless series is true, which "
            "declines the series and each of its occurrences neither over nor cancelled: set it "
            "only once the user has said no to the whole series; one occurrence apart from the "
            "others, they answer in Calendar. An occurrence the user was invited to without the "
            "rest of its series is declined as an invitation that does not repeat. A cancelled "
            "invitation is refused with invitation_cancelled, and one already declined wherever "
            "the call would decline it, or whose occurrences are each over or cancelled, with "
            "nothing_to_answer: the organizer would not be told. One the organizer changes while "
            "the call writes is refused with event_changed, and the call can be made again. "
            f'Example: body={{"uid": "{EXAMPLE_UID}"}}.'
        ),
        response_model=Declined,
        # The user's own answer, as accepting is: low, and it tells what it would do
        openapi_extra={"x-twake-risk": "low", "x-twake-preview": True},
    )
    async def decline_invitation(
        invitation: Invitation,
        user: Annotated[User, Depends(caller)],
        preview: Previewing,
    ) -> Declined | JSONResponse:
        return await _answer(calendar, invitation, user, preview, "DECLINED", Declined, now)

    return routes


def routers(
    calendar: Calendar, caller: CallerDependency, now: Callable[[], datetime]
) -> list[APIRouter]:
    """The routers of the invitations' contracts, one each; now gives the date and time a whole
    series is answered from."""
    return [_accept(calendar, caller, now), _decline(calendar, caller, now)]
