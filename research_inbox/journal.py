"""Case-scoped reads and append-only hunch operations. One transaction per call."""

import json
from collections import defaultdict, deque
from uuid import uuid4

from .store import InboxError, now


def _thread_statement(db, item, revision):
    # A challenge to a late reply follows the same question, even across multiple edits.
    return db.execute(
        """WITH RECURSIVE thread(revision) AS (
               SELECT ? UNION ALL
               SELECT e.responds_to FROM thread t JOIN events e ON e.revision=t.revision
               WHERE e.hunch_id=? AND e.responds_to IS NOT NULL
           ) SELECT e.statement FROM thread t JOIN events e ON e.revision=t.revision
             WHERE e.hunch_id=? AND e.responds_to IS NULL""",
        (revision, item, item),
    ).fetchone()[0]


def _wording_change(db, item, original, current):
    edit = db.execute(
        """SELECT revision, body FROM events WHERE hunch_id=? AND kind='revise'
           ORDER BY revision DESC LIMIT 1""",
        (item,),
    ).fetchone()
    return {
        "original_statement": original,
        "current_statement": current,
        "revision": edit["revision"],
        "reason": edit["body"],
    }


def _decode(db, row):
    item = dict(row)
    item.pop("reader", None)
    item.pop("role", None)
    item["parents"] = json.loads(item["parents"])
    if "working" in item:
        item["working"] = json.loads(item["working"])
        for signal in item["working"]:
            # The installed active_work view keeps only a 160-character preview.
            if len(signal["angle"]) == 160:
                signal["angle"] = db.execute(
                    "SELECT body FROM events WHERE hunch_id=? AND revision=?",
                    (item["id"], signal["revision"]),
                ).fetchone()[0]
            original = _thread_statement(db, item["id"], signal["revision"])
            if original != item["statement"]:
                signal["reply_statement"] = original
    current = item.pop("current_statement", None)
    if target := item.get("responds_to"):
        original = _thread_statement(db, item["hunch_id"], target)
        if original != item["statement"]:
            item["reply_statement"] = original
        if item["kind"] == "handoff" and current and original != current:
            item["wording_change"] = _wording_change(db, item["hunch_id"], original, current)
    if matches := item.pop("matching_revisions", None):
        item["matching_revisions"] = json.loads(matches)
    if item.get("source"):
        primary = json.loads(item["source"])
        if additional := primary.pop("additional_sources", None):
            item["sources"] = [primary, *additional]
        item["source"] = primary
    return item


def citations(event):
    return event.get("sources") or ([event["source"]] if event["source"] else [])


def cases(db, actor):
    rows = db.execute("SELECT investigation, role FROM grants WHERE agent=? ORDER BY 1", (actor,))
    return {"agent": actor, "cases": [dict(r) for r in rows]}


def _role(db, actor, case):
    row = db.execute(
        "SELECT role FROM grants WHERE agent=? AND investigation=?", (actor, case)
    ).fetchone()
    if not row:
        raise InboxError("Investigation not found")
    return row[0]


def _get(db, actor, item):
    row = db.execute("SELECT * FROM work_board WHERE reader=? AND id=?", (actor, item)).fetchone()
    if not row:
        raise InboxError("Hunch not found")
    return _decode(db, row)


