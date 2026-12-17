from typing import Any

import pytest
from httpx import AsyncClient, Response

from tests.conftest import AS_MMAUDET, allowed_after, asking_preview, preview_of
from tests.fakes import MMAUDET, FakeBoundary
from tests.test_mail_labels import CLIENTS, CLIENTS_KEYWORD, URGENT_KEYWORD
from tests.test_mail_labels import labels as labels
from tests.test_mail_move import BOSS, PROJECTS, problem
from tests.test_mail_move import mailboxes as mailboxes
from tests.test_openapi import refusal

FILTERS = "/contracts/v1/mail/filters"

INVOICES = {
    "name": "Invoices",
    "conditions": [{"field": "from", "comparator": "contains", "value": "billing@"}],
    "action": {"mailbox_name": "Projects"},
}
# What TMail stores of that rule: its own shape, not the contract's
INVOICES_IN_TMAIL = {
    "name": "Invoices",
    "conditionGroup": {
        "conditionCombiner": "AND",
        "conditions": [{"field": "from", "comparator": "contains", "value": "billing@"}],
    },
    "action": {
        "appendIn": {"mailboxIds": [PROJECTS]},
        "markAsSeen": False,
        "markAsImportant": False,
        "reject": False,
        "withKeywords": [],
    },
}
# A rule the user made in Twake Mail, with what the contract does not know of: it must come back
# to Filter/set as Filter/get gave it
EXISTING = {
    "id": "rule-1",
    "name": "Newsletters",
    "conditionGroup": {
        "conditionCombiner": "OR",
        "conditions": [
            {"field": "subject", "comparator": "contains", "value": "newsletter"},
            {"field": "to", "comparator": "not-exactly-equals", "value": "me@twake.test"},
        ],
    },
    "action": {
        "appendIn": {"mailboxIds": ["mbx-newsletters"]},
        "markAsSeen": True,
        "markAsImportant": False,
        "reject": False,
        "withKeywords": ["kw-news"],
        "forwardTo": {"addresses": ["archive@twake.test"], "keepACopy": True},
    },
}


def as_got(rule: dict[str, Any]) -> dict[str, Any]:
    """A rule as Filter/get gives it: with its first condition as condition too."""
    return rule | {"condition": rule["conditionGroup"]["conditions"][0]}


@pytest.fixture(autouse=True)
def existing_rule(boundary: FakeBoundary) -> None:
    """The user has a rule already, and their filter is in its seventh state."""
    boundary.tmail.filter_rules[MMAUDET] = [dict(EXISTING)]
    boundary.tmail.filter_states[MMAUDET] = 7


async def create(client: AsyncClient, body: Any, headers: dict[str, str] | None = None) -> Response:
    return await client.post(FILTERS, json=body, headers=AS_MMAUDET | (headers or {}))


def rules_of(boundary: FakeBoundary) -> list[dict[str, Any]]:
    return boundary.tmail.filter_rules[MMAUDET]


def calls(boundary: FakeBoundary, name: str) -> list[dict[str, Any]]:
    return [call.arguments for call in boundary.tmail.calls if call.name == name]


def with_action(**action: Any) -> dict[str, Any]:
    return INVOICES | {"action": action}


