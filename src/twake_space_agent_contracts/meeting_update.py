"""calendar.meeting.update.v1: the user changes the title, the time, the location or the
description of a meeting they organize, and Calendar mails its attendees."""

import copy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from twake_space_agent_contracts.calendar import (
    Calendar,
    CalendarEvent,
    _cal_address,
    stamp_of,
    written_at,
)
from twake_space_agent_contracts.calendar_previews import when_it_takes_place
from twake_space_agent_contracts.caller import CallerDependency, User
from twake_space_agent_contracts.event_create import (
    LONGEST_DESCRIPTION,
    LONGEST_LOCATION,
    LONGEST_TITLE,
    _trimmed,
)
from twake_space_agent_contracts.invitations import EXAMPLE_UID
from twake_space_agent_contracts.meeting_create import _check_period, _who
from twake_space_agent_contracts.meeting_invite import _check
from twake_space_agent_contracts.previews import (
    BUDGET,
    Language,
    Previewing,
    digest_of,
    excerpt,
    one_line,
    quoted,
    shown_size,
)
from twake_space_agent_contracts.problems import Problem, invalid_request
from twake_space_agent_contracts.zones import vtimezone, windows_zone, zone_named

Change = Literal["title", "time", "location", "description"]


# The UID comes in the body, as for inviting people: the gateway routes a path parameter as one
# segment, and a UID may hold slashes
class MeetingChanges(BaseModel):
    """What to change in a meeting the user organizes, by the UID of its event: what the call
    leaves out stays as it is."""

    model_config = ConfigDict(extra="forbid")

    uid: Annotated[
        str,
        Field(
            min_length=1,
            description="The UID of the meeting, as create_meeting or list_calendar_events gives "
            "it.",
        ),
    ]
    title: Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=LONGEST_TITLE,
            description=f"The new title, plain text, {LONGEST_TITLE} characters at most.",
        ),
    ] = None
    start: Annotated[
        AwareDatetime | None,
        Field(description="When it starts now, an RFC 3339 time with its offset, given with end."),
    ] = None
    end: Annotated[
        AwareDatetime | None,
        Field(description="When it ends now, an RFC 3339 time with its offset, given with start."),
    ] = None
    location: Annotated[
        str | None,
        Field(
            max_length=LONGEST_LOCATION,
            description=f"Where it takes place now, plain text, {LONGEST_LOCATION} characters at "
            "most; an empty one takes it out.",
        ),
    ] = None
    description: Annotated[
        str | None,
        Field(
            max_length=LONGEST_DESCRIPTION,
            description=f"What it is for now, plain text, {LONGEST_DESCRIPTION} characters at "
            "most; an empty one takes it out.",
        ),
    ] = None


class ChangedMeeting(BaseModel):
    """What the call changed in the meeting."""

    uid: str
    changed: list[Change] = Field(
        description="What changed, in this order: title, time, location, description. Empty when "
        "the meeting was so already, and nobody was mailed."
    )


@dataclass(frozen=True)
class _Words:
    """What a preview of changing a meeting tells the owner, in one language."""

    untitled: str
    change: str
    colon: str
    title: str
    time: str
    location: str
    description: str
    instead: str
    instead_of_none: str
    removed: str
    told: str
    asked_again: str
    nobody: str
    nothing: str


_WORDS: dict[Language, _Words] = {
    "fr": _Words(
        untitled="la réunion sans titre",
        change="Modifier {title}",
        colon=" :",
        title="Titre",
        time="Horaire",
        location="Lieu",
        description="Description",
        instead="{label} : {value}, au lieu de {before}",
        instead_of_none="{label} : {value}, au lieu d'aucun",
        removed="{label} retiré",
        told="Twake Agenda prévient par mail {who}, y compris les personnes extérieures à ton "
        "organisation.",
        asked_again="Avec le nouvel horaire, chacun doit répondre à nouveau.",
        nobody="La réunion n'invite personne d'autre : aucun mail n'est envoyé.",
        nothing="{title} est déjà ainsi : rien ne change, rien n'est envoyé.",
    ),
    "en": _Words(
        untitled="the untitled meeting",
        change="Change {title}",
        colon=":",
        title="Title",
        time="Time",
        location="Location",
        description="Description",
        instead="{label}: {value}, instead of {before}",
        instead_of_none="{label}: {value}, instead of none",
        removed="{label} removed",
        told="Twake Calendar emails {who}, people outside your organization included.",
        asked_again="With the new time, each of them is asked to answer again.",
        nobody="The meeting invites nobody else: no email is sent.",
        nothing="{title} is like this already: nothing changes, nothing is sent.",
    ),
}


def _titled(title: str | None, language: Language) -> str:
    shown = one_line(title, LONGEST_TITLE)
    return quoted(shown, language) if shown else _WORDS[language].untitled


