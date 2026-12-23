from typing import Any

import pytest
from httpx import AsyncClient, Response

from tests.conftest import AS_MMAUDET, allowed_after, asking_preview, preview_of
from tests.fakes import MMAUDET, FakeBoundary, attendee
from tests.test_meeting_invite import ALICE, HREF, UID, meeting, plant, stored

MEETINGS = "/contracts/v1/calendar/meetings"
LATER = {"start": "2026-10-13T16:00:00+02:00", "end": "2026-10-13T17:00:00+02:00"}


async def update(client: AsyncClient, *headers: dict[str, str], **body: Any) -> Response:
    sent = AS_MMAUDET | {name: value for more in headers for name, value in more.items()}
    return await client.patch(MEETINGS, json={"uid": UID} | body, headers=sent)


def vevent_props(boundary: FakeBoundary) -> dict[str, list[Any]]:
    (vevent,) = [component for component in stored(boundary)[2] if component[0] == "vevent"]
    return {prop[0]: prop for prop in vevent[1] if prop[0] != "attendee"}


def attendees_of(boundary: FakeBoundary) -> dict[str, dict[str, Any]]:
    (vevent,) = [component for component in stored(boundary)[2] if component[0] == "vevent"]
    return {prop[3]: prop[1] for prop in vevent[1] if prop[0] == "attendee"}


async def test_a_new_title_keeps_the_answers_and_raises_the_sequence(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())

    response = await update(client, title=" Design review, take two ")

    assert response.status_code == 200, response.text
    assert response.json() == {"uid": UID, "changed": ["title"]}
    props = vevent_props(boundary)
    assert props["summary"][3] == "Design review, take two"
    assert props["sequence"][3] == 1
    assert props["dtstamp"][3] != meeting()[2][0][1][1][3]
    assert props["dtstart"] == [
        "dtstart",
        {"tzid": "Europe/Paris"},
        "date-time",
        "2026-10-13T15:00:00",
    ]
    assert attendees_of(boundary)[f"mailto:{ALICE}"]["partstat"] == "ACCEPTED"


async def test_a_new_time_asks_every_attendee_but_the_organizer_to_answer_again(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())

    response = await update(client, **LATER)

    assert response.status_code == 200, response.text
    assert response.json() == {"uid": UID, "changed": ["time"]}
    props = vevent_props(boundary)
    assert props["dtstart"] == [
        "dtstart",
        {"tzid": "Europe/Paris"},
        "date-time",
        "2026-10-13T16:00:00",
    ]
    assert props["dtend"] == ["dtend", {"tzid": "Europe/Paris"}, "date-time", "2026-10-13T17:00:00"]
    attendees = attendees_of(boundary)
    assert attendees[f"mailto:{ALICE}"] == {"partstat": "NEEDS-ACTION", "rsvp": "TRUE"}
    assert attendees[f"mailto:{MMAUDET}"]["partstat"] == "ACCEPTED"
    zones = [component for component in stored(boundary)[2] if component[0] == "vtimezone"]
    assert [prop[3] for zone in zones for prop in zone[1] if prop[0] == "tzid"] == ["Europe/Paris"]


async def test_an_empty_location_takes_it_out(client: AsyncClient, boundary: FakeBoundary) -> None:
    plant(boundary, meeting(["location", {}, "text", "Room 4"]))

    response = await update(client, location="  ")

    assert response.status_code == 200, response.text
    assert response.json()["changed"] == ["location"]
    assert "location" not in vevent_props(boundary)


async def test_a_call_that_changes_nothing_writes_and_mails_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())

    response = await update(
        client, title="Design review", start="2026-10-13T13:00:00Z", end="2026-10-13T14:00:00Z"
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"uid": UID, "changed": []}
    assert boundary.calendar.writes == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="nothing to change"),
        pytest.param({"start": LATER["start"]}, id="start alone"),
        pytest.param({"title": "  "}, id="blank title"),
        pytest.param({"start": LATER["end"], "end": LATER["start"]}, id="ends before it starts"),
        pytest.param({"start": "2026-10-13T16:00:00", "end": LATER["end"]}, id="no offset"),
        pytest.param({"attendees": [ALICE]}, id="another field"),
    ],
)
async def test_a_change_that_cannot_be_made_is_refused_and_writes_nothing(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, Any]
) -> None:
    plant(boundary, meeting())

    response = await update(client, **body)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.calendar.writes == []


