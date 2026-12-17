from typing import Any

import pytest
from httpx import AsyncClient, Response

from tests.conftest import AS_MMAUDET, allowed_after, asking_preview, preview_of
from tests.fakes import INBOX, MMAUDET, FakeBoundary, StoredLabel, email_of
from tests.test_mail_batch import ALICE, deliver_two
from tests.test_mail_move import BOSS, EMAILS, problem, writes

# The mailboxes the emails are delivered to, arranged for each test here too
from tests.test_mail_move import mailboxes as mailboxes
from tests.test_openapi import refusal

LABELS = "/contracts/v1/mail/labels"
CLIENTS = "lbl-clients"
URGENT = "lbl-urgent"
# What an email carries to have the label Clients: not its name, and never shown to the agent
CLIENTS_KEYWORD = "kw-7f3a91c2"
URGENT_KEYWORD = "kw-0b44d1e8"


def own_label(name: str, keyword: str, color: str | None = None) -> StoredLabel:
    return StoredLabel(
        MMAUDET,
        {
            "displayName": name,
            "keyword": keyword,
            "color": color,
            "description": "Only for me",
            "readOnly": False,
        },
    )


@pytest.fixture(autouse=True)
def labels(boundary: FakeBoundary) -> None:
    """The user's labels Clients, in blue, and Urgent, with no color; and the boss's own label,
    which the user has no part in."""
    boundary.tmail.labels[CLIENTS] = own_label("Clients", CLIENTS_KEYWORD, "#00ccdd")
    boundary.tmail.labels[URGENT] = own_label("Urgent", URGENT_KEYWORD)
    boundary.tmail.labels["lbl-boss"] = StoredLabel(
        email_of("boss"),
        {
            "displayName": "Secret",
            "keyword": "kw-secret",
            "color": None,
            "description": None,
            "readOnly": False,
        },
    )


async def post(
    client: AsyncClient,
    path: str,
    body: Any,
    headers: dict[str, str] | None = None,
) -> Response:
    return await client.post(path, json=body, headers=AS_MMAUDET | (headers or {}))


async def label(
    client: AsyncClient, email_id: str, body: Any, headers: dict[str, str] | None = None
) -> Response:
    return await post(client, f"{EMAILS}/{email_id}/labels", body, headers)


async def label_several(
    client: AsyncClient, body: Any, headers: dict[str, str] | None = None
) -> Response:
    return await post(client, f"{EMAILS}/labels", body, headers)


async def ask(client: AsyncClient, email_id: str, body: Any, language: str = "fr") -> Response:
    """The harness asks what labeling an email would do, before it asks the owner."""
    return await label(client, email_id, body, asking_preview(language))


async def ask_several(client: AsyncClient, body: Any, language: str = "fr") -> Response:
    return await label_several(client, body, asking_preview(language))


def keywords_of(boundary: FakeBoundary, email_id: str) -> dict[str, bool]:
    return dict(boundary.tmail.emails[email_id]["keywords"])


def outcome(
    email_id: str, what: str, code: str | None = None, detail: str | None = None
) -> dict[str, Any]:
    return {"email_id": email_id, "outcome": what, "code": code, "detail": detail}


def counted(updated: int = 0, not_found: int = 0, refused: int = 0) -> dict[str, int]:
    return {"updated": updated, "not_found": not_found, "refused": refused}


async def test_the_user_lists_their_own_labels_by_id_name_and_color(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await client.get(LABELS, headers=AS_MMAUDET)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "labels": [
            {"id": CLIENTS, "name": "Clients", "color": "#00ccdd"},
            {"id": URGENT, "name": "Urgent", "color": None},
        ]
    }
    assert [call.name for call in boundary.tmail.calls] == ["Label/get"]


