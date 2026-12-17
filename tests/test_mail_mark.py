from typing import Any

import pytest
from httpx import AsyncClient, Response

from tests.conftest import AS_MMAUDET, allowed_after, asking_preview, preview_of
from tests.fakes import INBOX, FakeBoundary
from tests.test_mail_batch import deliver_two
from tests.test_mail_labels import counted, keywords_of, outcome
from tests.test_mail_move import BOSS, EMAILS, problem, writes

# The mailboxes the emails are delivered to, arranged for each test here too
from tests.test_mail_move import mailboxes as mailboxes
from tests.test_openapi import refusal


async def mark(
    client: AsyncClient, email_id: str, body: Any, headers: dict[str, str] | None = None
) -> Response:
    return await client.post(
        f"{EMAILS}/{email_id}/mark", json=body, headers=AS_MMAUDET | (headers or {})
    )


async def mark_several(
    client: AsyncClient, body: Any, headers: dict[str, str] | None = None
) -> Response:
    return await client.post(f"{EMAILS}/mark", json=body, headers=AS_MMAUDET | (headers or {}))


@pytest.mark.parametrize(
    ("body", "start", "patch", "end"),
    [
        pytest.param({"read": True}, {}, {"keywords/$seen": True}, {"$seen": True}, id="read"),
        pytest.param({"read": False}, {"$seen": True}, {"keywords/$seen": None}, {}, id="unread"),
        pytest.param(
            {"flagged": True}, {}, {"keywords/$flagged": True}, {"$flagged": True}, id="flagged"
        ),
        pytest.param(
            {"flagged": False},
            {"$flagged": True},
            {"keywords/$flagged": None},
            {},
            id="unflagged",
        ),
        pytest.param(
            {"read": True, "flagged": True},
            {},
            {"keywords/$seen": True, "keywords/$flagged": True},
            {"$seen": True, "$flagged": True},
            id="read and flagged",
        ),
        pytest.param(
            {"read": False, "flagged": False},
            {"$seen": True, "$flagged": True},
            {"keywords/$seen": None, "keywords/$flagged": None},
            {},
            id="unread and unflagged",
        ),
        pytest.param(
            {"read": True},
            {"$flagged": True},
            {"keywords/$seen": True},
            {"$seen": True, "$flagged": True},
            id="read, flagged already",
        ),
    ],
)
async def test_the_user_marks_an_email_read_or_flagged(
    client: AsyncClient,
    boundary: FakeBoundary,
    body: dict[str, bool],
    start: dict[str, bool],
    patch: dict[str, bool | None],
    end: dict[str, bool],
) -> None:
    boundary.tmail.deliver("email-1", INBOX, keywords=start | {"other": True})

    response = await mark(client, "email-1", body)

    assert response.status_code == 200, response.text
    assert response.json() == {"email_id": "email-1", "read": None, "flagged": None} | body
    # A patch of the keywords the call names only, that leaves the others alone
    [write] = writes(boundary)
    assert write.arguments["update"] == {"email-1": patch}
    assert set(write.arguments) == {"accountId", "update"}
    assert keywords_of(boundary, "email-1") == end | {"other": True}


@pytest.mark.parametrize("email_id", ["email-boss", "email-unknown"], ids=["shared", "unknown"])
async def test_an_email_outside_the_users_own_mailboxes_is_not_marked(
    client: AsyncClient, boundary: FakeBoundary, email_id: str
) -> None:
    boundary.tmail.deliver("email-boss", BOSS)

    response = await mark(client, email_id, {"read": True})

    assert response.status_code == 404
    assert response.json() == problem(
        "email_not_found",
        "Email not found",
        404,
        f"The user has no email {email_id} in their own mailboxes.",
    )
    assert writes(boundary) == []