async def test_the_user_adds_a_rule_that_files_what_it_matches(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await create(client, INVOICES)

    assert response.status_code == 201, response.text
    rule_id = response.json()["id"]
    assert response.json() == {"id": rule_id, "name": "Invoices"}
    assert rule_id != EXISTING["id"]
    assert rules_of(boundary) == [EXISTING, {"id": rule_id} | INVOICES_IN_TMAIL]


async def test_the_rule_is_added_to_the_filter_after_reading_it_in_the_state_it_was_read(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await create(client, INVOICES)

    assert response.status_code == 201, response.text
    [read] = calls(boundary, "Filter/get")
    assert read["ids"] == ["singleton"]
    [written] = calls(boundary, "Filter/set")
    assert set(written) == {"accountId", "ifInState", "update"}
    assert written["ifInState"] == "7"
    assert list(written["update"]) == ["singleton"]
    # The rules there were come back as Filter/get gave them, then the new one; none is destroyed
    # or reordered
    assert written["update"]["singleton"] == [
        as_got(EXISTING),
        {"id": response.json()["id"]} | INVOICES_IN_TMAIL,
    ]
    names = [call.name for call in boundary.tmail.calls]
    assert names.index("Filter/get") < names.index("Filter/set")


async def test_the_first_rule_of_a_user_without_any_is_added_alone(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    boundary.tmail.filter_rules.clear()
    boundary.tmail.filter_states.clear()

    response = await create(client, INVOICES)

    assert response.status_code == 201, response.text
    assert rules_of(boundary) == [{"id": response.json()["id"]} | INVOICES_IN_TMAIL]
    assert calls(boundary, "Filter/set")[0]["ifInState"] == "0"


async def test_two_rules_get_two_ids(client: AsyncClient, boundary: FakeBoundary) -> None:
    first = await create(client, INVOICES)
    second = await create(client, INVOICES | {"name": "Invoices, again"})

    ids = [rule["id"] for rule in rules_of(boundary)]
    assert first.status_code == second.status_code == 201
    assert len(ids) == len(set(ids)) == 3


@pytest.mark.parametrize("combiner", ["AND", "OR"])
async def test_the_conditions_are_combined_as_asked(
    client: AsyncClient, boundary: FakeBoundary, combiner: str
) -> None:
    conditions = [
        {"field": "subject", "comparator": "contains", "value": "invoice"},
        {"field": "from", "comparator": "exactly-equals", "value": "billing@corp.test"},
    ]

    response = await create(client, INVOICES | {"conditions": conditions, "combiner": combiner})

    assert response.status_code == 201, response.text
    assert rules_of(boundary)[-1]["conditionGroup"] == {
        "conditionCombiner": combiner,
        "conditions": conditions,
    }


async def test_the_conditions_are_all_to_be_met_unless_said_otherwise(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    conditions = [
        {"field": "subject", "comparator": "contains", "value": "invoice"},
        {"field": "cc", "comparator": "not-contains", "value": "boss@"},
    ]

    response = await create(client, INVOICES | {"conditions": conditions})

    assert response.status_code == 201, response.text
    assert rules_of(boundary)[-1]["conditionGroup"]["conditionCombiner"] == "AND"


@pytest.mark.parametrize("field", ["from", "to", "cc", "recipient", "subject"])
@pytest.mark.parametrize(
    "comparator", ["contains", "not-contains", "exactly-equals", "not-exactly-equals"]
)
async def test_each_field_and_comparator_tmail_filters_on_is_taken(
    client: AsyncClient, boundary: FakeBoundary, field: str, comparator: str
) -> None:
    condition = {"field": field, "comparator": comparator, "value": "x"}

    response = await create(client, INVOICES | {"conditions": [condition]})

    assert response.status_code == 201, response.text
    assert rules_of(boundary)[-1]["conditionGroup"]["conditions"] == [condition]


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param(
            {"field": "sentDate", "comparator": "isNewerThan", "value": "2d"}, id="a date"
        ),
        pytest.param(
            {"field": "header:X-Spam", "comparator": "contains", "value": "yes"}, id="a header"
        ),
        pytest.param({"field": "body", "comparator": "contains", "value": "x"}, id="the body"),
        pytest.param({"field": "from", "comparator": "start-with", "value": "x"}, id="start-with"),
        pytest.param({"field": "from", "comparator": "Contains", "value": "x"}, id="a case"),
        pytest.param({"field": "from", "comparator": "contains", "value": ""}, id="no value"),
        pytest.param({"field": "from", "comparator": "contains", "value": "v" * 1001}, id="long"),
        pytest.param({"field": "from", "comparator": "contains"}, id="no value at all"),
        pytest.param({"comparator": "contains", "value": "x"}, id="no field"),
        pytest.param({"field": "from", "value": "x"}, id="no comparator"),
        pytest.param(
            {"field": "from", "comparator": "contains", "value": "x", "case": "no"}, id="an extra"
        ),
    ],
)
async def test_a_condition_tmail_does_not_filter_on_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, condition: dict[str, Any]
) -> None:
    response = await create(client, INVOICES | {"conditions": [condition]})

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


@pytest.mark.parametrize(
    ("action", "stored"),
    [
        pytest.param(
            {"mailbox_id": PROJECTS},
            {"appendIn": {"mailboxIds": [PROJECTS]}},
            id="a mailbox by its id",
        ),
        pytest.param(
            {"mailbox_name": "projects"},
            {"appendIn": {"mailboxIds": [PROJECTS]}},
            id="a mailbox by its name, whatever its case",
        ),
        pytest.param({"mark_as_seen": True}, {"markAsSeen": True}, id="read"),
        pytest.param({"star": True}, {"markAsImportant": True}, id="starred"),
        pytest.param(
            {"label_id": CLIENTS},
            {"withKeywords": [CLIENTS_KEYWORD]},
            id="a label by its id, which TMail knows by its keyword",
        ),
        pytest.param(
            {"label_name": "urgent"},
            {"withKeywords": [URGENT_KEYWORD]},
            id="a label by its name, whatever its case",
        ),
        pytest.param(
            {"mailbox_id": PROJECTS, "mark_as_seen": True, "star": True, "label_id": CLIENTS},
            {
                "appendIn": {"mailboxIds": [PROJECTS]},
                "markAsSeen": True,
                "markAsImportant": True,
                "withKeywords": [CLIENTS_KEYWORD],
            },
            id="all at once",
        ),
    ],
)
async def test_the_action_of_the_rule_is_written_as_tmail_writes_it(
    client: AsyncClient, boundary: FakeBoundary, action: dict[str, Any], stored: dict[str, Any]
) -> None:
    response = await create(client, with_action(**action))

    assert response.status_code == 201, response.text
    nothing = {
        "appendIn": {"mailboxIds": []},
        "markAsSeen": False,
        "markAsImportant": False,
        "reject": False,
        "withKeywords": [],
    }
    assert rules_of(boundary)[-1]["action"] == nothing | stored
    # TMail's rejection of mail is never asked for, nor is any other action it has
    assert rules_of(boundary)[-1]["action"]["reject"] is False
    assert CLIENTS_KEYWORD not in response.text
    assert URGENT_KEYWORD not in response.text


@pytest.mark.parametrize(
    "action",
    [
        pytest.param({}, id="no action"),
        pytest.param({"mark_as_seen": False}, id="an action turned off"),
        pytest.param({"star": None}, id="a null"),
        pytest.param({"mailbox_id": PROJECTS, "mailbox_name": "Projects"}, id="two mailboxes"),
        pytest.param({"label_id": CLIENTS, "label_name": "Clients"}, id="two labels"),
        pytest.param({"reject": True}, id="rejecting"),
        pytest.param({"forward_to": "x@twake.test"}, id="forwarding"),
        pytest.param({"mailbox_id": "mbx/projects"}, id="a mailbox id that is not one"),
    ],
)
async def test_an_action_that_is_not_whole_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, action: dict[str, Any]
) -> None:
    response = await create(client, INVOICES | {"action": action})

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({k: v for k, v in INVOICES.items() if k != "name"}, id="no name"),
        pytest.param(INVOICES | {"name": ""}, id="an empty name"),
        pytest.param(INVOICES | {"name": "n" * 201}, id="a name of 201 characters"),
        pytest.param({k: v for k, v in INVOICES.items() if k != "conditions"}, id="no conditions"),
        pytest.param(INVOICES | {"conditions": []}, id="an empty list of conditions"),
        pytest.param({k: v for k, v in INVOICES.items() if k != "action"}, id="no action"),
        pytest.param(INVOICES | {"combiner": "XOR"}, id="a combiner it does not have"),
        pytest.param(INVOICES | {"combiner": "and"}, id="a combiner in lower case"),
        pytest.param(INVOICES | {"id": "mine"}, id="an id of its own"),
        pytest.param(INVOICES | {"enabled": False}, id="a field it does not take"),
    ],
)
async def test_a_rule_that_is_not_whole_is_an_invalid_request(
    client: AsyncClient, boundary: FakeBoundary, body: dict[str, Any]
) -> None:
    response = await create(client, body)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert boundary.tmail.calls == []