async def test_the_keyword_of_a_label_stays_inside_the_contract(client: AsyncClient) -> None:
    listed = await client.get(LABELS, headers=AS_MMAUDET)

    assert listed.status_code == 200, listed.text
    assert "Clients" in listed.text
    assert CLIENTS_KEYWORD not in listed.text
    assert URGENT_KEYWORD not in listed.text
    assert "keyword" not in listed.text


async def test_a_user_without_labels_is_listed_none(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.labels.clear()

    response = await client.get(LABELS, headers=AS_MMAUDET)

    assert response.status_code == 200, response.text
    assert response.json() == {"labels": []}


async def test_labels_that_mail_cannot_give_are_a_bad_gateway(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.failing_method = "Label/get"

    response = await client.get(LABELS, headers=AS_MMAUDET)

    assert response.status_code == 502
    assert response.json()["code"] == "mail_unavailable"
    assert response.json()["detail"] == "Mail answered serverFail to Label/get."


@pytest.mark.parametrize(
    ("body", "keyword", "name"),
    [
        pytest.param({"label_id": CLIENTS}, CLIENTS_KEYWORD, "Clients", id="by its id"),
        pytest.param({"label_name": "Clients"}, CLIENTS_KEYWORD, "Clients", id="by its name"),
        pytest.param({"label_name": "cLIENTS"}, CLIENTS_KEYWORD, "Clients", id="whatever its case"),
        pytest.param({"label_id": URGENT}, URGENT_KEYWORD, "Urgent", id="another label"),
    ],
)
async def test_the_user_puts_a_label_on_an_email(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, str], keyword: str, name: str
) -> None:
    boundary.tmail.deliver("email-1", INBOX, keywords={"$seen": True})

    response = await label(client, "email-1", body | {"applied": True})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "email_id": "email-1",
        "label_id": CLIENTS if keyword == CLIENTS_KEYWORD else URGENT,
        "label_name": name,
        "applied": True,
    }
    # The label is the keyword Label/get gives, set by a patch that leaves the others alone
    assert keywords_of(boundary, "email-1") == {"$seen": True, keyword: True}
    [write] = writes(boundary)
    assert write.arguments["update"] == {"email-1": {f"keywords/{keyword}": True}}
    assert set(write.arguments) == {"accountId", "update"}
    assert "Label/get" in [call.name for call in boundary.tmail.calls]


async def test_the_user_takes_a_label_off_an_email(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX, keywords={"$seen": True, CLIENTS_KEYWORD: True})

    response = await label(client, "email-1", {"label_id": CLIENTS, "applied": False})

    assert response.status_code == 200, response.text
    assert response.json()["applied"] is False
    assert keywords_of(boundary, "email-1") == {"$seen": True}
    [write] = writes(boundary)
    assert write.arguments["update"] == {"email-1": {f"keywords/{CLIENTS_KEYWORD}": None}}


async def test_the_keyword_of_a_label_is_never_given_to_the_agent(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    answers = [
        await label(client, "email-1", {"label_id": CLIENTS, "applied": True}),
        await ask(client, "email-1", {"label_id": CLIENTS, "applied": True}, "en"),
        await label_several(
            client, {"email_ids": ["email-1"], "label_id": CLIENTS, "applied": True}
        ),
        await ask_several(client, {"email_ids": ["email-1"], "label_id": CLIENTS, "applied": True}),
    ]

    assert [answer.status_code for answer in answers] == [200] * 4
    assert [CLIENTS_KEYWORD in answer.text for answer in answers] == [False] * 4


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        pytest.param(
            {"label_id": "lbl-unknown"},
            "The user has no label lbl-unknown.",
            id="unknown",
        ),
        pytest.param(
            {"label_id": "lbl-boss"},
            "The user has no label lbl-boss.",
            id="another user's",
        ),
        pytest.param(
            {"label_name": "Secret"},
            "The user has no label named Secret.",
            id="another user's, by its name",
        ),
    ],
)
async def test_a_label_the_user_does_not_have_is_not_found(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, str], detail: str
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    response = await label(client, "email-1", body | {"applied": True})

    assert response.status_code == 404
    assert response.json() == problem("label_not_found", "Label not found", 404, detail)
    assert writes(boundary) == []