def _when(event: CalendarEvent, zone: ZoneInfo | None, language: Language) -> str:
    return when_it_takes_place(event, zone, language) or "?"


def _summary(
    event: CalendarEvent,
    changed: CalendarEvent,
    changes: list[Change],
    zone: ZoneInfo | None,
    language: Language,
) -> str:
    """What changing the meeting does, as the owner reads it: each change, as it would be and as
    it was, the times in their zone, whom Calendar mails, and that a new time asks them to answer
    again."""
    words = _WORDS[language]
    change = words.change.format(title=_titled(event.title, language))
    lines = [", ".join([change, _when(event, zone, language)]) + words.colon]
    if "title" in changes:
        lines.append(
            words.instead.format(
                label=words.title,
                value=_titled(changed.title, language),
                before=_titled(event.title, language),
            )
        )
    if "time" in changes:
        lines.append(
            words.instead.format(
                label=words.time,
                value=_when(changed, zone, language),
                before=_when(event, zone, language),
            )
        )
    if "location" in changes:
        if changed.location is None:
            lines.append(words.removed.format(label=words.location))
        else:
            value = quoted(one_line(changed.location, LONGEST_LOCATION), language)
            if event.location is None:
                lines.append(words.instead_of_none.format(label=words.location, value=value))
            else:
                before = quoted(one_line(event.location, LONGEST_LOCATION), language)
                lines.append(words.instead.format(label=words.location, value=value, before=before))
    invited = sorted(event.invitees)
    tail = words.told.format(who=_who(invited, language)) if invited else words.nobody
    if invited and "time" in changes:
        tail += " " + words.asked_again
    if "description" in changes:
        if changed.description is None:
            lines.append(words.removed.format(label=words.description))
        else:
            head = "\n".join([*lines, words.description + words.colon])
            room = BUDGET - shown_size(head + "\n") - shown_size("\n" + tail)
            return head + "\n" + excerpt(changed.description, room, language) + "\n" + tail
    return "\n".join([*lines, tail])


def _replaced(props: list[list[Any]], name: str, prop: list[Any] | None) -> None:
    """The properties of that name taken out, and that one put in their place, if any."""
    props[:] = [found for found in props if found[0] != name] + ([prop] if prop else [])


def _changed(
    event: CalendarEvent,
    organizer: str,
    title: str | None,
    location: str | None,
    description: str | None,
    period: tuple[datetime, datetime] | None,
    zone: str | None,
    changes: list[Change],
    now: datetime,
) -> CalendarEvent:
    """The meeting with those changes, its SEQUENCE raised and stamped now, as an organizer's
    change is: a new time asks every attendee but the organizer to answer again, and writes the
    zone it is in, as iCalendar requires of each TZID."""
    jcal = copy.deepcopy(event.jcal)
    (vevent,) = [component for component in jcal[2] if component[0] == "vevent"]
    props: list[list[Any]] = vevent[1]
    if "title" in changes:
        _replaced(props, "summary", ["summary", {}, "text", title])
    for name, value in (("location", location), ("description", description)):
        if name in changes:
            _replaced(props, name, None if value is None else [name, {}, "text", value])
    if "time" in changes and period is not None:
        start, end = period
        _replaced(props, "dtstart", written_at("dtstart", start, zone))
        _replaced(props, "dtend", written_at("dtend", end, zone))
        _replaced(props, "duration", None)
        for prop in props:
            # Written with mailto: or without, as other calendars may write the organizer
            if prop[0] == "attendee" and (_cal_address(prop[3]) or "").lower() != organizer:
                prop[1]["partstat"] = "NEEDS-ACTION"
                prop[1]["rsvp"] = "TRUE"
        # The zones the meeting still names keep their VTIMEZONE, but the one of the new times,
        # written again for them
        named = {prop[1].get("tzid") for prop in props} - {zone}
        jcal[2] = [
            component
            for component in jcal[2]
            if component[0] != "vtimezone"
            or any(prop[0] == "tzid" and prop[3] in named for prop in component[1])
        ] + ([vtimezone(zone, start, end)] if zone is not None else [])
    sequence = next((prop[3] for prop in props if prop[0] == "sequence"), 0)
    sequence = sequence if isinstance(sequence, int) and not isinstance(sequence, bool) else 0
    _replaced(props, "sequence", ["sequence", {}, "integer", sequence + 1])
    _replaced(props, "dtstamp", stamp_of(now))
    return CalendarEvent(event.href, jcal, event.etag)


def _all_day() -> Problem:
    # Times would turn the meeting into one of hours, which every attendee is mailed and asked to
    # answer again for: the organizer moves its days in Calendar, which keeps them whole
    return Problem(
        status=409,
        code="all_day_meeting",
        title="All-day meeting",
        detail="The meeting takes whole days, which start and end, times, would turn into hours:"
        " the user moves it in Calendar. Its title, location and description change here."
        " Nothing was changed or sent.",
    )