async def test_the_gateway_takes_a_whole_rule_and_refuses_one_that_is_not(
    client: AsyncClient,
) -> None:
    document: dict[str, Any] = (await client.get("/openapi.json")).json()
    schema = document["paths"][FILTERS]["post"]["requestBody"]["content"]["application/json"][
        "schema"
    ]

    assert refusal(INVOICES, schema, document) is None
    assert refusal(INVOICES | {"combiner": "OR"}, schema, document) is None
    assert refusal(INVOICES | {"combiner": "XOR"}, schema, document) is not None
    assert refusal(INVOICES | {"conditions": []}, schema, document) is not None
    assert refusal(INVOICES | {"name": ""}, schema, document) is not None
    assert refusal(INVOICES | {"id": "mine"}, schema, document) is not None
    condition = {"field": "sentDate", "comparator": "contains", "value": "x"}
    assert refusal(INVOICES | {"conditions": [condition]}, schema, document) is not None


@pytest.mark.parametrize(
    ("action", "problem_found"),
    [
        pytest.param(
            {"mailbox_id": "mbx-unknown"},
            problem(
                "mailbox_not_found",
                "Mailbox not found",
                404,
                "The user has no mailbox mbx-unknown of their own.",
            ),
            id="an unknown mailbox",
        ),
        pytest.param(
            {"mailbox_id": BOSS},
            problem(
                "mailbox_not_found",
                "Mailbox not found",
                404,
                "The user has no mailbox mbx-boss of their own.",
            ),
            id="a mailbox shared with the user",
        ),
        pytest.param(
            {"mailbox_name": "Nope"},
            problem(
                "mailbox_not_found",
                "Mailbox not found",
                404,
                "The user has no mailbox of their own named Nope.",
            ),
            id="an unknown mailbox name",
        ),
        pytest.param(
            {"label_name": "Nope"},
            problem(
                "label_not_found",
                "Label not found",
                404,
                "The user has no label named Nope.",
            ),
            id="an unknown label",
        ),
        pytest.param(
            {"label_id": "lbl-boss"},
            problem(
                "label_not_found",
                "Label not found",
                404,
                "The user has no label lbl-boss.",
            ),
            id="another user's label",
        ),
    ],
)
async def test_a_mailbox_or_label_the_user_does_not_have_gets_no_rule(
    client: AsyncClient,
    boundary: FakeBoundary,
    action: dict[str, Any],
    problem_found: dict[str, Any],
) -> None:
    response = await create(client, with_action(**action))

    assert response.status_code == 404
    assert response.json() == problem_found
    assert calls(boundary, "Filter/set") == []
    assert rules_of(boundary) == [EXISTING]