async def test_a_mark_tmail_refuses_is_a_bad_gateway(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.refused_update = "forbidden"
    boundary.tmail.deliver("email-1", INBOX)

    response = await mark(client, "email-1", {"flagged": True})

    assert response.status_code == 502
    assert response.json()["code"] == "mail_unavailable"
    assert response.json()["detail"] == "Mail answered forbidden to Email/set."


NO_MARK = [
    pytest.param({}, id="nothing to mark"),
    pytest.param({"read": None}, id="a null read"),
    pytest.param({"read": None, "flagged": None}, id="two nulls"),
    pytest.param({"read": True, "starred": True}, id="a field it does not take"),
]
"""Bodies of mark_email that ask for no mark."""


@pytest.mark.parametrize("body", NO_MARK)
async def test_a_mark_that_asks_for_nothing_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, Any]
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    response = await mark(client, "email-1", body)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


async def test_the_gateway_refuses_a_mark_that_asks_for_nothing(client: AsyncClient) -> None:
    document: dict[str, Any] = (await client.get("/openapi.json")).json()
    operation = document["paths"][f"{EMAILS}/{{email_id}}/mark"]["post"]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]

    assert refusal({}, schema, document) is not None
    assert refusal({"read": True, "starred": True}, schema, document) is not None
    assert refusal({"read": True}, schema, document) is None
    assert refusal({"flagged": False}, schema, document) is None
    assert refusal({"read": True, "flagged": True}, schema, document) is None


async def test_the_gateway_takes_a_batch_that_marks_one_thing_or_both(
    client: AsyncClient,
) -> None:
    document: dict[str, Any] = (await client.get("/openapi.json")).json()
    schema = document["paths"][f"{EMAILS}/mark"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    emails = {"email_ids": ["email-1"]}

    assert refusal(emails | {"read": True}, schema, document) is None
    assert refusal(emails | {"flagged": False}, schema, document) is None
    assert refusal(emails | {"read": True, "flagged": True}, schema, document) is None
    assert refusal(emails, schema, document) is not None
    assert refusal(emails | {"read": True, "starred": True}, schema, document) is not None


async def test_an_email_id_that_is_not_one_is_not_marked(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await mark(client, "email.1", {"read": True})

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


async def test_the_user_marks_several_emails_in_one_call(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    emails = ["email-1", "email-2", "email-3"]
    for email_id in emails:
        boundary.tmail.deliver(email_id, INBOX)

    response = await mark_several(client, {"email_ids": emails, "read": True, "flagged": True})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "read": True,
        "flagged": True,
        "counts": counted(updated=3),
        "emails": [outcome(email_id, "updated") for email_id in emails],
    }
    assert [keywords_of(boundary, email_id) for email_id in emails] == [
        {"$seen": True, "$flagged": True}
    ] * 3
    # One Email/set marks them all
    [write] = writes(boundary)
    assert write.arguments["update"] == {
        email_id: {"keywords/$seen": True, "keywords/$flagged": True} for email_id in emails
    }


async def test_each_email_of_a_batch_is_answered_with_what_became_of_it(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)
    boundary.tmail.deliver("email-boss", BOSS)
    boundary.tmail.deliver("email-refused", INBOX)
    boundary.tmail.refused_updates["email-refused"] = "forbidden"

    response = await mark_several(
        client,
        {
            "email_ids": ["email-1", "email-gone", "email-boss", "email-refused", "email-2"],
            "read": False,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "read": False,
        "flagged": None,
        "counts": counted(updated=2, not_found=2, refused=1),
        "emails": [
            outcome("email-1", "updated"),
            outcome("email-gone", "not_found"),
            outcome("email-boss", "not_found"),
            outcome(
                "email-refused",
                "refused",
                "mail_unavailable",
                "Mail answered forbidden to Email/set.",
            ),
            outcome("email-2", "updated"),
        ],
    }
    [write] = writes(boundary)
    assert sorted(write.arguments["update"]) == ["email-1", "email-2", "email-refused"]


async def test_fifty_emails_are_marked_in_one_request_each(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    emails = [f"email-{number}" for number in range(1, 51)]
    for email_id in emails:
        boundary.tmail.deliver(email_id, INBOX)

    response = await mark_several(client, {"email_ids": emails, "flagged": True})

    assert response.status_code == 200, response.text
    assert response.json()["counts"] == counted(updated=50)
    assert [call.name for call in boundary.tmail.calls].count("Email/get") == 1
    assert len(writes(boundary)) == 1


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"read": True}, id="no emails"),
        pytest.param({"email_ids": [], "read": True}, id="an empty list"),
        pytest.param(
            {"email_ids": [f"email-{n}" for n in range(51)], "read": True}, id="51 emails"
        ),
        pytest.param({"email_ids": ["email.1"], "read": True}, id="a bad id"),
        pytest.param({"email_ids": ["email-1"]}, id="nothing to mark"),
        pytest.param({"email_ids": ["email-1"], "read": None}, id="a null read"),
    ],
)
async def test_a_batch_that_is_not_whole_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, Any]
) -> None:
    response = await mark_several(client, body)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


