import copy
from typing import Any

import pytest
from httpx import AsyncClient, Response

from tests.conftest import AS_MMAUDET, allowed_after, asking_preview, preview_of
from tests.fakes import (
    MMAUDET,
    MMAUDET_CALENDAR_ID,
    CalendarObject,
    FakeBoundary,
    attendee,
    email_of,
    jcal_event,
)

INVITE = "/contracts/v1/calendar/meetings/attendees"
UID = "5c4e9f2a-7b1d-4c3e-9a8f-2d6b0e1f3a7c"
HREF = f"/calendars/{MMAUDET_CALENDAR_ID}/{MMAUDET_CALENDAR_ID}/{UID}.ics"
ALICE, BOB, CAROL = email_of("alice"), email_of("bob"), email_of("carol")


def meeting(*more: list[Any], organizer: str | None = MMAUDET) -> list[Any]:
    """A meeting in the user's calendar, as esn-sabre gives it: its organizer as chair, Alice who
    accepted, and any more properties."""
    people = (
        [
            ["organizer", {}, "cal-address", f"mailto:{organizer}"],
            attendee(organizer, "ACCEPTED", role="CHAIR"),
            attendee(ALICE, "ACCEPTED"),
        ]
        if organizer is not None
        else []
    )
    return jcal_event(
        UID,
        "2026-10-13T15:00:00",
        "2026-10-13T16:00:00",
        ["summary", {}, "text", "Design review"],
        *people,
        ["sequence", {}, "integer", 0],
        *more,
    )


def plant(boundary: FakeBoundary, jcal: list[Any]) -> None:
    boundary.calendar.objects[HREF] = CalendarObject(MMAUDET_CALENDAR_ID, jcal)


def stored(boundary: FakeBoundary) -> list[Any]:
    return boundary.calendar.objects[HREF].jcal


async def invite(
    client: AsyncClient, attendees: list[str], *headers: dict[str, str], **body: Any
) -> Response:
    sent = AS_MMAUDET | {name: value for more in headers for name, value in more.items()}
    return await client.post(INVITE, json={"uid": UID, "attendees": attendees} | body, headers=sent)


async def test_the_people_not_invited_yet_are_added_and_nothing_else_changes(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())

    response = await invite(client, [BOB.upper(), ALICE])

    assert response.status_code == 200, response.text
    assert response.json() == {"uid": UID, "added": [BOB], "attendees": [ALICE, BOB]}
    expected = meeting()
    expected[2][0][1] = [prop for prop in expected[2][0][1] if prop[0] != "dtstamp"]
    (stamp,) = [prop for prop in stored(boundary)[2][0][1] if prop[0] == "dtstamp"]
    assert stamp[3] != "2026-10-06T09:00:00Z"
    expected[2][0][1] += [
        stamp,
        [
            "attendee",
            {
                "partstat": "NEEDS-ACTION",
                "role": "REQ-PARTICIPANT",
                "rsvp": "TRUE",
                "cutype": "INDIVIDUAL",
            },
            "cal-address",
            f"mailto:{BOB}",
        ],
    ]
    # Alice keeps her answer, and the meeting its times, title and sequence; it is stamped anew
    assert stored(boundary) == expected
    assert boundary.calendar.writes == [HREF]


async def test_inviting_people_invited_already_writes_and_mails_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())

    response = await invite(client, [ALICE])

    assert response.status_code == 200, response.text
    assert response.json() == {"uid": UID, "added": [], "attendees": [ALICE]}
    assert boundary.calendar.writes == []