@pytest.mark.parametrize("email_id", ["email-boss", "email-unknown"], ids=["shared", "unknown"])
async def test_an_email_outside_the_users_own_mailboxes_is_not_labeled(
    client: AsyncClient, boundary: FakeBoundary, email_id: str
) -> None:
    boundary.tmail.deliver("email-boss", BOSS)

    response = await label(client, email_id, {"label_id": CLIENTS, "applied": True})

    assert response.status_code == 404
    assert response.json() == problem(
        "email_not_found",
        "Email not found",
        404,
        f"The user has no email {email_id} in their own mailboxes.",
    )
    assert writes(boundary) == []


async def test_a_label_tmail_refuses_is_a_bad_gateway(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.refused_update = "forbidden"
    boundary.tmail.deliver("email-1", INBOX)

    response = await label(client, "email-1", {"label_id": CLIENTS, "applied": True})

    assert response.status_code == 502
    assert response.json()["code"] == "mail_unavailable"
    assert response.json()["detail"] == "Mail answered forbidden to Email/set."


NO_SINGLE_LABEL = [
    pytest.param({"applied": True}, id="no label"),
    pytest.param({"label_id": CLIENTS, "label_name": "Clients", "applied": True}, id="two labels"),
    pytest.param({"label_id": None, "applied": True}, id="a null id"),
    pytest.param({"label_id": "lbl/clients", "applied": True}, id="a label id that is not one"),
    pytest.param({"label_name": "", "applied": True}, id="an empty name"),
    pytest.param({"label_name": "c" * 256, "applied": True}, id="a name of 256 characters"),
    pytest.param({"label_id": CLIENTS}, id="no applied"),
    pytest.param({"label_id": CLIENTS, "applied": None}, id="a null applied"),
    pytest.param({"label_id": CLIENTS, "applied": True, "keyword": "x"}, id="a field it lacks"),
]
"""Bodies of label_email that do not name exactly one label and say whether to apply it."""


@pytest.mark.parametrize("body", NO_SINGLE_LABEL)
async def test_a_label_that_names_no_single_label_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, Any]
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    response = await label(client, "email-1", body)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


@pytest.mark.parametrize("body", NO_SINGLE_LABEL)
async def test_the_gateway_refuses_a_label_that_names_no_single_label(
    client: AsyncClient, body: dict[str, Any]
) -> None:
    # The gateway checks each body against the document, before the service sees it
    document: dict[str, Any] = (await client.get("/openapi.json")).json()
    operation = document["paths"][f"{EMAILS}/{{email_id}}/labels"]["post"]
    schema = operation["requestBody"]["content"]["application/json"]["schema"]

    assert refusal(body, schema, document) is not None
    assert refusal({"label_name": "Clients", "applied": True}, schema, document) is None
    assert refusal({"label_id": CLIENTS, "applied": False}, schema, document) is None