@pytest.mark.parametrize(
    ("jcal", "code"),
    [
        pytest.param(meeting(organizer=ALICE), "not_organizer", id="someone else's"),
        pytest.param(
            meeting(["rrule", {}, "recur", {"freq": "WEEKLY", "count": 3}]),
            "recurring_meeting",
            id="repeats",
        ),
    ],
)
async def test_a_meeting_the_user_cannot_change_is_refused(
    client: AsyncClient, boundary: FakeBoundary, jcal: list[Any], code: str
) -> None:
    plant(boundary, jcal)

    response = await update(client, title="Other")

    assert response.status_code == 409
    assert response.json()["code"] == code
    assert boundary.calendar.writes == []


async def test_an_unknown_meeting_is_not_found(client: AsyncClient) -> None:
    response = await update(client, title="Other")

    assert response.status_code == 404
    assert response.json()["code"] == "event_not_found"


@pytest.mark.parametrize(
    ("language", "summary"),
    [
        (
            "fr",
            "Modifier « Design review », mardi 13 octobre 2026 de 15 h à 16 h :\n"
            "Titre : « Demo », au lieu de « Design review »\n"
            "Horaire : mardi 13 octobre 2026 de 16 h à 17 h, au lieu de mardi 13 octobre 2026 de"
            " 15 h à 16 h\n"
            f"Twake Agenda prévient par mail <{ALICE}>, y compris les personnes extérieures à ton"
            " organisation. Avec le nouvel horaire, chacun doit répondre à nouveau.",
        ),
        (
            "en",
            "Change “Design review”, Tuesday 13 October 2026 from 15:00 to 16:00:\n"
            "Title: “Demo”, instead of “Design review”\n"
            "Time: Tuesday 13 October 2026 from 16:00 to 17:00, instead of Tuesday 13 October 2026"
            " from 15:00 to 16:00\n"
            f"Twake Calendar emails <{ALICE}>, people outside your organization included. With the"
            " new time, each of them is asked to answer again.",
        ),
    ],
)
async def test_a_preview_tells_each_change_and_whom_it_mails_and_writes_nothing(
    client: AsyncClient, boundary: FakeBoundary, language: str, summary: str
) -> None:
    plant(boundary, meeting())

    response = await update(client, asking_preview(language), title="Demo", **LATER)

    told, _ = preview_of(response)
    assert told == summary
    assert boundary.calendar.writes == []


async def test_a_preview_of_a_meeting_so_already_tells_nothing_is_sent(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())

    response = await update(client, asking_preview("en"), title="Design review")

    told, _ = preview_of(response)
    assert told == "“Design review” is like this already: nothing changes, nothing is sent."