async def test_a_meeting_the_same_call_completed_already_is_left_as_it_is(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    first = await invite(client, [BOB])

    again = await invite(client, [BOB])

    assert again.status_code == 200, again.text
    assert again.json() == first.json() | {"added": []}
    assert boundary.calendar.writes == [HREF]


async def test_a_meeting_called_by_the_contract_takes_more_people(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    called = await client.post(
        "/contracts/v1/calendar/meetings",
        json={
            "title": "Design review",
            "start": "2026-10-13T15:00:00+02:00",
            "end": "2026-10-13T16:00:00+02:00",
            "attendees": [ALICE],
        },
        headers=AS_MMAUDET,
    )
    uid = called.json()["uid"]

    response = await client.post(INVITE, json={"uid": uid, "attendees": [BOB]}, headers=AS_MMAUDET)

    assert response.status_code == 200, response.text
    assert response.json() == {"uid": uid, "added": [BOB], "attendees": [ALICE, BOB]}


async def test_an_unknown_meeting_is_not_found(client: AsyncClient, boundary: FakeBoundary) -> None:
    response = await invite(client, [BOB])

    assert response.status_code == 404
    assert response.json()["code"] == "event_not_found"


@pytest.mark.parametrize(
    ("jcal", "code"),
    [
        pytest.param(meeting(organizer=ALICE), "not_organizer", id="someone else's"),
        pytest.param(meeting(organizer=None), "not_organizer", id="nobody organizes it"),
        pytest.param(
            meeting(["status", {}, "text", "CANCELLED"]), "meeting_cancelled", id="cancelled"
        ),
        pytest.param(
            meeting(["rrule", {}, "recur", {"freq": "WEEKLY", "count": 3}]),
            "recurring_meeting",
            id="repeats",
        ),
    ],
)
async def test_a_meeting_the_user_cannot_invite_people_to_is_refused_and_left_as_it_is(
    client: AsyncClient, boundary: FakeBoundary, jcal: list[Any], code: str
) -> None:
    plant(boundary, copy.deepcopy(jcal))

    response = await invite(client, [BOB])

    assert response.status_code == 409
    assert response.json()["code"] == code
    assert boundary.calendar.writes == []


@pytest.mark.parametrize(
    ("attendees", "more", "code"),
    [
        pytest.param([], {}, "invalid_request", id="nobody"),
        pytest.param([f"p{n}@twake.test" for n in range(11)], {}, "invalid_request", id="11"),
        pytest.param(["not an address"], {}, "invalid_email", id="not an email"),
        pytest.param([MMAUDET], {}, "invalid_request", id="the user"),
        pytest.param([BOB], {"uid": ""}, "invalid_request", id="no uid"),
        pytest.param([BOB], {"title": "Other"}, "invalid_request", id="another field"),
    ],
)
async def test_people_who_cannot_be_invited_are_refused_and_nothing_is_written(
    client: AsyncClient,
    boundary: FakeBoundary,
    attendees: list[str],
    more: dict[str, Any],
    code: str,
) -> None:
    plant(boundary, meeting())

    response = await invite(client, attendees, **more)

    assert response.status_code == 400
    assert response.json()["code"] == code
    assert boundary.calendar.writes == []


async def test_a_meeting_the_organizer_changes_meanwhile_is_left_as_they_made_it(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    theirs = meeting(attendee(CAROL, "NEEDS-ACTION", rsvp="TRUE"))
    boundary.calendar.before_write = lambda: plant(boundary, theirs)

    response = await invite(client, [BOB])

    assert response.status_code == 409
    assert response.json()["code"] == "event_changed"
    assert stored(boundary) == theirs


async def test_a_call_made_again_after_a_write_calendar_kept_mails_nobody_again(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    boundary.calendar.failing_writes = "landed"
    first = await invite(client, [BOB])
    boundary.calendar.failing_writes = None

    again = await invite(client, [BOB])

    assert first.status_code == 502
    assert again.status_code == 200, again.text
    assert again.json() == {"uid": UID, "added": [], "attendees": [ALICE, BOB]}
    assert boundary.calendar.writes == [HREF]


async def test_a_meeting_read_without_its_etag_is_written_and_the_log_says_so(
    client: AsyncClient, boundary: FakeBoundary, caplog: pytest.LogCaptureFixture
) -> None:
    plant(boundary, meeting())
    boundary.calendar.no_etags = True

    response = await invite(client, [BOB])

    assert response.status_code == 200, response.text
    assert boundary.calendar.writes == [HREF]
    assert f"Calendar gave {HREF} without an ETag" in caplog.text


async def test_a_preview_names_ten_people_of_the_longest_addresses_each(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    # The owner allows mails to each of them: none may hide behind "and 3 others"
    plant(boundary, meeting())
    longest = [f"{n}{'x' * 298}@{'d' * 8}.example.com" for n in range(10)]
    assert all(len(address) == 320 for address in longest)

    response = await invite(client, longest, asking_preview("en"))

    told, _ = preview_of(response)
    assert all(f"<{address}>" in told for address in longest)
    assert "others" not in told


async def test_an_unavailable_calendar_is_a_bad_gateway(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.calendar.down = True

    response = await invite(client, [BOB])

    assert response.status_code == 502
    assert response.json()["code"] == "calendar_unavailable"


@pytest.mark.parametrize(
    ("language", "summary"),
    [
        (
            "fr",
            f"Inviter <{BOB}>, <{CAROL}> à « Design review », mardi 13 octobre 2026 de 15 h à"
            f" 16 h\nRien n'est envoyé à <{ALICE}>, que la réunion invite déjà.\n"
            "Twake Agenda leur envoie une invitation par mail, y compris aux personnes extérieures"
            " à ton organisation.",
        ),
        (
            "en",
            f"Invite <{BOB}>, <{CAROL}> to “Design review”, Tuesday 13 October 2026 from 15:00 to"
            f" 16:00\nNothing is sent to <{ALICE}>, whom the meeting invites already.\n"
            "Twake Calendar emails each of them an invitation, people outside your organization"
            " included.",
        ),
    ],
)
async def test_a_preview_names_each_person_invited_and_writes_nothing(
    client: AsyncClient, boundary: FakeBoundary, language: str, summary: str
) -> None:
    plant(boundary, meeting())

    response = await invite(client, [BOB, ALICE, CAROL], asking_preview(language))

    told, _ = preview_of(response)
    assert told == summary
    assert boundary.calendar.writes == []


async def test_a_preview_of_people_invited_already_tells_nothing_is_sent(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())

    response = await invite(client, [ALICE], asking_preview("en"))

    told, _ = preview_of(response)
    assert told == (
        f"Nothing to send: “Design review” invites <{ALICE}> already, Tuesday 13 October 2026"
        " from 15:00 to 16:00."
    )


async def test_a_preview_refuses_what_inviting_would_refuse(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting(organizer=ALICE))

    response = await invite(client, [BOB], asking_preview("fr"))

    assert response.status_code == 409
    assert response.json()["code"] == "not_organizer"


async def test_the_owner_who_allowed_what_they_were_shown_gets_the_people_invited(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    _, digest = preview_of(await invite(client, [BOB], asking_preview("fr")))

    response = await invite(client, [BOB], allowed_after(digest))

    assert response.status_code == 200, response.text
    assert response.json()["added"] == [BOB]


async def test_a_meeting_changed_since_the_preview_is_left_as_it_is(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    plant(boundary, meeting())
    _, digest = preview_of(await invite(client, [BOB], asking_preview("fr")))
    plant(boundary, meeting(attendee(CAROL, "NEEDS-ACTION", rsvp="TRUE")))

    response = await invite(client, [BOB], allowed_after(digest))

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert boundary.calendar.writes == []
