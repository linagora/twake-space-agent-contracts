from typing import Any

import pytest
from httpx import AsyncClient

from tests.conftest import asking_preview, preview_of
from tests.fakes import INBOX, FakeBoundary
from tests.test_mail_batch import deliver_two
from tests.test_mail_labels import CLIENTS, ask, ask_several
from tests.test_mail_labels import labels as labels
from tests.test_mail_mark import mark, mark_several
from tests.test_mail_move import mailboxes as mailboxes
from twake_space_agent_contracts.previews import BUDGET, shown_size

# What a preview of a label or a mark tells the owner, word for word, as move's tests pin theirs:
# the owner reads these sentences, so a change of one is a change the tests must show
PAUL = {
    "fr": "le mail « Budget Q4 » de « Paul Martin » <paul.martin@twake.test>",
    "en": "the email “Budget Q4” from “Paul Martin” <paul.martin@twake.test>",
}
ALICE = {
    "fr": "le mail « Réunion lundi » de « Alice Durand » <alice.durand@twake.test>",
    "en": "the email “Réunion lundi” from “Alice Durand” <alice.durand@twake.test>",
}
CLIENTS_QUOTED = {"fr": "« Clients »", "en": "“Clients”"}
NOT_IN_FOLDERS = {
    "fr": ("1 mail n'est pas dans tes dossiers", "2 mails ne sont pas dans tes dossiers"),
    "en": ("1 email is not in your folders", "2 emails are not in your folders"),
}
NONE = {"fr": "Aucun mail n'est modifié", "en": "No email is changed"}
OTHERS = {"fr": ("- et 1 autre", "- et 2 autres"), "en": ("- and 1 other", "- and 2 others")}
LANGUAGES = ["fr", "en"]


def labeling(language: str, applied: bool, count: int) -> str:
    """The first line of a label's preview for that many emails."""
    label = CLIENTS_QUOTED[language]
    several = count > 1
    match language, applied, several:
        case "fr", True, False:
            return f"Étiqueter 1 mail : il reçoit l'étiquette {label}"
        case "fr", True, True:
            return f"Étiqueter {count} mails : ils reçoivent l'étiquette {label}"
        case "fr", False, False:
            return f"Retirer l'étiquette {label} de 1 mail"
        case "fr", False, True:
            return f"Retirer l'étiquette {label} de {count} mails"
        case _, True, False:
            return f"Label 1 email: it gets the label {label}"
        case _, True, True:
            return f"Label {count} emails: they get the label {label}"
        case _, False, False:
            return f"Remove the label {label} from 1 email"
        case _:
            return f"Remove the label {label} from {count} emails"


def marking(language: str, state: str, count: int) -> str:
    if language == "fr":
        return f"Marquer {count} mails : {state}" if count > 1 else f"Marquer 1 mail : {state}"
    return f"Mark {count} emails: {state}" if count > 1 else f"Mark 1 email: {state}"


STATES = {
    "fr": {
        "read": "lu",
        "unread": "non lu",
        "starred": "avec une étoile",
        "not starred": "sans étoile",
    },
    "en": {
        "read": "read",
        "unread": "unread",
        "starred": "starred",
        "not starred": "not starred",
    },
}
MARKS = [
    pytest.param({"read": True}, ["read"], id="read"),
    pytest.param({"read": False}, ["unread"], id="unread"),
    pytest.param({"flagged": True}, ["starred"], id="starred"),
    pytest.param({"flagged": False}, ["not starred"], id="not starred"),
    pytest.param({"read": True, "flagged": False}, ["read", "not starred"], id="read, not starred"),
    pytest.param({"read": False, "flagged": True}, ["unread", "starred"], id="unread, starred"),
]


def state_of(language: str, words: list[str]) -> str:
    return ", ".join(STATES[language][word] for word in words)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("applied", [True, False], ids=["apply", "remove"])