def search(db, actor, case, query, state, parent, roots_only, participation, offset, limit):
    _role(db, actor, case)
    if roots_only and parent:
        raise InboxError("Use roots_only for top-level questions or parent for direct follow-ups")
    # SQLite's lower() handles ASCII only. Search decoded values, not JSON keys or escapes.
    term = query.strip().lower()
    db.create_function("matches", 1, lambda text: term in text.lower(), deterministic=True)
    rows = db.execute(
        """SELECT h.*, q.revision AS question_revision, q.body AS reason, CASE WHEN ? THEN (
               SELECT json_group_array(revision) FROM (
                   SELECT revision FROM events e WHERE e.hunch_id=h.id AND (
                       (e.kind IN ('propose','revise') AND matches(e.statement))
                       OR matches(e.body)
                       OR EXISTS (SELECT 1 FROM json_tree(e.source)
                                  WHERE type='text' AND matches(atom))
                   ) ORDER BY revision
               )
           ) END AS matching_revisions
           FROM work_board h JOIN events q ON q.hunch_id=h.id AND q.revision=(
               SELECT max(revision) FROM events WHERE hunch_id=h.id AND kind IN ('propose','revise'))
           WHERE reader=? AND investigation=?
           AND matching_revisions IS NOT '[]' AND (? IS NULL OR h.state=?)
           AND (NOT ? OR json_array_length(h.parents)=0)
           AND (? IS NULL OR EXISTS (
               SELECT 1 FROM json_each(h.parents) WHERE value ->> 'id' = ?))
           AND CASE ? WHEN 'mine' THEN EXISTS (
               SELECT 1 FROM active_work WHERE hunch_id=h.id AND actor=h.reader)
               WHEN 'contributed' THEN EXISTS (
               SELECT 1 FROM events WHERE hunch_id=h.id AND actor=h.reader)
               WHEN 'new_to_me' THEN h.audience='shared' AND h.state IN ('proposed','tracking')
               AND NOT EXISTS (SELECT 1 FROM events WHERE hunch_id=h.id AND actor=h.reader)
               WHEN 'unattended' THEN NOT EXISTS (
               SELECT 1 FROM active_work WHERE hunch_id=h.id) ELSE 1 END
           ORDER BY updated_at DESC, h.id LIMIT ? OFFSET ?""",
        (
            bool(term),
            actor,
            case,
            state,
            state,
            roots_only,
            parent,
            parent,
            participation,
            limit + 1,
            offset,
        ),
    ).fetchall()
    return {
        "hunches": [_decode(db, r) for r in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def explore(db, actor, item, leaves_only, offset, limit):
    root = _get(db, actor, item)
    children = defaultdict(list)
    # Filter before counting: a private follow-up cannot change a shared leaf for a contributor.
    for parent, child in db.execute(
        """SELECT p.value ->> 'id', h.id FROM visible_hunches h
           JOIN events first ON first.hunch_id=h.id AND first.revision=1, json_each(h.parents) p
           WHERE h.reader=? AND h.investigation=? ORDER BY first.rowid""",
        (actor, root["investigation"]),
    ):
        children[parent].append(child)

    # Breadth first visits shared descendants once, at their shortest distance from the root.
    queue = deque([item])
    depth = {item: 0}
    page = []
    skipped = 0
    while queue:
        current = queue.popleft()
        for child in children[current]:
            if child not in depth:
                depth[child] = depth[current] + 1
                queue.append(child)
        if leaves_only and children[current]:
            continue
        if skipped < offset:
            skipped += 1
            continue
        if len(page) == limit:
            return {"hunches": page, "next_offset": offset + limit}
        hunch = root if current == item else _get(db, actor, current)
        page.append({**hunch, "depth": depth[current], "child_count": len(children[current])})
    return {"hunches": page, "next_offset": None}


def origins(db, actor, item, revision, offset, limit):
    # Unlike the current board, two paths may reach different revisions of the same brief.
    queue = deque([(item, revision)])
    depth = {(item, revision): 0}
    steps = []
    skipped = 0
    while queue:
        if len(steps) == limit:
            return {"steps": steps, "next_offset": offset + limit}
        key = queue.popleft()
        row = db.execute(
            """SELECT h.id, h.audience, h.statement AS current_statement, e.revision,
                      e.actor, e.kind, e.statement, e.body, e.parents, e.responds_to,
                      first.body AS opening_reason
               FROM visible_hunches h JOIN events e ON e.hunch_id=h.id
               JOIN events first ON first.hunch_id=h.id AND first.revision=1
               WHERE h.reader=? AND h.id=? AND e.revision=?""",
            (actor, *key),
        ).fetchone()
        if not row:
            raise InboxError("Hunch revision not found")
        step = dict(row)
        step["parents"] = json.loads(step["parents"])
        for parent in step["parents"]:
            ref = parent["id"], parent["revision"]
            if ref not in depth:
                depth[ref] = depth[key] + 1
                queue.append(ref)
        if skipped < offset:
            skipped += 1
            continue
        if step["revision"] == 1:
            del step["opening_reason"]
        if target := step["responds_to"]:
            step["statement"] = _thread_statement(db, step["id"], target)
        current = step.pop("current_statement")
        if step["statement"] != current:
            step["wording_change"] = _wording_change(db, step["id"], step["statement"], current)
        steps.append({**step, "depth": depth[key]})
    return {"steps": steps, "next_offset": None}


def activity(db, actor, case, after, limit, kind=None):
    _role(db, actor, case)
    start = 0
    if after:
        row = db.execute(
            """SELECT e.rowid FROM events e JOIN visible_hunches h ON h.id=e.hunch_id
               WHERE reader=? AND investigation=? AND e.id=?""",
            (actor, case, after),
        ).fetchone()
        if not row:
            raise InboxError("Event not found")
        start = row[0]
    rows = db.execute(
        """SELECT e.*, h.audience, h.statement AS current_statement
           FROM events e JOIN visible_hunches h ON h.id=e.hunch_id
           WHERE reader=? AND investigation=? AND e.rowid>? AND (? IS NULL OR e.kind=?)
           ORDER BY e.rowid LIMIT ?""",
        (actor, case, start, kind, kind, limit + 1),
    ).fetchall()
    events = [_decode(db, r) for r in rows[:limit]]
    return {
        "events": events,
        "cursor": events[-1]["id"] if events else after,
        "more": len(rows) > limit,
    }


def read(db, actor, item, after_revision, limit):
    hunch = _get(db, actor, item)
    rows = db.execute(
        """SELECT *, ? AS current_statement FROM events WHERE hunch_id=? AND revision>?
           ORDER BY revision LIMIT ?""",
        (hunch["statement"], item, after_revision, limit),
    )
    events = [_decode(db, row) for row in rows]
    return {
        "hunch": hunch,
        "events": events,
        "more": after_revision + len(events) < hunch["revision"],
    }


def _parents(db, actor, hunch, parents):
    ids = [ref["id"] for ref in parents]
    if len(ids) != len(set(ids)):
        raise InboxError("Duplicate parent")
    for ref in parents:
        parent = _get(db, actor, ref["id"])
        if parent["investigation"] != hunch["investigation"] or (
            hunch["audience"] == "shared" and parent["audience"] == "private"
        ):
            raise InboxError("Cannot reference that parent here")
        if ref["revision"] > parent["revision"]:
            raise InboxError("Parent revision not found")

    # Follow current links, not historical ones. UNION visits a common ancestor once.
    if (
        hunch["revision"]
        and db.execute(
            """WITH RECURSIVE ancestors(id) AS (
               SELECT value FROM json_each(?)
               UNION
               SELECT p.value ->> 'id' FROM ancestors a
               JOIN visible_hunches h ON h.id=a.id AND reader=?, json_each(h.parents) p
           ) SELECT 1 FROM ancestors WHERE id=?""",
            (json.dumps(ids), actor, hunch["id"]),
        ).fetchone()
    ):
        raise InboxError("Move would create a cycle")
    return parents


def _append(db, actor, hunch, kind, body, *, source=None, responds_to=None):
    event_id = uuid4().hex
    revision = hunch["revision"] + 1
    db.execute(
        """INSERT INTO events(id,hunch_id,revision,at,actor,kind,body,statement,parents,
                              state,source,responds_to) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            event_id,
            hunch["id"],
            revision,
            now(),
            actor,
            kind,
            body,
            hunch["statement"],
            json.dumps(hunch["parents"]),
            hunch["state"],
            json.dumps(source) if source else None,
            responds_to,
        ),
    )
    return {
        "id": hunch["id"],
        "revision": revision,
        "event_id": event_id,
        "state": hunch["state"],
    }


def propose(db, actor, case, audience, questions, parents):
    if _role(db, actor, case) != "lead" and audience != "shared":
        raise InboxError("Private hunches require a lead")
    common = {
        "investigation": case,
        "author": actor,
        "audience": audience,
        "revision": 0,
        "state": "proposed",
    }
    common["parents"] = _parents(db, actor, common, parents)
    opened = []
    for question in questions:
        hunch = {**common, "id": uuid4().hex, "statement": question["statement"]}
        db.execute("INSERT INTO hunches VALUES (?,?,?,?)", (hunch["id"], case, actor, audience))
        opened.append(_append(db, actor, hunch, "propose", question["reason"]))
    return {"hunches": opened}


def contribute(db, actor, item, kind, body, responds_to, sources):
    hunch = _get(db, actor, item)
    if kind == "evidence" and not sources:
        raise InboxError("Supply a source for evidence")
    if sources and kind not in ("evidence", "negative_result"):
        raise InboxError("Cite sources only for evidence or a negative_result")
    if not 1 <= responds_to <= hunch["revision"]:
        raise InboxError("Target revision not found")
    # Keep the original object at the root so older readers can display the first citation.
    source = sources[0] if sources else None
    if sources and len(sources) > 1:
        source = {**source, "additional_sources": sources[1:]}
    result = _append(db, actor, hunch, kind, body, source=source, responds_to=responds_to)
    original = _thread_statement(db, item, responds_to)
    if original != hunch["statement"]:
        result["wording_change"] = _wording_change(db, item, original, hunch["statement"])
    return result


TRANSITIONS = {
    "track": ({"proposed"}, "tracking"),
    "park": ({"proposed", "tracking"}, "parked"),
    "decline": ({"proposed", "tracking"}, "declined"),
    "reopen": ({"parked", "declined"}, "proposed"),
}


def change(db, actor, item, expected_revision, action, reason, statement, parents):
    hunch = _get(db, actor, item)
    if _role(db, actor, hunch["investigation"]) != "lead":
        raise InboxError(
            "Only a lead can change a question. Use contribute to reply or propose to branch."
        )
    if expected_revision != hunch["revision"]:
        raise InboxError("Stale revision. Read the new events before changing this hunch.")
    if (action == "revise") != (statement is not None) or (action == "move") != (
        parents is not None
    ):
        raise InboxError("Supply statement only for revise, parents only for move")
    if action == "revise":
        if hunch["state"] != "proposed":
            raise InboxError("Revise a proposal, or branch to propose a different wording")
        hunch["statement"] = statement
    elif action == "move":
        hunch["parents"] = _parents(db, actor, hunch, parents)
    else:
        allowed, target = TRANSITIONS[action]
        if hunch["state"] not in allowed:
            raise InboxError("Invalid action for current state")
        hunch["state"] = target
    return _append(db, actor, hunch, action, reason)


def shared_event(db, actor, case, item, revision):
    if _role(db, actor, case) != "lead":
        raise InboxError("Only a lead can authorize a handoff")
    row = db.execute(
        """SELECT e.rowid AS position, e.* FROM events e JOIN visible_hunches h ON h.id=e.hunch_id
           WHERE reader=? AND investigation=? AND audience='shared' AND h.id=? AND e.revision=?""",
        (actor, case, item, revision),
    ).fetchone()
    if not row:
        raise InboxError("Shared revision not found")
    return _decode(db, row)