async def test_an_email_id_that_is_not_one_is_not_labeled(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await label(client, "email.1", {"label_id": CLIENTS, "applied": True})

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


async def test_the_user_labels_several_emails_in_one_call(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    emails = ["email-1", "email-2", "email-3"]
    for email_id in emails:
        boundary.tmail.deliver(email_id, INBOX, keywords={"$seen": True})

    response = await label_several(
        client, {"email_ids": emails, "label_name": "clients", "applied": True}
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "label_id": CLIENTS,
        "label_name": "Clients",
        "applied": True,
        "counts": counted(updated=3),
        "emails": [outcome(email_id, "updated") for email_id in emails],
    }
    assert [keywords_of(boundary, email_id) for email_id in emails] == [
        {"$seen": True, CLIENTS_KEYWORD: True}
    ] * 3
    # One Email/set labels them all, by patches that leave their other keywords alone
    [write] = writes(boundary)
    assert write.arguments["update"] == {
        email_id: {f"keywords/{CLIENTS_KEYWORD}": True} for email_id in emails
    }


async def test_the_user_takes_a_label_off_several_emails_in_one_call(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)
    for email_id in ("email-1", "email-2"):
        boundary.tmail.emails[email_id]["keywords"] = {CLIENTS_KEYWORD: True}

    response = await label_several(
        client, {"email_ids": ["email-1", "email-2"], "label_id": CLIENTS, "applied": False}
    )

    assert response.status_code == 200, response.text
    assert response.json()["counts"] == counted(updated=2)
    assert [keywords_of(boundary, email_id) for email_id in ("email-1", "email-2")] == [{}, {}]


async def test_fifty_emails_are_labeled_in_one_request_each(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    emails = [f"email-{number}" for number in range(1, 51)]
    for email_id in emails:
        boundary.tmail.deliver(email_id, INBOX)

    response = await label_several(
        client, {"email_ids": emails, "label_id": CLIENTS, "applied": True}
    )

    assert response.status_code == 200, response.text
    assert response.json()["counts"] == counted(updated=50)
    assert [call.name for call in boundary.tmail.calls].count("Email/get") == 1
    assert len(writes(boundary)) == 1


async def test_each_email_of_a_batch_is_answered_with_what_became_of_it(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)
    boundary.tmail.deliver("email-boss", BOSS)
    boundary.tmail.deliver("email-refused", INBOX)
    boundary.tmail.refused_updates["email-refused"] = "forbidden"

    response = await label_several(
        client,
        {
            "email_ids": ["email-1", "email-gone", "email-boss", "email-refused", "email-2"],
            "label_id": CLIENTS,
            "applied": True,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["counts"] == counted(updated=2, not_found=2, refused=1)
    assert response.json()["emails"] == [
        outcome("email-1", "updated"),
        outcome("email-gone", "not_found"),
        outcome("email-boss", "not_found"),
        outcome(
            "email-refused", "refused", "mail_unavailable", "Mail answered forbidden to Email/set."
        ),
        outcome("email-2", "updated"),
    ]
    # Only the emails the user may change are written
    [write] = writes(boundary)
    assert sorted(write.arguments["update"]) == ["email-1", "email-2", "email-refused"]
    assert keywords_of(boundary, "email-boss") == {}


async def test_an_email_given_twice_is_labeled_once(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    response = await label_several(
        client, {"email_ids": ["email-1", "email-1"], "label_id": CLIENTS, "applied": True}
    )

    assert response.json()["counts"] == counted(updated=1)
    assert len(response.json()["emails"]) == 1


async def test_a_label_the_user_does_not_have_labels_no_email_of_a_batch(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)

    response = await label_several(
        client, {"email_ids": ["email-1", "email-2"], "label_name": "Nope", "applied": True}
    )

    assert response.status_code == 404
    assert response.json() == problem(
        "label_not_found", "Label not found", 404, "The user has no label named Nope."
    )
    assert writes(boundary) == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"label_id": CLIENTS, "applied": True}, id="no emails"),
        pytest.param({"email_ids": [], "label_id": CLIENTS, "applied": True}, id="an empty list"),
        pytest.param(
            {"email_ids": [f"email-{n}" for n in range(51)], "label_id": CLIENTS, "applied": True},
            id="51 emails",
        ),
        pytest.param({"email_ids": ["email.1"], "label_id": CLIENTS, "applied": True}, id="bad id"),
        pytest.param({"email_ids": ["email-1"], "applied": True}, id="no label"),
        pytest.param(
            {
                "email_ids": ["email-1"],
                "label_id": CLIENTS,
                "label_name": "Clients",
                "applied": True,
            },
            id="two labels",
        ),
        pytest.param({"email_ids": ["email-1"], "label_id": CLIENTS}, id="no applied"),
    ],
)
async def test_a_batch_that_is_not_whole_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, Any]
) -> None:
    response = await label_several(client, body)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