async def test_the_owner_who_allowed_the_change_gets_it(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    _, digest = preview_of(await update(client, asking_preview("fr"), **LATER))

    response = await update(client, allowed_after(digest), **LATER)

    assert response.status_code == 200, response.text
    assert boundary.calendar.writes == [HREF]


async def test_a_meeting_changed_since_the_preview_is_left_as_it_is(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    _, digest = preview_of(await update(client, asking_preview("fr"), **LATER))
    plant(boundary, meeting(attendee("carol@twake.test", "NEEDS-ACTION", rsvp="TRUE")))

    response = await update(client, allowed_after(digest), **LATER)

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert boundary.calendar.writes == []


def with_times(jcal: list[Any], start: list[Any], end: list[Any], *more: list[Any]) -> list[Any]:
    """The meeting with those DTSTART and DTEND, and more components, such as a VTIMEZONE."""
    (vevent,) = jcal[2]
    props = [prop for prop in vevent[1] if prop[0] not in ("dtstart", "dtend")]
    return [jcal[0], jcal[1], [["vevent", [*props, start, end], []], *more]]


def zones_of(boundary: FakeBoundary) -> list[str]:
    return [
        prop[3]
        for component in stored(boundary)[2]
        if component[0] == "vtimezone"
        for prop in component[1]
        if prop[0] == "tzid"
    ]


ALL_DAY = [["dtstart", {}, "date", "2026-10-13"], ["dtend", {}, "date", "2026-10-14"]]


async def test_a_meeting_of_whole_days_takes_no_times_and_is_left_as_it_is(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, with_times(meeting(), *ALL_DAY))

    response = await update(client, **LATER)

    assert response.status_code == 409
    assert response.json()["code"] == "all_day_meeting"
    assert boundary.calendar.writes == []


async def test_a_meeting_of_whole_days_takes_a_new_title(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, with_times(meeting(), *ALL_DAY))

    response = await update(client, title="Offsite")

    assert response.status_code == 200, response.text
    assert vevent_props(boundary)["dtstart"] == ALL_DAY[0]


async def test_a_floating_meeting_moved_is_written_in_the_users_zone(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(
        boundary,
        with_times(
            meeting(),
            ["dtstart", {}, "date-time", "2026-10-13T15:00:00"],
            ["dtend", {}, "date-time", "2026-10-13T16:00:00"],
        ),
    )

    response = await update(client, **LATER)

    assert response.status_code == 200, response.text
    props = vevent_props(boundary)
    assert props["dtstart"] == [
        "dtstart",
        {"tzid": "Europe/Paris"},
        "date-time",
        "2026-10-13T16:00:00",
    ]
    assert zones_of(boundary) == ["Europe/Paris"]


async def test_a_meeting_that_lasts_a_duration_ends_at_its_new_end(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(
        boundary,
        with_times(
            meeting(),
            ["dtstart", {"tzid": "Europe/Paris"}, "date-time", "2026-10-13T15:00:00"],
            ["duration", {}, "duration", "PT1H"],
        ),
    )

    response = await update(client, start=LATER["start"], end="2026-10-13T18:00:00+02:00")

    assert response.status_code == 200, response.text
    props = vevent_props(boundary)
    assert "duration" not in props
    assert props["dtend"][3] == "2026-10-13T18:00:00"


async def test_the_organizer_written_without_mailto_keeps_their_answer(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    jcal = meeting()
    for prop in jcal[2][0][1]:
        if prop[0] == "attendee" and prop[3] == f"mailto:{MMAUDET}":
            prop[3] = MMAUDET.upper()
    plant(boundary, jcal)

    response = await update(client, **LATER)

    assert response.status_code == 200, response.text
    assert attendees_of(boundary)[MMAUDET.upper()]["partstat"] == "ACCEPTED"


async def test_a_meeting_in_utc_stays_in_utc(client: AsyncClient, boundary: FakeBoundary) -> None:
    plant(
        boundary,
        with_times(
            meeting(),
            ["dtstart", {}, "date-time", "2026-10-13T13:00:00Z"],
            ["dtend", {}, "date-time", "2026-10-13T14:00:00Z"],
        ),
    )

    response = await update(client, **LATER)

    assert response.status_code == 200, response.text
    props = vevent_props(boundary)
    assert props["dtstart"] == ["dtstart", {}, "date-time", "2026-10-13T14:00:00Z"]
    assert props["dtend"] == ["dtend", {}, "date-time", "2026-10-13T15:00:00Z"]
    assert zones_of(boundary) == []


async def test_a_meeting_in_a_zone_windows_names_moves_to_its_iana_zone(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    windows = "W. Europe Standard Time"
    outlook_zone = ["vtimezone", [["tzid", {}, "text", windows]], []]
    plant(
        boundary,
        with_times(
            meeting(),
            ["dtstart", {"tzid": windows}, "date-time", "2026-10-13T15:00:00"],
            ["dtend", {"tzid": windows}, "date-time", "2026-10-13T16:00:00"],
            outlook_zone,
        ),
    )

    response = await update(client, **LATER)

    assert response.status_code == 200, response.text
    props = vevent_props(boundary)
    assert props["dtstart"] == [
        "dtstart",
        {"tzid": "Europe/Berlin"},
        "date-time",
        "2026-10-13T16:00:00",
    ]
    # The zone the meeting no longer names leaves with its times
    assert zones_of(boundary) == ["Europe/Berlin"]


async def test_a_preview_tells_the_new_place_and_description_and_that_nobody_is_mailed(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    alone = meeting()
    alone[2][0][1] = [prop for prop in alone[2][0][1] if prop[3] != f"mailto:{ALICE}"]
    plant(boundary, alone)

    response = await update(
        client, asking_preview("en"), location="Room 5", description="Agenda: the demo"
    )

    told, _ = preview_of(response)
    assert told == (
        "Change “Design review”, Tuesday 13 October 2026 from 15:00 to 16:00:\n"
        "Location: “Room 5”, instead of none\n"
        "Description:\n"
        "\tAgenda: the demo\n"
        "The meeting invites nobody else: no email is sent."
    )


async def test_a_meeting_the_organizer_changes_meanwhile_is_left_as_they_made_it(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    theirs = meeting(["location", {}, "text", "Room 4"])
    boundary.calendar.before_write = lambda: plant(boundary, theirs)

    response = await update(client, **LATER)

    assert response.status_code == 409
    assert response.json()["code"] == "event_changed"
    assert stored(boundary) == theirs


async def test_a_call_made_again_after_a_write_calendar_kept_mails_nobody_again(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    boundary.calendar.failing_writes = "landed"
    first = await update(client, **LATER)
    boundary.calendar.failing_writes = None

    again = await update(client, **LATER)

    assert first.status_code == 502
    assert again.status_code == 200, again.text
    assert again.json() == {"uid": UID, "changed": []}
    assert boundary.calendar.writes == [HREF]
