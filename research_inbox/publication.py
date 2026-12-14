"""Prepare one reviewable Markdown edition from explicitly selected shared revisions."""

import hashlib
import re
from html import escape

from .flowsint import normalize_public_http_url
from .journal import citations
from .store import InboxError

LABELS = {
    "propose": "Open question",
    "revise": "Revised question",
    "lead": "Unverified lead",
    "evidence": "Evidence",
    "challenge": "Challenge",
    "negative_result": "Negative result",
    "move": "Branch move",
    "track": "Tracking",
    "park": "Parked",
    "decline": "Declined",
    "reopen": "Reopened",
}


def _text(value):
    # Keep contributor text out of Markdown syntax, including on subsequent lines.
    text = re.sub(r"([\\`*_\[\]~|$])", r"\\\1", escape(value, quote=False))
    return "<br>".join(text.replace("@", "&#64;").splitlines())


def _public_url(value):
    try:
        url = normalize_public_http_url(value)
    except ValueError:
        raise InboxError("Use a public HTTP(S) citation for review drafts") from None
    if "?" in url and not re.fullmatch(
        r"https://leginfo\.legislature\.ca\.gov/faces/billNavClient\.xhtml"
        r"\?bill_id=[0-9]{8}0(?:AB|SB)[1-9][0-9]{0,3}",
        url,
    ):
        raise InboxError("Query string not approved for review drafts")
    return url


def warnings(sources):
    issues = []
    for number, source in enumerate(sources, 1):
        for field in ("url", "resolved_url"):
            if field in source:
                try:
                    _public_url(source[field])
                except InboxError as exc:
                    issues.append(f"Citation {number}, {field}: {exc}")
    return issues


def draft(events):
    selected = {(e["hunch_id"], e["revision"]): e for e in events}
    wording = {
        (e["hunch_id"], e["statement"]) for e in selected.values() if "reply_statement" not in e
    }
    headings = {}
    for (item, revision), event in selected.items():
        label = LABELS.get(event["kind"])
        if not label:
            raise InboxError("Select research revisions, not work signals or handoffs")
        # Keep links stable across editions without printing internal IDs or case-wide counts.
        code = hashlib.sha256(item.encode()).hexdigest()[:12]
        headings[item, revision] = f"{label} {code} r{revision}"

    def link(item, revision):
        heading = headings.get((item, revision))
        if not heading:
            return "an entry outside this selection"
        return f"[{heading}](#{heading.lower().replace(' ', '-')})"

    blocks = [
        "# Research notes for review",
        (
            "These are selected entries from an ongoing investigation. Branches show how the "
            "questions developed. To challenge a note or suggest a follow-up, cite its code "
            "and revision and include the source or search you checked."
        ),
    ]
    for event in sorted(selected.values(), key=lambda e: e["position"]):
        item, revision = event["hunch_id"], event["revision"]
        blocks.append(f"## {headings[item, revision]}")
        if earlier := event.get("reply_statement"):
            question = "**Reply to earlier wording**"
            if (item, earlier) in wording:
                question += f": {_text(earlier)}"
            else:
                question += " (question outside this selection)"
        else:
            question = f"**Question:** {_text(event['statement'])}"
        blocks.append(f"{event['at'][:10]} · {question}")
        for source in citations(event):
            url = _public_url(source["url"])
            blocks.append(f"> “{_text(source['quote'])}”")
            details = [
                f"Source: <{url}>",
                _text(source["locator"]),
                f"Accessed {source['accessed']}",
            ]
            if resolved := source.get("resolved_url"):
                details.append(f"Resolved to <{_public_url(resolved)}>")
            if captured := source.get("captured"):
                details.append(f"Captured {captured}")
            if printed := source.get("printed"):
                details.append(f"Printed {printed}")
            if digest := source.get("sha256"):
                details.append(f"SHA-256 `{digest}`")
            blocks.append(" · ".join(details))
        blocks.append(f"**Research note:** {_text(event['body'])}")
        if target := event["responds_to"]:
            blocks.append(f"In reply to {link(item, target)}.")
        if event["parents"]:
            parents = [link(p["id"], p["revision"]) for p in event["parents"]]
            blocks.append("Branch at this revision: " + ", ".join(parents) + ".")
    return "\n\n".join(blocks)