@pytest.mark.parametrize(
    ("applied", "language", "words"),
    [
        pytest.param(True, "fr", ["Clients", "Budget Q4", "Paul Martin"], id="apply"),
        pytest.param(False, "en", ["Clients", "Budget Q4", "Paul Martin"], id="remove, in English"),
    ],
)
async def test_a_preview_tells_the_owner_which_email_gets_which_label_and_writes_nothing(
    client: AsyncClient, boundary: FakeBoundary, applied: bool, language: str, words: list[str]
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    told, _ = preview_of(
        await ask(client, "email-1", {"label_name": "clients", "applied": applied}, language)
    )

    assert all(word in told for word in words), told
    assert writes(boundary) == []
    assert keywords_of(boundary, "email-1") == {}


async def test_a_preview_speaks_the_language_of_the_owner_and_tells_adding_from_removing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)
    body = {"label_id": CLIENTS, "applied": True}

    in_french, _ = preview_of(await ask(client, "email-1", body, "fr"))
    in_english, _ = preview_of(await ask(client, "email-1", body, "en"))
    removing, _ = preview_of(await ask(client, "email-1", body | {"applied": False}, "en"))

    assert in_french != in_english
    assert in_english != removing


async def test_a_preview_refuses_what_the_label_would_refuse(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    response = await ask(client, "email-1", {"label_name": "Nope", "applied": True})

    assert response.status_code == 404
    assert response.json()["code"] == "label_not_found"
    assert writes(boundary) == []


async def test_a_preview_of_several_emails_names_them_and_the_label_and_writes_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)

    told, _ = preview_of(
        await ask_several(
            client,
            {"email_ids": ["email-1", "email-2"], "label_id": CLIENTS, "applied": True},
            "en",
        )
    )

    assert "Clients" in told
    assert "Budget Q4" in told
    assert "Réunion lundi" in told
    assert ALICE["name"] in told
    assert writes(boundary) == []
    assert [keywords_of(boundary, email_id) for email_id in ("email-1", "email-2")] == [{}, {}]


async def test_the_owner_who_allowed_what_they_were_shown_labels_the_email(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)
    body = {"label_id": CLIENTS, "applied": True}
    _, digest = preview_of(await ask(client, "email-1", body))

    response = await label(client, "email-1", body, allowed_after(digest))

    assert response.status_code == 200, response.text
    assert keywords_of(boundary, "email-1") == {CLIENTS_KEYWORD: True}


async def test_the_owner_who_allowed_what_they_were_shown_labels_the_emails(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)
    body = {"email_ids": ["email-1", "email-2"], "label_id": CLIENTS, "applied": True}
    _, digest = preview_of(await ask_several(client, body))

    response = await label_several(client, body, allowed_after(digest))

    assert response.status_code == 200, response.text
    assert response.json()["counts"] == counted(updated=2)


async def test_a_label_renamed_since_the_preview_labels_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)
    body = {"label_id": CLIENTS, "applied": True}
    _, digest = preview_of(await ask(client, "email-1", body))
    # The user renames it themselves before they say yes: what they allowed was the label Clients
    boundary.tmail.labels[CLIENTS].jmap["displayName"] = "Suppliers"

    response = await label(client, "email-1", body, allowed_after(digest))

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert writes(boundary) == []


async def test_a_batch_whose_emails_moved_since_the_preview_labels_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    deliver_two(boundary)
    body = {"email_ids": ["email-1", "email-2"], "label_id": CLIENTS, "applied": True}
    _, digest = preview_of(await ask_several(client, body))
    # One of them is gone from the user's mailboxes before they say yes
    del boundary.tmail.emails["email-2"]

    response = await label_several(client, body, allowed_after(digest))

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert writes(boundary) == []
