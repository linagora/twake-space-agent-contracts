"""What the Mail contracts that change the keywords of emails share, labels and marks: one call
for one email or for up to 50, an answer that tells what became of each of several, and a preview
that names them."""

from collections import Counter
from collections.abc import Callable
from typing import Any, Literal

from fastapi.responses import JSONResponse
from pydantic import BaseModel

from twake_space_agent_contracts.caller import User
from twake_space_agent_contracts.mail import email_named
from twake_space_agent_contracts.mail.batch import SHOWN_EMAILS
from twake_space_agent_contracts.mail.tmail import Placement, Placements, TMail
from twake_space_agent_contracts.previews import BUDGET, Language, Preview, digest_of, shown_size

Patch = dict[str, bool | None]
"""What Email/set patches of an email's keywords: true to set one, null to take it away."""

Outcome = Literal["updated", "not_found", "refused"]


class KeywordOutcome(BaseModel):
    """What became of one of the emails."""

    email_id: str
    outcome: Outcome
    code: str | None = None
    """Why an email was refused, as the code of a problem; null for the others."""
    detail: str | None = None
    """What the agent does about an email refused; null for the others."""


class KeywordCounts(BaseModel):
    """How many of the emails had each outcome."""

    updated: int
    not_found: int
    refused: int


class KeywordChanges(BaseModel):
    """What became of each of several emails of the user."""

    counts: KeywordCounts
    emails: list[KeywordOutcome]
    """In the order the call gave them."""


OUTCOMES = (
    "emails tells what became of each email, in the order given: updated; not_found, when the "
    "user has no such email in their own mailboxes; or refused, with the code and the detail of "
    "why. counts sums them up: tell the user of each email not updated."
)
"""What a description tells the model of the answer of a call that changes several emails."""

_NONE: dict[Language, str] = {"fr": "Aucun mail n'est modifié", "en": "No email is changed"}
_MISSING: dict[Language, tuple[str, str]] = {
    "fr": ("1 mail n'est pas dans tes dossiers", "{count} mails ne sont pas dans tes dossiers"),
    "en": ("1 email is not in your folders", "{count} emails are not in your folders"),
}
_OTHERS: dict[Language, tuple[str, str]] = {
    "fr": ("- et 1 autre", "- et {count} autres"),
    "en": ("- and 1 other", "- and {count} others"),
}


def _counted(forms: tuple[str, str], count: int) -> str:
    one, several = forms
    return (one if count == 1 else several).format(count=count)


def _held(placement: Placement | None, watched: frozenset[str]) -> list[str] | None:
    """The keywords an email has among those a call watches, sorted; null when it is not found."""
    return None if placement is None else sorted(placement.keywords & watched)


async def change_one(
    tmail: TMail,
    user: User,
    placement: Placement,
    patch: Patch,
    watched: frozenset[str],
    change: Any,
    summary: Callable[[Language], str],
    preview: Preview,
) -> JSONResponse | None:
    """Patches the keywords of the email; or tells the owner what that would do, when the harness
    asks, and changes nothing. `watched` are the keywords the call acts on, which the owner's
    digest covers as the email has them, and `change` is what the call changes, in JSON."""
    digest = digest_of(placement.email_id, _held(placement, watched), change)
    if preview.asked:
        return preview.answer(summary(preview.language), digest)
    preview.check(digest)
    await tmail.change_keywords(user, placement.email_id, patch)
    return None


def _summary(
    head: Callable[[Language, int], str],
    changing: list[Placement],
    missing: int,
    language: Language,
) -> str:
    """What the call does, as the owner reads it: how many emails change, each named on a line of
    its own by its subject and its senders, ten at most and as many as fit in the summary, then
    how many others; and how many are not in their folders."""
    first = head(language, len(changing)) if changing else _NONE[language]
    tail = [_counted(_MISSING[language], missing)] if missing else []

    def others(shown: int) -> list[str]:
        unnamed = len(changing) - shown
        return [_counted(_OTHERS[language], unnamed)] if shown and unnamed else []

    named: list[str] = []
    for placement in changing[:SHOWN_EMAILS]:
        line = f"- {email_named(placement, language)}"
        if shown_size("\n".join([first, *named, line, *others(len(named) + 1), *tail])) > BUDGET:
            break
        named.append(line)
    return "\n".join([first, *named, *others(len(named)), *tail])


def _outcome(email_id: str, found: bool, refused: str | None) -> KeywordOutcome:
    if not found or refused == "notFound":
        return KeywordOutcome(email_id=email_id, outcome="not_found")
    if refused is None:
        return KeywordOutcome(email_id=email_id, outcome="updated")
    return KeywordOutcome(
        email_id=email_id,
        outcome="refused",
        code="mail_unavailable",
        detail=f"Mail answered {refused} to Email/set.",
    )


async def change_all(
    tmail: TMail,
    user: User,
    placements: Placements,
    email_ids: list[str],
    patch: Patch,
    watched: frozenset[str],
    change: Any,
    head: Callable[[Language, int], str],
    preview: Preview,
) -> KeywordChanges | JSONResponse:
    """Patches the keywords of the emails, all those that are the user's with one Email/set, and
    tells what became of each of them, none left out; or tells the owner what that would do, when
    the harness asks, and changes nothing. `head` words what is done to that many emails."""
    changing = [
        placements.found[email_id] for email_id in email_ids if email_id in placements.found
    ]
    digest = digest_of(
        [[email_id, _held(placements.found.get(email_id), watched)] for email_id in email_ids],
        change,
    )
    if preview.asked:
        summary = _summary(head, changing, len(email_ids) - len(changing), preview.language)
        return preview.answer(summary, digest)
    preview.check(digest)
    refusals = (
        await tmail.update_all(user, {placement.email_id: patch for placement in changing})
        if changing
        else {}
    )
    emails = [
        _outcome(email_id, email_id in placements.found, refusals.get(email_id))
        for email_id in email_ids
    ]
    counted = Counter(email.outcome for email in emails)
    return KeywordChanges(
        counts=KeywordCounts(
            updated=counted["updated"],
            not_found=counted["not_found"],
            refused=counted["refused"],
        ),
        emails=emails,
    )