def _same_time(event: CalendarEvent, start: datetime, end: datetime) -> bool:
    """Whether the meeting takes place at those times already; one whose times the contract
    cannot read does not."""
    try:
        period = event.period
    except Problem:
        return False
    return isinstance(period.start, datetime) and (period.start, period.end) == (start, end)


async def _zone(calendar: Calendar, user: User, event: CalendarEvent) -> str | None:
    """The zone a new time is written in: the one the meeting's start names, in the IANA database
    or as Windows names it, or UTC; else, as for a meeting called, the user's own, or UTC."""
    start = event.starts
    if start is not None and isinstance(start.value, datetime):
        if start.zone == "UTC":
            return None
        found = zone_named(start.zone) or windows_zone(start.zone)
        if found is not None:
            return found.key
    own = await calendar.own_time_zone(user)
    return own.key if own is not None else None


def router(calendar: Calendar, caller: CallerDependency) -> APIRouter:
    routes = APIRouter(prefix="/contracts/v1/calendar", tags=["calendar.meeting.update.v1"])

    @routes.patch(
        "/meetings",
        operation_id="update_meeting",
        summary="Change a meeting the user organizes",
        description=(
            "Changes the title, the time, the location or the description of a meeting the user "
            "you act for organizes, named by its UID: what the call leaves out stays as it is. "
            "Calendar mails every attendee of the change, people outside the user's organization "
            "too, and a new time asks each of them to answer again. start and end come together, "
            "RFC 3339 times with their offset, the meeting lasting at most 31 days, written in "
            "the zone it is in. An empty location or description takes it out. A call that "
            "changes nothing writes nothing and mails nobody. A meeting the user does not "
            "organize is refused with not_organizer, a cancelled one with meeting_cancelled, and "
            "one that repeats with recurring_meeting. New times for a meeting of whole days are "
            "refused with all_day_meeting, which the user moves in Calendar; its other fields "
            "change here. One that changed in Calendar while the call wrote is refused with "
            "event_changed, and the call can be made again. "
            f'Example: body={{"uid": "{EXAMPLE_UID}", "start": "2026-10-13T16:00:00+02:00", '
            '"end": "2026-10-13T17:00:00+02:00"}.'
        ),
        response_model=ChangedMeeting,
        # Mails every attendee, outsiders too: the owner confirms each call, shown what changes
        openapi_extra={"x-twake-risk": "high", "x-twake-preview": True},
    )
    async def update_meeting(
        changes: MeetingChanges,
        user: Annotated[User, Depends(caller)],
        preview: Previewing,
    ) -> ChangedMeeting | JSONResponse:
        asked = changes.model_fields_set - {"uid"}
        if not asked:
            raise invalid_request(
                "Give what changes: title, start and end, location or description."
            )
        if (changes.start is None) != (changes.end is None):
            raise invalid_request("start and end: A meeting moves with its start and its end.")
        title = None
        if changes.title is not None:
            title = changes.title.strip()
            if not title:
                raise invalid_request("title: A meeting's title cannot be blank.")
        period = None
        if changes.start is not None and changes.end is not None:
            _check_period(changes.start, changes.end)
            period = (changes.start, changes.end)
        location, description = _trimmed(changes.location), _trimmed(changes.description)
        owner = user.email.lower()
        event = _check(await calendar.find_event(user, changes.uid), owner)
        starts = event.starts
        if period is not None and starts is not None and not isinstance(starts.value, datetime):
            raise _all_day()
        changed: list[Change] = []
        if title is not None and title != event.title:
            changed.append("title")
        if period is not None and not _same_time(event, *period):
            changed.append("time")
        if changes.location is not None and location != event.location:
            changed.append("location")
        if changes.description is not None and description != event.description:
            changed.append("description")
        zone = await _zone(calendar, user, event) if "time" in changed else None
        # What the owner allows: these changes to the meeting as the calendar holds it, a new time
        # written in that zone
        digest = digest_of(event.href, event.jcal, changes.model_dump(mode="json"), zone)
        written = _changed(
            event, owner, title, location, description, period, zone, changed, datetime.now(UTC)
        )
        if preview.asked:
            shown_in = await calendar.time_zone(user)
            if not changed:
                nothing = _WORDS[preview.language].nothing
                summary = nothing.format(title=_titled(event.title, preview.language))
                return preview.answer(summary[0].upper() + summary[1:], digest)
            summary = _summary(event, written, changed, shown_in, preview.language)
            return preview.answer(summary, digest)
        preview.check(digest)
        if changed:
            await calendar.replace_event(user, written)
        return ChangedMeeting(uid=changes.uid, changed=changed)

    return routes
