from typing import Any

import pytest
from httpx import AsyncClient, Response

from tests.conftest import AS_MMAUDET, allowed_after, asking_preview, preview_of
from tests.fakes import INBOX, FakeBoundary
from tests.test_mail_mailboxes import MAILBOXES
from tests.test_mail_move import ARCHIVE, BOSS, PROJECTS, own_mailbox, problem
from tests.test_mail_move import mailboxes as mailboxes
from tests.test_openapi import refusal


async def create(client: AsyncClient, body: Any, headers: dict[str, str] | None = None) -> Response:
    return await client.post(MAILBOXES, json=body, headers=AS_MMAUDET | (headers or {}))


def mailbox_sets(boundary: FakeBoundary) -> list[dict[str, Any]]:
    return [call.arguments for call in boundary.tmail.calls if call.name == "Mailbox/set"]


def created_in(boundary: FakeBoundary, before: set[str]) -> str:
    [mailbox_id] = set(boundary.tmail.mailboxes) - before
    return mailbox_id


async def test_the_user_creates_a_mailbox_at_the_top_of_their_folders(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    before = set(boundary.tmail.mailboxes)

    response = await create(client, {"name": "Clients"})

    assert response.status_code == 201, response.text
    mailbox_id = created_in(boundary, before)
    assert response.json() == {"id": mailbox_id, "name": "Clients", "parent_id": None}
    assert boundary.tmail.mailboxes[mailbox_id].jmap["name"] == "Clients"
    [sent] = mailbox_sets(boundary)
    assert set(sent) == {"accountId", "create"}
    [creation] = sent["create"].values()
    assert creation["name"] == "Clients"
    assert creation.get("parentId") is None


@pytest.mark.parametrize(
    "parent",
    [
        pytest.param({"parent_id": PROJECTS}, id="by its id"),
        pytest.param({"parent_name": "projects"}, id="by its name, whatever its case"),
    ],
)
async def test_the_user_creates_a_mailbox_in_one_of_their_own(
    client: AsyncClient, boundary: FakeBoundary, parent: dict[str, str]
) -> None:
    before = set(boundary.tmail.mailboxes)

    response = await create(client, {"name": "Clients"} | parent)

    assert response.status_code == 201, response.text
    mailbox_id = created_in(boundary, before)
    assert response.json() == {"id": mailbox_id, "name": "Clients", "parent_id": PROJECTS}
    assert boundary.tmail.mailboxes[mailbox_id].jmap["parentId"] == PROJECTS


async def test_the_new_mailbox_is_listed(client: AsyncClient, boundary: FakeBoundary) -> None:
    before = set(boundary.tmail.mailboxes)
    created = await create(client, {"name": "Clients", "parent_id": INBOX})

    assert created.status_code == 201, created.text
    listed = await client.get(MAILBOXES, headers=AS_MMAUDET)

    assert created_in(boundary, before) in [mailbox["id"] for mailbox in listed.json()["mailboxes"]]


@pytest.mark.parametrize(
    ("parent", "detail"),
    [
        pytest.param(
            {"parent_id": "mbx-unknown"},
            "The user has no mailbox mbx-unknown of their own.",
            id="unknown",
        ),
        pytest.param(
            {"parent_id": BOSS}, "The user has no mailbox mbx-boss of their own.", id="shared"
        ),
        pytest.param(
            {"parent_name": "Boss"},
            "The user has no mailbox of their own named Boss.",
            id="shared, by its name",
        ),
    ],
)
async def test_a_parent_that_is_not_the_users_own_is_not_found(
    client: AsyncClient, boundary: FakeBoundary, parent: dict[str, str], detail: str
) -> None:
    response = await create(client, {"name": "Clients"} | parent)

    assert response.status_code == 404
    assert response.json() == problem("mailbox_not_found", "Mailbox not found", 404, detail)
    assert mailbox_sets(boundary) == []


async def test_a_parent_name_several_mailboxes_have_is_refused_rather_than_guessed(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.mailboxes["mbx-old-projects"] = own_mailbox("Projects", parent_id=ARCHIVE)

    response = await create(client, {"name": "Clients", "parent_name": "Projects"})

    assert response.status_code == 409
    assert response.json()["code"] == "mailbox_ambiguous"
    assert mailbox_sets(boundary) == []


@pytest.mark.parametrize("name", ["Projects", "projects"])
async def test_a_name_the_parent_already_has_is_a_conflict_that_says_so(
    client: AsyncClient, boundary: FakeBoundary, name: str
) -> None:
    response = await create(client, {"name": name, "parent_id": INBOX})

    assert response.status_code == 409
    assert response.json()["code"] == "mailbox_exists"
    assert "Projects" in response.json()["detail"]
    assert mailbox_sets(boundary) == []


async def test_a_name_another_parent_has_is_taken(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    # Projects is in the inbox: another Projects, at the top, is another mailbox
    response = await create(client, {"name": "Projects"})

    assert response.status_code == 201, response.text
    assert response.json()["parent_id"] is None


BAD_MAILBOXES = [
    pytest.param({}, id="no name"),
    pytest.param({"name": ""}, id="an empty name"),
    pytest.param({"name": "n" * 201}, id="a name of 201 characters"),
    pytest.param(
        {"name": "Clients", "parent_id": PROJECTS, "parent_name": "Projects"}, id="two parents"
    ),
    pytest.param(
        {"name": "Clients", "parent_id": "mbx/projects"}, id="a parent id that is not one"
    ),
    pytest.param({"name": "Clients", "parent_name": ""}, id="an empty parent name"),
    pytest.param({"name": "Clients", "role": "archive"}, id="a field it does not take"),
]
"""Bodies of create_mailbox that are not a name and, perhaps, one parent."""


@pytest.mark.parametrize("body", BAD_MAILBOXES)
async def test_a_mailbox_that_is_not_whole_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, Any]
) -> None:
    response = await create(client, body)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


async def test_the_gateway_takes_a_name_and_refuses_what_is_not_one(client: AsyncClient) -> None:
    document: dict[str, Any] = (await client.get("/openapi.json")).json()
    schema = document["paths"][MAILBOXES]["post"]["requestBody"]["content"]["application/json"][
        "schema"
    ]

    assert refusal({"name": "Clients"}, schema, document) is None
    assert refusal({"name": "Clients", "parent_id": PROJECTS}, schema, document) is None
    assert refusal({"name": "Clients", "parent_name": "Projects"}, schema, document) is None
    assert refusal({}, schema, document) is not None
    assert refusal({"name": "n" * 201}, schema, document) is not None
    assert refusal({"name": "Clients", "role": "archive"}, schema, document) is not None


async def test_a_mailbox_tmail_refuses_is_a_bad_gateway(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.failing_method = "Mailbox/set"

    response = await create(client, {"name": "Clients"})

    assert response.status_code == 502
    assert response.json()["code"] == "mail_unavailable"
    assert response.json()["detail"] == "Mail answered serverFail to Mailbox/set."


async def test_a_preview_tells_the_owner_which_mailbox_is_created_where_and_creates_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    body = {"name": "Clients", "parent_name": "projects"}
    before = set(boundary.tmail.mailboxes)

    in_french, _ = preview_of(await create(client, body, asking_preview("fr")))
    in_english, _ = preview_of(await create(client, body, asking_preview("en")))

    for told in (in_french, in_english):
        assert "Clients" in told
        assert "Projects" in told
    assert in_french != in_english
    assert mailbox_sets(boundary) == []
    assert set(boundary.tmail.mailboxes) == before


async def test_a_preview_refuses_what_the_creation_would_refuse(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await create(client, {"name": "Projects", "parent_id": INBOX}, asking_preview("fr"))

    assert response.status_code == 409
    assert response.json()["code"] == "mailbox_exists"
    assert mailbox_sets(boundary) == []


async def test_the_owner_who_allowed_what_they_were_shown_creates_the_mailbox(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    body = {"name": "Clients", "parent_id": PROJECTS}
    _, digest = preview_of(await create(client, body, asking_preview("fr")))

    response = await create(client, body, allowed_after(digest))

    assert response.status_code == 201, response.text
    assert len(mailbox_sets(boundary)) == 1


async def test_a_parent_renamed_since_the_preview_gets_no_mailbox(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    body = {"name": "Clients", "parent_id": PROJECTS}
    _, digest = preview_of(await create(client, body, asking_preview("fr")))
    # The user renames it themselves before they say yes: what they allowed was a folder in Projects
    boundary.tmail.mailboxes[PROJECTS].jmap["name"] = "Taxes"

    response = await create(client, body, allowed_after(digest))

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert mailbox_sets(boundary) == []