async def test_an_email_given_twice_is_marked_once(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    response = await mark_several(client, {"email_ids": ["email-1", "email-1"], "read": True})

    assert response.json()["counts"] == counted(updated=1)
    assert len(response.json()["emails"]) == 1


async def test_a_preview_tells_the_owner_which_email_is_marked_how_and_writes_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)
    body = {"read": True, "flagged": True}

    in_english, _ = preview_of(await mark(client, "email-1", body, asking_preview("en")))
    in_french, _ = preview_of(await mark(client, "email-1", body, asking_preview("fr")))

    assert "Budget Q4" in in_english
    assert "Paul Martin" in in_english
    assert "Budget Q4" in in_french
    assert in_french != in_english
    assert writes(boundary) == []
    assert keywords_of(boundary, "email-1") == {}


async def test_a_preview_tells_each_mark_apart(client: AsyncClient, boundary: FakeBoundary) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    told = [
        preview_of(await mark(client, "email-1", body, asking_preview("en")))[0]
        for body in ({"read": True}, {"read": False}, {"flagged": True}, {"flagged": False})
    ]

    assert len(set(told)) == 4


async def test_a_preview_of_several_emails_names_them_and_writes_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)

    told, _ = preview_of(
        await mark_several(
            client, {"email_ids": ["email-1", "email-2"], "read": False}, asking_preview("en")
        )
    )

    assert "Budget Q4" in told
    assert "Réunion lundi" in told
    assert writes(boundary) == []


async def test_a_preview_refuses_what_the_mark_would_refuse(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await mark(client, "email-unknown", {"read": True}, asking_preview("fr"))

    assert response.status_code == 404
    assert response.json()["code"] == "email_not_found"


async def test_the_owner_who_allowed_what_they_were_shown_marks_the_email(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)
    _, digest = preview_of(await mark(client, "email-1", {"read": True}, asking_preview("fr")))

    response = await mark(client, "email-1", {"read": True}, allowed_after(digest))

    assert response.status_code == 200, response.text
    assert keywords_of(boundary, "email-1") == {"$seen": True}


async def test_an_email_read_since_the_preview_is_left_as_it_is(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)
    _, digest = preview_of(await mark(client, "email-1", {"flagged": True}, asking_preview("fr")))
    # The user reads it themselves before they say yes
    boundary.tmail.emails["email-1"]["keywords"] = {"$seen": True}

    response = await mark(client, "email-1", {"flagged": True}, allowed_after(digest))

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert writes(boundary) == []


async def test_the_owner_who_allowed_what_they_were_shown_marks_the_emails(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)
    body = {"email_ids": ["email-1", "email-2"], "read": True}
    _, digest = preview_of(await mark_several(client, body, asking_preview("fr")))

    response = await mark_several(client, body, allowed_after(digest))

    assert response.status_code == 200, response.text
    assert response.json()["counts"] == counted(updated=2)