async def test_a_filter_changed_meanwhile_is_read_again_and_kept(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    # Another client of the user adds a rule between the reading and the writing
    other = {"id": "rule-2"} | INVOICES_IN_TMAIL | {"name": "Added elsewhere"}
    boundary.tmail.filter_races = [[other]]

    response = await create(client, INVOICES)

    assert response.status_code == 201, response.text
    assert [call.name for call in boundary.tmail.calls].count("Filter/get") == 2
    assert [call.name for call in boundary.tmail.calls].count("Filter/set") == 2
    # Neither the rule of the other client nor the first ones are lost
    assert rules_of(boundary) == [
        EXISTING,
        other,
        {"id": response.json()["id"]} | INVOICES_IN_TMAIL,
    ]
    assert calls(boundary, "Filter/set")[-1]["ifInState"] == "8"


async def test_a_filter_that_changes_again_is_a_bad_gateway_and_gets_no_rule(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    # It tries once more, not forever
    other = {"id": "rule-2"} | INVOICES_IN_TMAIL | {"name": "Added elsewhere"}
    boundary.tmail.filter_races = [[other], [other | {"id": "rule-3"}]]

    response = await create(client, INVOICES)

    assert response.status_code == 502
    assert response.json()["code"] == "mail_unavailable"
    assert response.json()["detail"] == "Mail answered stateMismatch to Filter/set."
    assert len(calls(boundary, "Filter/set")) == 2
    assert "Invoices" not in [rule["name"] for rule in rules_of(boundary)]


@pytest.mark.parametrize("method", ["Filter/get", "Filter/set"])
async def test_a_filter_tmail_cannot_read_or_write_is_a_bad_gateway(
    client: AsyncClient, boundary: FakeBoundary, method: str
) -> None:
    boundary.tmail.failing_method = method

    response = await create(client, INVOICES)

    assert response.status_code == 502
    assert response.json()["code"] == "mail_unavailable"
    assert response.json()["detail"] == f"Mail answered serverFail to {method}."
    assert rules_of(boundary) == [EXISTING]


async def test_a_preview_tells_the_owner_what_the_rule_does_and_adds_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    body = INVOICES | {"action": {"mailbox_name": "Projects", "mark_as_seen": True}}

    in_french, _ = preview_of(await create(client, body, asking_preview("fr")))
    in_english, _ = preview_of(await create(client, body, asking_preview("en")))

    for told in (in_french, in_english):
        assert "Invoices" in told
        assert "billing@" in told
        assert "Projects" in told
    assert in_french != in_english
    assert calls(boundary, "Filter/set") == []
    assert rules_of(boundary) == [EXISTING]


async def test_a_preview_of_a_rule_with_several_conditions_tells_how_they_combine(
    client: AsyncClient,
) -> None:
    conditions = [
        {"field": "subject", "comparator": "contains", "value": "invoice"},
        {"field": "from", "comparator": "not-contains", "value": "spam.test"},
    ]

    both, _ = preview_of(
        await create(client, INVOICES | {"conditions": conditions}, asking_preview("en"))
    )
    either, _ = preview_of(
        await create(
            client, INVOICES | {"conditions": conditions, "combiner": "OR"}, asking_preview("en")
        )
    )

    assert "invoice" in both
    assert "spam.test" in both
    assert both != either


async def test_a_preview_names_the_label_the_rule_puts_on_mail(client: AsyncClient) -> None:
    told, _ = preview_of(await create(client, with_action(label_id=CLIENTS), asking_preview("en")))

    assert "Clients" in told
    assert CLIENTS_KEYWORD not in told


async def test_a_preview_refuses_what_the_rule_would_refuse(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    response = await create(client, with_action(mailbox_name="Nope"), asking_preview("fr"))

    assert response.status_code == 404
    assert response.json()["code"] == "mailbox_not_found"
    assert calls(boundary, "Filter/set") == []


async def test_the_owner_who_allowed_what_they_were_shown_gets_the_rule(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    _, digest = preview_of(await create(client, INVOICES, asking_preview("fr")))

    response = await create(client, INVOICES, allowed_after(digest))

    assert response.status_code == 201, response.text
    assert [rule["name"] for rule in rules_of(boundary)] == ["Newsletters", "Invoices"]


async def test_a_mailbox_renamed_since_the_preview_gets_no_rule(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    _, digest = preview_of(await create(client, INVOICES, asking_preview("fr")))
    # The user renames it themselves before they say yes: what they allowed filed mail in Projects
    boundary.tmail.mailboxes[PROJECTS].jmap["name"] = "Taxes"

    response = await create(
        client, INVOICES | {"action": {"mailbox_id": PROJECTS}}, allowed_after(digest)
    )

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert calls(boundary, "Filter/set") == []


async def test_a_digest_of_another_rule_adds_nothing(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    _, digest = preview_of(await create(client, INVOICES, asking_preview("fr")))

    response = await create(client, INVOICES | {"name": "Something else"}, allowed_after(digest))

    assert response.status_code == 409
    assert response.json()["code"] == "changed_since_preview"
    assert calls(boundary, "Filter/set") == []
