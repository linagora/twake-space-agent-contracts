from typing import Any

import pytest
from httpx import AsyncClient, Response

from tests.conftest import AS_MMAUDET, allowed_after, asking_preview, preview_of
from tests.fakes import INBOX, FakeBoundary

# The user's labels, which the new ones are made beside
from tests.test_mail_labels import LABELS, label
from tests.test_mail_labels import labels as labels
from tests.test_mail_move import mailboxes as mailboxes
from tests.test_mail_move import problem
from tests.test_openapi import refusal


async def create(client: AsyncClient, body: Any, headers: dict[str, str] | None = None) -> Response:
    return await client.post(LABELS, json=body, headers=AS_MMAUDET | (headers or {}))


def label_sets(boundary: FakeBoundary) -> list[dict[str, Any]]:
    return [call.arguments for call in boundary.tmail.calls if call.name == "Label/set"]


async def test_the_user_creates_a_label_with_a_color(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await create(client, {"name": "Suppliers", "color": "#ff8800"})

    assert response.status_code == 201, response.text
    created = response.json()
    assert created == {"id": "lbl-created-4", "name": "Suppliers", "color": "#ff8800"}
    [sent] = label_sets(boundary)
    assert set(sent) == {"accountId", "create"}
    [creation] = sent["create"].values()
    assert creation == {"displayName": "Suppliers", "color": "#ff8800"}
    # The keyword TMail made for it stays inside the contract
    assert boundary.tmail.labels[created["id"]].jmap["keyword"] not in response.text
    assert "keyword" not in response.text


async def test_a_label_without_a_color_has_none(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await create(client, {"name": "Suppliers"})

    assert response.status_code == 201, response.text
    assert response.json() == {"id": "lbl-created-4", "name": "Suppliers", "color": None}
    [creation] = label_sets(boundary)[0]["create"].values()
    assert creation.get("color") is None


async def test_a_color_in_capitals_is_taken(client: AsyncClient) -> None:
    response = await create(client, {"name": "Suppliers", "color": "#FF8800"})

    assert response.status_code == 201, response.text
    assert response.json()["color"] == "#FF8800"


async def test_the_new_label_is_listed_and_goes_on_emails_by_its_name(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.deliver("email-1", INBOX)
    await create(client, {"name": "Suppliers", "color": "#ff8800"})

    listed = await client.get(LABELS, headers=AS_MMAUDET)
    labeled = await label(client, "email-1", {"label_name": "suppliers", "applied": True})

    assert {"id": "lbl-created-4", "name": "Suppliers", "color": "#ff8800"} in listed.json()[
        "labels"
    ]
    assert labeled.status_code == 200, labeled.text
    assert boundary.tmail.emails["email-1"]["keywords"] == {"kw-created-4": True}


@pytest.mark.parametrize("name", ["Clients", "clients", "CLIENTS"])
async def test_a_label_the_user_already_has_is_not_created_again(
    client: AsyncClient, boundary: FakeBoundary, name: str
) -> None:
    response = await create(client, {"name": name})

    assert response.status_code == 409
    assert response.json()["code"] == "label_exists"
    assert "Clients" in response.json()["detail"]
    assert label_sets(boundary) == []


BAD_LABELS = [
    pytest.param({}, id="no name"),
    pytest.param({"name": ""}, id="an empty name"),
    pytest.param({"name": "   "}, id="a blank name"),
    pytest.param({"name": "n" * 256}, id="a name of 256 characters"),
    pytest.param({"name": "Suppliers", "color": "orange"}, id="a color by its name"),
    pytest.param({"name": "Suppliers", "color": "#f80"}, id="a short color"),
    pytest.param({"name": "Suppliers", "color": "ff8800"}, id="a color without its hash"),
    pytest.param({"name": "Suppliers", "color": "#ff8800aa"}, id="a color with alpha"),
    pytest.param({"name": "Suppliers", "color": "#gg8800"}, id="a color that is not hex"),
    pytest.param({"name": "Suppliers", "keyword": "x"}, id="a field it does not take"),
]
"""Bodies of create_label that are not a name and, perhaps, a #rrggbb color."""


@pytest.mark.parametrize("body", BAD_LABELS)
async def test_a_label_that_is_not_whole_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, Any]
) -> None:
    response = await create(client, body)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


@pytest.mark.parametrize("body", [b for b in BAD_LABELS if b.id != "a blank name"])
async def test_the_gateway_refuses_a_label_that_is_not_whole(
    client: AsyncClient, body: Any
) -> None:
    document: dict[str, Any] = (await client.get("/openapi.json")).json()
    schema = document["paths"][LABELS]["post"]["requestBody"]["content"]["application/json"][
        "schema"
    ]

    assert refusal(body, schema, document) is not None
    assert refusal({"name": "Suppliers", "color": "#ff8800"}, schema, document) is None
    assert refusal({"name": "Suppliers"}, schema, document) is None


async def test_a_label_tmail_refuses_is_a_bad_gateway(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.failing_method = "Label/set"

    response = await create(client, {"name": "Suppliers"})

    assert response.status_code == 502
    assert response.json() == problem(
        "mail_unavailable", "Mail unavailable", 502, "Mail answered serverFail to Label/set."
    )


async def test_a_preview_tells_the_owner_which_label_is_created_and_creates_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    body = {"name": "Suppliers", "color": "#ff8800"}

    in_french, _ = preview_of(await create(client, body, asking_preview("fr")))
    in_english, _ = preview_of(await create(client, body, asking_preview("en")))

    assert "Suppliers" in in_french
    assert "Suppliers" in in_english
    assert "#ff8800" in in_english
    assert in_french != in_english
    assert label_sets(boundary) == []
    assert "lbl-created-4" not in boundary.tmail.labels


async def test_a_preview_refuses_what_the_creation_would_refuse(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await create(client, {"name": "Clients"}, asking_preview("fr"))

    assert response.status_code == 409
    assert response.json()["code"] == "label_exists"


async def test_the_owner_who_allowed_what_they_were_shown_creates_the_label(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    body = {"name": "Suppliers"}
    _, digest = preview_of(await create(client, body, asking_preview("fr")))

    response = await create(client, body, allowed_after(digest))

    assert response.status_code == 201, response.text
    assert len(label_sets(boundary)) == 1


async def test_a_digest_of_another_label_creates_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    _, digest = preview_of(await create(client, {"name": "Suppliers"}, asking_preview("fr")))

    response = await create(client, {"name": "Taxes"}, allowed_after(digest))

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert label_sets(boundary) == []