async def test_the_preview_of_a_label_on_one_email_says_which_way_it_goes(
    client: AsyncClient, boundary: FakeBoundary, language: str, applied: bool
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    told, _ = preview_of(
        await ask(client, "email-1", {"label_id": CLIENTS, "applied": applied}, language)
    )

    label = CLIENTS_QUOTED[language]
    expected = {
        ("fr", True): f"Étiqueter {PAUL['fr']} : il reçoit l'étiquette {label}",
        ("fr", False): f"Retirer l'étiquette {label} du mail {PAUL['fr'].removeprefix('le mail ')}",
        ("en", True): f"Label {PAUL['en']}: it gets the label {label}",
        ("en", False): f"Remove the label {label} from {PAUL['en']}",
    }
    assert told == expected[language, applied]


@pytest.mark.parametrize("sender", [True, False], ids=["with a sender", "without"])
async def test_the_french_preview_of_a_label_taken_off_an_email_without_subject_says_du_mail(
    client: AsyncClient, boundary: FakeBoundary, sender: bool
) -> None:
    extra: dict[str, Any] = {} if sender else {"from": None}
    boundary.tmail.deliver("email-1", INBOX, subject="", **extra)

    told, _ = preview_of(
        await ask(client, "email-1", {"label_id": CLIENTS, "applied": False}, "fr")
    )

    after = " de « Paul Martin » <paul.martin@twake.test>" if sender else ""
    assert told == f"Retirer l'étiquette « Clients » du mail sans objet{after}"


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("applied", [True, False], ids=["apply", "remove"])
@pytest.mark.parametrize("count", [1, 2])
async def test_the_preview_of_a_label_on_several_emails_counts_and_names_them(
    client: AsyncClient, boundary: FakeBoundary, language: str, applied: bool, count: int
) -> None:
    deliver_two(boundary)
    ids = ["email-1", "email-2"][:count]

    told, _ = preview_of(
        await ask_several(
            client, {"email_ids": ids, "label_id": CLIENTS, "applied": applied}, language
        )
    )

    named = [f"- {PAUL[language]}", f"- {ALICE[language]}"][:count]
    assert told == "\n".join([labeling(language, applied, count), *named])


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(("body", "words"), MARKS)
async def test_the_preview_of_a_mark_on_one_email_says_what_it_becomes(
    client: AsyncClient,
    boundary: FakeBoundary,
    language: str,
    body: dict[str, Any],
    words: list[str],
) -> None:
    boundary.tmail.deliver("email-1", INBOX)

    told, _ = preview_of(await mark(client, "email-1", body, asking_preview(language)))

    state = state_of(language, words)
    if language == "fr":
        assert told == f"Marquer {PAUL['fr']} : {state}"
    else:
        assert told == f"Mark {PAUL['en']}: {state}"


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(("body", "words"), MARKS)
@pytest.mark.parametrize("count", [1, 2])
async def test_the_preview_of_a_mark_on_several_emails_counts_and_names_them(
    client: AsyncClient,
    boundary: FakeBoundary,
    language: str,
    body: dict[str, Any],
    words: list[str],
    count: int,
) -> None:
    deliver_two(boundary)
    ids = ["email-1", "email-2"][:count]

    told, _ = preview_of(
        await mark_several(client, {"email_ids": ids} | body, asking_preview(language))
    )

    named = [f"- {PAUL[language]}", f"- {ALICE[language]}"][:count]
    assert told == "\n".join([marking(language, state_of(language, words), count), *named])


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("missing", [1, 2])
async def test_a_preview_counts_the_emails_that_are_not_the_users(
    client: AsyncClient, boundary: FakeBoundary, language: str, missing: int
) -> None:
    boundary.tmail.deliver("email-1", INBOX)
    gone = [f"email-gone-{n}" for n in range(missing)]
    body = {"email_ids": ["email-1", *gone], "read": True}

    told, _ = preview_of(await mark_several(client, body, asking_preview(language)))

    assert told == "\n".join(
        [
            marking(language, STATES[language]["read"], 1),
            f"- {PAUL[language]}",
            NOT_IN_FOLDERS[language][missing - 1],
        ]
    )


@pytest.mark.parametrize("language", LANGUAGES)
async def test_a_preview_of_emails_that_are_all_not_the_users_changes_none(
    client: AsyncClient, language: str
) -> None:
    told, _ = preview_of(
        await ask_several(
            client,
            {"email_ids": ["email-gone"], "label_id": CLIENTS, "applied": True},
            language,
        )
    )

    assert told == "\n".join([NONE[language], NOT_IN_FOLDERS[language][0]])


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("unnamed", [1, 2])
async def test_a_preview_names_ten_emails_and_counts_the_others(
    client: AsyncClient, boundary: FakeBoundary, language: str, unnamed: int
) -> None:
    ids = [f"email-{n}" for n in range(10 + unnamed)]
    for email_id in ids:
        boundary.tmail.deliver(email_id, INBOX)

    told, _ = preview_of(
        await mark_several(client, {"email_ids": ids, "read": True}, asking_preview(language))
    )

    assert told == "\n".join(
        [
            marking(language, STATES[language]["read"], 10 + unnamed),
            *[f"- {PAUL[language]}"] * 10,
            OTHERS[language][unnamed - 1],
        ]
    )


async def test_a_preview_names_an_email_that_fills_what_a_summary_may_take_exactly(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    # Eight emails whose lines are long: the summary names seven, which take exactly its budget
    # with the line that counts the eighth, and no more
    senders = [{"name": c * 165, "email": f"{c}@x.test"} for c in "abcd"]
    ids = [f"email-{n}" for n in range(8)]

    async def summary_with_last_named_subject_of(length: int) -> str:
        for position, email_id in enumerate(ids):
            subject = "s" * (length if position == 6 else 100)
            boundary.tmail.deliver(email_id, INBOX, subject=subject, **{"from": senders})
        body = {"email_ids": ids, "read": True}
        return preview_of(await mark_several(client, body, asking_preview("en")))[0]

    first = await summary_with_last_named_subject_of(100)
    assert first.endswith("- and 1 other"), first
    # One more character in a subject takes two more of the budget: the seventh fills it
    length = 100 + (BUDGET - shown_size(first)) // 2
    told = await summary_with_last_named_subject_of(length)

    assert shown_size(told) == BUDGET
    assert told.count("\n- the email") == 7
    assert told.endswith("\n- and 1 other")


async def test_a_preview_leaves_out_the_email_that_would_go_over_what_a_summary_may_take(
    client: AsyncClient, boundary: FakeBoundary
) -> None:
    senders = [{"name": c * 165, "email": f"{c}@x.test"} for c in "abcd"]
    ids = [f"email-{n}" for n in range(12)]
    for email_id in ids:
        boundary.tmail.deliver(email_id, INBOX, subject="s" * 100, **{"from": senders})

    told, _ = preview_of(
        await mark_several(client, {"email_ids": ids, "read": True}, asking_preview("en"))
    )

    named = told.count("\n- the email")
    assert 1 < named < 10
    assert told.endswith(f"\n- and {12 - named} others")
    assert shown_size(told) <= BUDGET
