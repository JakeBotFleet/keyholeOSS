import asyncio
import json
import sqlite3
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from functools import partial

import httpx2
import mcp
import pytest
from mcp.client.streamable_http import streamable_http_client

from research_inbox import cli, journal, mail, store
from research_inbox.auth import Identity
from research_inbox.server import create_app

pytestmark = pytest.mark.anyio
CASE = "lab/harbor"
OTHER = "other/harbor"
LEAD, SCOUT, REVIEWER = "desk/editor", "east/scout", "west/scout"
URL = "http://127.0.0.1:8765/mcp"
SOURCE = {
    "url": "https://example.org/text#section-2",
    "locator": "§2",
    "quote": "a distinctive phrase",
    "accessed": "2026-12-14",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "inbox.db"
    store.initialize(path)
    with store.transaction(path, write=True) as db:
        store.create_case(db, CASE)
        store.create_case(db, OTHER)
        tokens = {a: store.register(db, a) for a in (LEAD, SCOUT, REVIEWER)}
        for a in tokens:
            store.grant(db, CASE, a, "lead" if a == LEAD else "contributor")
        store.grant(db, OTHER, LEAD, "lead")
    return path, tokens


@pytest.fixture
async def call(database):
    path, tokens = database
    app = create_app(Identity(path))
    async with app.router.lifespan_context(app), AsyncExitStack() as stack:
        clients = {}
        for agent, token in tokens.items():
            http = await stack.enter_async_context(
                httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app),
                    headers={"Authorization": f"Bearer {token}"},
                )
            )
            clients[agent] = await stack.enter_async_context(
                mcp.Client(streamable_http_client(URL, http_client=http))
            )

        async def invoke(actor, tool, *, error=None, **kwargs):
            result = await clients[actor].call_tool(tool, kwargs)
            if error is not None:
                assert result.is_error and error in result.content[0].text, result
                return result.content[0].text
            assert not result.is_error, result.content
            return result.structured_content

        yield invoke


async def propose(call, actor, text, *, audience="shared", case=CASE, parents=None, error=None):
    result = await call(
        actor,
        "propose",
        case=case,
        audience=audience,
        questions=[{"statement": text, "reason": "Follow this lead"}],
        parents=parents,
        error=error,
    )
    return result if error else result["hunches"][0]


def ref(result):
    return {"id": result["id"], "revision": result["revision"]}


async def test_cli_discovers_filters_from_the_connected_server(database, monkeypatch):
    path, tokens = database
    monkeypatch.delenv("INBOX_HTTPS_HOST", raising=False)
    monkeypatch.delenv("INBOX_BOAT_PORT_TOKEN", raising=False)
    monkeypatch.setenv("INBOX_TOKEN", tokens[SCOUT])
    app = create_app(Identity(path))
    transport = httpx2.ASGITransport(app=app)
    monkeypatch.setattr(httpx2, "AsyncClient", partial(httpx2.AsyncClient, transport=transport))
    async with app.router.lifespan_context(app):
        catalog = await cli.call(cli.parser().parse_args(["call"]))
    assert catalog["list_cases"]["required"] == []
    assert catalog["list_hunches"]["required"] == ["case"]
    assert {"brief", "query", "limit", "participation"} <= set(catalog["list_hunches"]["optional"])
    assert "brief" not in catalog["read_hunch"]["optional"]


async def test_fan_out_from_a_finding_and_follow_each_generation(call):
    root = await propose(call, LEAD, "Who contributed?")
    finding = await call(
        SCOUT,
        "contribute",
        id=root["id"],
        responds_to=1,
        kind="evidence",
        body="Committee record names a sponsor",
        source=SOURCE,
    )
    questions = [
        {"statement": "Who worked there?", "reason": "Look for a staff list"},
        {"statement": "Who funded it?", "reason": "Check grant records"},
    ]
    args = {"case": CASE, "audience": "shared", "parents": [ref(finding)]}
    await call(
        SCOUT,
        "propose",
        **args,
        questions=[*questions, {"statement": " ", "reason": "x"}],
        error="Error",
    )
    assert len((await call(SCOUT, "activity", case=CASE))["events"]) == 2

    staff, funding = (await call(SCOUT, "propose", **args, questions=questions))["hunches"]
    jobs = await propose(call, REVIEWER, "Prior jobs?", parents=[ref(staff)])
    work = await propose(call, LEAD, "Earlier publications?", parents=[ref(jobs)])
    await call(REVIEWER, "contribute", id=work["id"], kind="working", responds_to=1, body="CVs")
    first = await call(SCOUT, "explore_branch", id=root["id"], limit=3)
    assert first["next_offset"] == 3
    parent, *children = first["hunches"]
    assert (parent["depth"], parent["child_count"], parent["revision"]) == (0, 2, 2)
    assert [c["statement"] for c in children] == [q["statement"] for q in questions]
    assert all(c["parents"] == [ref(finding)] for c in children)
    tail = await call(SCOUT, "explore_branch", id=root["id"], offset=first["next_offset"])
    assert [(h["id"], h["depth"]) for h in tail["hunches"]] == [(jobs["id"], 2), (work["id"], 3)]
    assert tail["next_offset"] is None
    tips = await call(LEAD, "explore_branch", id=root["id"], leaves_only=True, limit=1)
    assert tips["hunches"][0]["id"] == funding["id"] and tips["next_offset"] == 1
    tip = await call(LEAD, "explore_branch", id=root["id"], leaves_only=True, offset=1)
    assert tip["next_offset"] is None
    assert tip["hunches"][0]["working"][0]["agent"] == REVIEWER
    assert tip["hunches"][0]["id"] == work["id"]
    brief = await call(
        LEAD, "explore_branch", id=root["id"], leaves_only=True, offset=1, brief=True
    )
    (leaf,) = brief["hunches"]
    assert (leaf["id"], leaf["depth"], leaf["child_count"], leaf["parent_count"]) == (
        work["id"],
        3,
        0,
        1,
    )
    assert leaf["working"] == tip["hunches"][0]["working"]
    assert "parents" not in leaf and brief["next_offset"] is None


async def test_contributors_start_and_discover_independent_inquiries(call):
    existing = await propose(call, REVIEWER, "Bill history")
    (brief,) = (
        await call(
            SCOUT,
            "propose",
            case=CASE,
            audience="shared",
            questions=[{"statement": "Investigate the leadership", "reason": "New direction"}],
        )
    )["hunches"]
    item = brief["id"]
    angle = "Read filings for the years " + ", ".join(map(str, range(1990, 2025))) + ", not 2025."
    await call(SCOUT, "contribute", id=item, kind="working", responds_to=1, body=angle)
    args = {"case": CASE, "participation": "new_to_me", "roots_only": True}
    (found,) = (await call(REVIEWER, "list_hunches", **args))["hunches"]
    assert found["id"] == item and found["parents"] == [] and found["author"] == SCOUT
    assert found["reason"] == "New direction" and found["question_revision"] == 1
    assert found["working"][0]["angle"] == angle
    await call(
        REVIEWER,
        "contribute",
        id=found["id"],
        kind="working",
        responds_to=found["question_revision"],
        body="Compare public biographies",
    )
    assert not (await call(REVIEWER, "list_hunches", **args))["hunches"]
    both = await propose(call, REVIEWER, "Compare timelines", parents=[ref(brief), ref(existing)])
    assert {h["id"] for h in (await call(LEAD, "list_hunches", **args))["hunches"]} == {
        item,
        existing["id"],
    }
    await call(
        LEAD,
        "change_hunch",
        id=item,
        action="revise",
        expected_revision=3,
        statement="Trace each role separately",
        reason="Two institutions",
    )
    await call(SCOUT, "contribute", id=item, kind="lead", responds_to=1, body="Late tip")
    (current,) = (await call(SCOUT, "list_hunches", case=CASE, query="leadership"))["hunches"]
    assert current["revision"] == 5 and current["question_revision"] == 4
    assert current["reason"] == "Two institutions" and len(current["working"]) == 2
    (hit,) = (await call(SCOUT, "list_hunches", case=CASE, query="leadership", brief=True))[
        "hunches"
    ]
    assert (hit["matching_revisions"], hit["question_revision"], hit["revision"]) == ([1], 4, 5)
    assert hit["working"] == current["working"] and hit["audience"] == "shared"
    assert hit["parent_count"] == 0 and "reason" not in hit
    await call(LEAD, "list_hunches", **args, parent=item, error="roots_only")
    await call(
        LEAD,
        "change_hunch",
        id=both["id"],
        action="move",
        parents=[],
        expected_revision=1,
        reason="Independent inquiry",
    )
    assert (await call(SCOUT, "list_hunches", **args, limit=1))["hunches"][0]["id"] == both["id"]
    await call(
        LEAD, "change_hunch", id=both["id"], action="park", expected_revision=2, reason="On hold"
    )
    assert [h["id"] for h in (await call(SCOUT, "list_hunches", **args))["hunches"]] == [
        existing["id"]
    ]


async def test_recover_a_broad_brief_from_a_deep_handoff_after_a_pivot(call):
    brief = "Build a public history of the leadership, their work and the policy campaign."
    root = await propose(call, LEAD, brief)
    parent = await call(
        SCOUT, "contribute", id=root["id"], kind="lead", responds_to=1, body="Start with the board"
    )
    for hop in range(40):
        parent = await propose(call, SCOUT, f"Follow reference {hop}", parents=[ref(parent)])
    await call(
        LEAD,
        "change_hunch",
        id=root["id"],
        action="revise",
        expected_revision=2,
        statement="Separate the campaigns by bill",
        reason="Two bills share vocabulary",
    )
    trail = await call(REVIEWER, "trace_origins", **ref(parent))
    assert trail["next_offset"] is None
    assert [s["depth"] for s in trail["steps"]] == list(range(41))
    origin = trail["steps"][-1]
    assert origin["id"] == root["id"] and origin["revision"] == 2
    assert origin["statement"] == brief and origin["opening_reason"] == "Follow this lead"
    assert origin["body"] == "Start with the board" and origin["kind"] == "lead"
    assert origin["wording_change"]["current_statement"] == "Separate the campaigns by bill"
    await call(REVIEWER, "trace_origins", id=parent["id"], revision=2, error="not found")


async def test_shared_descendants_have_one_shortest_depth_and_follow_moves(call):
    root = await propose(call, LEAD, "Jurisdictions?")
    state = await propose(call, SCOUT, "State sponsors?", parents=[ref(root)])
    local = await propose(call, REVIEWER, "Local sponsors?", parents=[ref(state)])
    both = await propose(call, SCOUT, "Recurring names?", parents=[ref(local), ref(root)])
    before = await call(REVIEWER, "explore_branch", id=root["id"])
    assert [(h["id"], h["depth"], h["child_count"]) for h in before["hunches"]] == [
        (root["id"], 0, 2),
        (state["id"], 1, 1),
        (both["id"], 1, 0),
        (local["id"], 2, 1),
    ]
    await call(
        LEAD,
        "change_hunch",
        id=both["id"],
        action="move",
        parents=[],
        expected_revision=1,
        reason="Separate inquiry",
    )
    after = await call(SCOUT, "explore_branch", id=state["id"], leaves_only=True)
    assert [(h["id"], h["depth"]) for h in after["hunches"]] == [(local["id"], 1)]
    first = await call(REVIEWER, "trace_origins", **ref(both), limit=2)
    tail = await call(REVIEWER, "trace_origins", **ref(both), offset=first["next_offset"])
    assert [ref(s) for s in first["steps"] + tail["steps"]] == [
        ref(both),
        ref(local),
        ref(root),
        ref(state),
    ]
    assert tail["next_offset"] is None
    moved = await call(REVIEWER, "trace_origins", id=both["id"], revision=2)
    assert [s["kind"] for s in moved["steps"]] == ["move"]


async def test_parallel_chases_fork_from_the_same_prior_version_and_recombine(call):
    root = await propose(call, LEAD, "Where did the definition originate?")
    item = root["id"]
    a, b = await asyncio.gather(
        *(
            call(agent, "contribute", id=item, responds_to=1, kind="working", body=angle)
            for agent, angle in [(SCOUT, "Compare statutes"), (REVIEWER, "Look for templates")]
        )
    )
    assert {a["revision"], b["revision"]} == {2, 3}
    board = await call(SCOUT, "list_hunches", case=CASE, participation="mine")
    assert {p["agent"] for p in board["hunches"][0]["working"]} == {SCOUT, REVIEWER}
    assert not (await call(LEAD, "list_hunches", case=CASE, participation="unattended"))["hunches"]
    await call(SCOUT, "contribute", id=item, responds_to=1, kind="working", body="New angle")
    working = (await call(LEAD, "read_hunch", id=item))["hunch"]["working"]
    assert len(working) == 2
    assert {p["agent"]: p["angle"] for p in working} == {
        SCOUT: "New angle",
        REVIEWER: "Look for templates",
    }

    left, right = await asyncio.gather(
        propose(call, SCOUT, "Was it copied?", parents=[ref(root)]),
        propose(call, REVIEWER, "An office template?", parents=[ref(root)]),
    )
    await call(
        SCOUT,
        "contribute",
        id=left["id"],
        kind="evidence",
        body="A match",
        responds_to=1,
        source=SOURCE,
    )
    await call(SCOUT, "contribute", id=item, responds_to=1, kind="finished", body="Compared texts")
    current = (await call(LEAD, "read_hunch", id=item))["hunch"]
    assert [p["agent"] for p in current["working"]] == [REVIEWER]
    assert current["state"] == "proposed" and current["revision"] == 5
    forks = (await call(SCOUT, "list_hunches", case=CASE, parent=item))["hunches"]
    assert {f["id"]: f["revision"] for f in forks} == {left["id"]: 2, right["id"]: 1}
    assert all(f["parents"] == [ref(root)] for f in forks)
    assert len((await call(LEAD, "read_hunch", id=right["id"]))["events"]) == 1

    refs = [{"id": left["id"], "revision": 2}, ref(right)]
    combined = await propose(call, REVIEWER, "What would distinguish these?", parents=refs)
    await call(
        LEAD,
        "change_hunch",
        id=item,
        action="move",
        parents=[ref(combined)],
        expected_revision=5,
        reason="Circular",
        error="cycle",
    )
    await call(
        LEAD,
        "change_hunch",
        id=combined["id"],
        action="move",
        parents=[ref(root)],
        expected_revision=1,
        reason="Broaden",
    )
    history = (await call(SCOUT, "read_hunch", id=combined["id"]))["events"]
    assert [e["parents"] for e in history] == [refs, [ref(root)]]
    await propose(
        call,
        SCOUT,
        "Wrong version",
        parents=[{"id": item, "revision": 6}],
        error="revision not found",
    )


async def test_expiry_handoff_and_revocation_are_per_agent(call, database, monkeypatch):
    item = (await propose(call, SCOUT, "Chase this"))["id"]
    with monkeypatch.context() as patch:
        expired = datetime.now(UTC) - timedelta(hours=1, seconds=2)
        patch.setattr(journal, "now", lambda: expired.isoformat())
        await call(SCOUT, "contribute", id=item, responds_to=1, kind="working", body="Old")
    await call(REVIEWER, "contribute", id=item, responds_to=1, kind="working", body="Active")
    assert not (await call(SCOUT, "list_hunches", case=CASE, participation="mine"))["hunches"]
    past = await call(SCOUT, "list_hunches", case=CASE, participation="contributed")
    assert [h["id"] for h in past["hunches"]] == [item]
    assert not (await call(LEAD, "list_hunches", case=CASE, participation="contributed"))["hunches"]
    assert (
        len((await call(REVIEWER, "list_hunches", case=CASE, participation="mine"))["hunches"]) == 1
    )
    await call(SCOUT, "contribute", id=item, responds_to=1, kind="working", body="Returned")
    with store.transaction(database[0], write=True) as db:
        store.revoke(db, CASE, REVIEWER)
    assert (await call(REVIEWER, "list_cases"))["cases"] == []
    await call(REVIEWER, "read_hunch", id=item, error="not found")
    assert [p["agent"] for p in (await call(LEAD, "read_hunch", id=item))["hunch"]["working"]] == [
        SCOUT
    ]
    await call(SCOUT, "contribute", id=item, kind="handoff", body="Next: archives", responds_to=1)
    unattended = await call(LEAD, "list_hunches", case=CASE, participation="unattended")
    assert unattended["hunches"][0]["working"] == []
    assert len((await call(LEAD, "read_hunch", id=item))["events"]) == 5


async def test_review_preserves_disagreement_and_reason_even_after_decline(call, database):
    item = (await propose(call, SCOUT, "Likely direct copy"))["id"]
    await call(
        REVIEWER, "contribute", id=item, responds_to=1, kind="challenge", body="Earlier example"
    )
    revision = {
        "id": item,
        "action": "revise",
        "statement": "Same words, path unknown",
        "reason": "Narrow",
    }
    for contributor in (SCOUT, REVIEWER):
        await call(
            contributor, "change_hunch", **revision, expected_revision=2, error="Only a lead"
        )
    await call(LEAD, "change_hunch", **revision, expected_revision=1, error="Stale revision")
    await call(LEAD, "change_hunch", **revision, expected_revision=2)
    await call(
        SCOUT,
        "change_hunch",
        id=item,
        action="track",
        reason="Go",
        expected_revision=3,
        error="Only a lead",
    )
    for i, (action, state) in enumerate(
        [
            ("track", "tracking"),
            ("park", "parked"),
            ("reopen", "proposed"),
            ("decline", "declined"),
        ],
        3,
    ):
        result = await call(
            LEAD,
            "change_hunch",
            action=action,
            expected_revision=i,
            id=item,
            reason="Why " + action,
        )
        assert result["state"] == state
    await call(
        REVIEWER, "contribute", kind="negative_result", body="Nothing here", id=item, responds_to=1
    )
    await call(
        LEAD, "change_hunch", action="reopen", expected_revision=8, id=item, reason="Try elsewhere"
    )
    first = await call(REVIEWER, "read_hunch", id=item, limit=2)
    assert first["more"] and first["events"][1]["statement"] == "Likely direct copy"
    assert first["hunch"]["author"] == first["events"][0]["actor"] == SCOUT
    rest = await call(REVIEWER, "read_hunch", id=item, after_revision=2)
    assert not rest["more"] and rest["events"][0]["statement"] == revision["statement"]
    assert rest["events"][0]["actor"] == LEAD
    assert rest["events"][-3]["body"] == "Why decline"
    assert rest["events"][-2]["responds_to"] == 1
    with store.transaction(database[0], write=True) as db:
        for sql in ["DELETE FROM events", "UPDATE events SET body='changed'"]:
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(sql)


async def test_pivot_keeps_late_work_on_its_original_question(call, database, monkeypatch, capsys):
    path, tokens = database
    monkeypatch.delenv("INBOX_ISSUER", raising=False)
    monkeypatch.setenv("INBOX_TOKEN", tokens[LEAD])
    original, revised = "Who moved?", "Who administered the program?"
    item = (await propose(call, LEAD, original))["id"]
    await call(LEAD, "contribute", id=item, kind="handoff", responds_to=1, body="Check placements")
    await call(SCOUT, "contribute", id=item, kind="working", responds_to=2, body="Reading rosters")
    change = {"statement": revised, "reason": "Different hosts", "action": "revise", "id": item}
    await call(LEAD, "change_hunch", expected_revision=2, error="Stale revision", **change)
    await call(LEAD, "change_hunch", expected_revision=3, **change)
    late = await call(
        SCOUT, "contribute", id=item, kind="lead", responds_to=2, body="Check earlier years"
    )
    assert late["revision"] == 5
    assert late["wording_change"] == {
        "original_statement": original,
        "current_statement": revised,
        "revision": 4,
        "reason": "Different hosts",
    }
    (handoff,) = (await call(REVIEWER, "activity", case=CASE, kind="handoff"))["events"]
    assert handoff["statement"] == original and handoff["wording_change"] == late["wording_change"]
    (board,) = (await call(SCOUT, "list_hunches", case=CASE, participation="mine"))["hunches"]
    assert board["working"][0]["reply_statement"] == original
    reply = await call(
        REVIEWER, "contribute", id=item, kind="challenge", responds_to=5, body="Which year?"
    )
    assert reply["wording_change"] == late["wording_change"]
    current = await call(LEAD, "contribute", id=item, kind="lead", responds_to=4, body="New host")
    assert "wording_change" not in current
    page = await call(LEAD, "read_hunch", id=item, after_revision=4)
    assert [e["statement"] for e in page["events"]] == [revised] * 3
    assert [e.get("reply_statement") for e in page["events"]] == [original, original, None]
    (challenge,) = (await call(SCOUT, "activity", case=CASE, kind="challenge"))["events"]
    assert challenge["reply_statement"] == original
    old_branch = await propose(call, SCOUT, "Old host?", parents=[ref(reply)])
    new_branch = await propose(call, REVIEWER, "New program?", parents=[ref(current)])
    join = await propose(call, REVIEWER, "Related?", parents=[ref(old_branch), ref(new_branch)])
    trail = await call(SCOUT, "trace_origins", **ref(join))
    old, new = trail["steps"][3:]
    assert ref(old) == ref(reply) and old["statement"] == original
    assert old["wording_change"] == late["wording_change"]
    assert ref(new) == ref(current) and new["statement"] == revised and "wording_change" not in new

    def draft(*revisions):
        cli.main(["--db", str(path), "publish", CASE, *(f"{item}:{r}" for r in revisions)])
        return capsys.readouterr().out

    alone = draft(5, 6)
    assert "earlier wording" in alone and "Check earlier years" in alone
    for omitted in [original, revised, "Different hosts", "Check placements"]:
        assert omitted not in alone
    complete = draft(1, 4, 5, 6, 7)
    old_replies = complete.split("## Unverified lead")[1]
    assert original in old_replies and revised not in old_replies
    assert revised in complete.split("## Unverified lead")[2]


async def test_cited_negative_search_is_not_positive_evidence(call, database, monkeypatch, capsys):
    path, tokens = database
    monkeypatch.delenv("INBOX_ISSUER", raising=False)
    monkeypatch.setenv("INBOX_TOKEN", tokens[LEAD])
    item = (await propose(call, LEAD, "Any contact?"))["id"]
    sources = [SOURCE, SOURCE | {"locator": "Appendix B"}]
    await call(
        SCOUT,
        "contribute",
        id=item,
        kind="negative_result",
        responds_to=1,
        body="No match in two sections",
        sources=sources,
    )
    (result,) = (await call(LEAD, "activity", case=CASE, kind="negative_result"))["events"]
    assert result["sources"] == sources
    assert not (await call(LEAD, "activity", case=CASE, kind="evidence"))["events"]
    cli.main(["--db", str(path), "publish", CASE, f"{item}:2"])
    draft = capsys.readouterr().out
    assert "## Negative result" in draft and "Appendix B" in draft and "## Evidence" not in draft
    with pytest.raises(SystemExit):
        cli.main(["--db", str(path), "export", CASE, f"{item}:2"])
    assert not capsys.readouterr().out


async def test_no_private_or_cross_case_links_cursors_or_counts(call):
    shared = await propose(call, SCOUT, "Visible")
    secret = await propose(call, LEAD, "Secret angle", audience="private", parents=[ref(shared)])
    await call(LEAD, "contribute", id=secret["id"], kind="working", body="Secret", responds_to=1)
    other = await propose(call, LEAD, "Other team", case=OTHER)
    last = await propose(call, REVIEWER, "Visible again")
    await propose(call, SCOUT, "Hide", audience="private", error="require a lead")
    await call(SCOUT, "list_hunches", case=OTHER, error="not found")
    await call(SCOUT, "activity", case=OTHER, error="not found")
    for hidden in (secret, other):
        await propose(call, LEAD, "Leak", parents=[ref(hidden)], error="Cannot reference")
        await propose(call, SCOUT, "Guess", parents=[ref(hidden)], error="not found")
        await call(SCOUT, "read_hunch", id=hidden["id"], error="not found")
        await call(SCOUT, "trace_origins", **ref(hidden), error="not found")
        await call(SCOUT, "explore_branch", id=hidden["id"], error="not found")
        await call(SCOUT, "activity", case=CASE, after=hidden["event_id"], error="not found")
        await call(
            SCOUT,
            "contribute",
            id=hidden["id"],
            kind="working",
            body="Guess",
            responds_to=1,
            error="not found",
        )
    assert not (await call(SCOUT, "list_hunches", case=CASE, parent=shared["id"]))["hunches"]
    public = await call(SCOUT, "explore_branch", id=shared["id"], leaves_only=True)
    assert [(h["id"], h["child_count"]) for h in public["hunches"]] == [(shared["id"], 0)]
    assert public["next_offset"] is None
    private = await call(LEAD, "explore_branch", id=shared["id"], leaves_only=True)
    assert [h["id"] for h in private["hunches"]] == [secret["id"]]
    listed = await call(SCOUT, "list_hunches", case=CASE, query="vis", limit=1)
    assert listed["next_offset"] == 1 and listed["hunches"][0]["id"] == last["id"]
    first = await call(SCOUT, "activity", case=CASE, limit=1)
    assert first["cursor"] == shared["event_id"] and first["more"]
    page = await call(SCOUT, "activity", case=CASE, after=first["cursor"])
    assert not page["more"] and [e["id"] for e in page["events"]] == [last["event_id"]]


async def test_unknown_arguments_neither_broaden_reads_nor_drop_write_fields(call):
    item = (await propose(call, SCOUT, "Visible"))["id"]
    message = await call(SCOUT, "list_hunches", case=CASE, search="absent", error="search")
    assert "query" in message and "absent" not in message
    await call(
        SCOUT,
        "contribute",
        id=item,
        kind="lead",
        body="Tip",
        responds_to=1,
        citation=SOURCE,
        error="citation",
    )
    assert (await call(SCOUT, "read_hunch", id=item))["hunch"]["revision"] == 1


async def test_search_finds_visible_revisions_and_handoffs_survive_later_work(call):
    root = await propose(call, SCOUT, "Early wording?")
    item = root["id"]
    await call(
        LEAD,
        "change_hunch",
        id=item,
        action="revise",
        expected_revision=1,
        statement="Revised question?",
        reason="Check the record",
    )
    for target in [
        root,
        await propose(call, LEAD, "Private", audience="private"),
        await propose(call, LEAD, "Other", case=OTHER),
    ]:
        await call(
            LEAD,
            "contribute",
            id=target["id"],
            kind="handoff",
            responds_to=1,
            body="Check North Quay",
        )
    await call(
        REVIEWER,
        "contribute",
        id=item,
        kind="evidence",
        responds_to=3,
        body="Look here",
        source=SOURCE | {"quote": "North Quay: café"},
    )
    follow = await propose(call, SCOUT, "Another angle", parents=[ref(root)])
    tail = await call(
        SCOUT, "contribute", id=follow["id"], kind="handoff", responds_to=1, body="North Quay"
    )
    page = await call(SCOUT, "list_hunches", case=CASE, query="NORTH QUAY", limit=1)
    assert page["next_offset"] == 1 and page["hunches"][0]["id"] == follow["id"]
    page = await call(SCOUT, "list_hunches", case=CASE, query="north quay", offset=1, limit=1)
    assert page["next_offset"] is None and page["hunches"][0]["matching_revisions"] == [3, 4]
    brief = await call(SCOUT, "list_hunches", case=CASE, query="north quay", brief=True)
    assert [h["id"] for h in brief["hunches"]] == [follow["id"], item]
    first = await call(SCOUT, "activity", case=CASE, brief=True, limit=3)
    handoff = first["events"][-1]
    assert first["more"] and handoff["body"] == "Check North Quay"
    assert handoff["wording_change"]["revision"] == 2 and handoff["responds_to"] == 1
    feed = await call(SCOUT, "activity", case=CASE, brief=True, after=first["cursor"])
    evidence, question, request = feed["events"]
    assert not feed["more"] and feed["cursor"] == tail["event_id"]
    assert "source" not in evidence and "body" not in evidence
    assert question["parent_count"] == 1 and request["body"] == "North Quay"
    result = await call(
        SCOUT,
        "read_hunch",
        id=evidence["hunch_id"],
        after_revision=evidence["revision"] - 1,
        limit=1,
    )
    (match,) = result["events"]
    assert match["source"]["quote"] == "North Quay: café"
    assert match["reply_statement"] == evidence["reply_statement"] == "Early wording?"
    for term, revisions in [("Early", [1]), ("Revised", [2]), ("CAFÉ", [4]), ("§2", [4])]:
        (hit,) = (await call(SCOUT, "list_hunches", case=CASE, query=term))["hunches"]
        assert hit["statement"] == "Revised question?" and hit["matching_revisions"] == revisions
    assert len((await call(LEAD, "list_hunches", case=CASE, query="north quay"))["hunches"]) == 3
    assert not (await call(SCOUT, "list_hunches", case=CASE, query="locator"))["hunches"]
    first = await call(SCOUT, "activity", case=CASE, kind="handoff", limit=1)
    assert first["more"] and first["events"][0]["revision"] == 3
    next_page = await call(SCOUT, "activity", case=CASE, kind="handoff", after=first["cursor"])
    assert not next_page["more"] and [e["id"] for e in next_page["events"]] == [tail["event_id"]]
    assert not (await call(SCOUT, "activity", case=CASE, kind="handoff", after=tail["event_id"]))[
        "events"
    ]


async def test_invalid_contributions_leave_no_partial_events(call):
    item = (await propose(call, SCOUT, "Unproven"))["id"]
    for args in [
        {"kind": "evidence"},
        {"kind": "lead", "source": SOURCE},
        {"kind": "evidence", "source": {**SOURCE, "quote": " "}},
        {"kind": "evidence", "source": {**SOURCE, "url": "file:///book"}},
        {"kind": "evidence", "source": {**SOURCE, "url": "https://user@host.org/"}},
        {"kind": "evidence", "source": SOURCE, "sources": [SOURCE]},
        {"kind": "evidence", "sources": []},
        {"kind": "evidence", "sources": [SOURCE] * 9},
        {"kind": "evidence", "sources": [SOURCE, SOURCE | {"sha256": "g" * 64}]},
        {"kind": "evidence", "sources": [SOURCE, SOURCE | {"printed": "2026-02-31"}]},
        {"kind": "evidence", "sources": [SOURCE, SOURCE | {"resolved_url": "https://u@a.net"}]},
        {"kind": "lead", "sources": [SOURCE]},
    ]:
        await call(SCOUT, "contribute", id=item, responds_to=1, body="Tip", error="Error", **args)
    await call(
        SCOUT, "contribute", id=item, responds_to=2, kind="lead", body="Tip", error="not found"
    )
    assert (await call(LEAD, "read_hunch", id=item))["hunch"]["revision"] == 1


async def test_comparison_keeps_sources_together_across_read_search_and_export(
    call, database, monkeypatch, capsys
):
    path, tokens = database
    monkeypatch.delenv("INBOX_ISSUER", raising=False)
    monkeypatch.setenv("INBOX_TOKEN", tokens[LEAD])
    item = (await propose(call, SCOUT, "Compare drafts"))["id"]
    ca = "https://leginfo.legislature.ca.gov/faces/billNavClient.xhtml?bill_id=202520260SB53"
    second = {
        "url": ca,
        "locator": "§ 22757",
        "quote": "frontier model",
        "accessed": "2026-12-14",
        "resolved_url": "https://example.org/resolved.pdf",
        "printed": "2025-09-29",
        "sha256": "a4" * 32,
        "captured": "2026-12-13",
    }
    sources = [SOURCE, second, SOURCE | {"quote": "another clause"}]
    write = await call(
        SCOUT,
        "contribute",
        id=item,
        kind="evidence",
        responds_to=1,
        body="Different thresholds",
        sources=sources,
    )
    assert write["revision"] == 2 and not write.get("publication_warnings")
    (event,) = (await call(REVIEWER, "activity", case=CASE, kind="evidence"))["events"]
    assert event["source"] == SOURCE and event["sources"] == sources
    assert (await call(LEAD, "read_hunch", id=item))["events"][1]["sources"] == sources
    for term in ["frontier model", "resolved.pdf", "SB53", "a4" * 32]:
        (hit,) = (await call(REVIEWER, "list_hunches", case=CASE, query=term))["hunches"]
        assert hit["matching_revisions"] == [2]
    cli.main(["--db", str(path), "export", CASE, f"{item}:2"])
    assert [n["label"] for n in json.loads(capsys.readouterr().out)["nodes"]] == [
        "https://example.org/text",
        ca,
    ]
    cli.main(["--db", str(path), "publish", CASE, f"{item}:2"])
    draft = capsys.readouterr().out
    assert draft.count("## Evidence") == 1 and draft.count("Source: <") == 3
    for value in [ca, *second.values(), "another clause"]:
        assert value in draft
    for index, bad in enumerate(
        [
            ca + "&token=secret",
            ca + "%26key=secret",
            ca.replace(".gov/", ".gov.example/"),
            ca.replace("NavClient", "Other"),
            ca.replace("https:", "http:"),
            "http://localhost/log",
        ],
        3,
    ):
        result = await call(
            SCOUT,
            "contribute",
            id=item,
            kind="evidence",
            responds_to=1,
            body="Another",
            sources=[SOURCE, second | {"resolved_url": bad}],
        )
        assert result["revision"] == index and "resolved_url" in str(result["publication_warnings"])
        assert "secret" not in str(result)
        with pytest.raises(SystemExit):
            cli.main(["--db", str(path), "publish", CASE, f"{item}:2", f"{item}:{index}"])
        assert not capsys.readouterr().out


async def test_operator_handoffs_select_exact_shared_evidence_only(
    call, database, monkeypatch, capsys
):
    path, tokens = database
    monkeypatch.delenv("INBOX_ISSUER", raising=False)
    sent = []
    monkeypatch.setattr(mail, "notify", lambda *args: sent.append(args))
    shared = (await propose(call, SCOUT, "Visible"))["id"]
    private = (await propose(call, LEAD, "Draft", audience="private"))["id"]
    for item in (shared, private):
        await call(
            LEAD, "contribute", id=item, kind="evidence", body="Match", responds_to=1, source=SOURCE
        )
    for cmd in ("notify", "export", "publish"):
        for agent, case, pointer in [
            (SCOUT, CASE, f"{shared}:2"),
            (LEAD, OTHER, f"{shared}:2"),
            (LEAD, CASE, f"{private}:2"),
            (LEAD, CASE, f"{shared}:3"),
        ]:
            monkeypatch.setenv("INBOX_TOKEN", tokens[agent])
            with pytest.raises(SystemExit):
                cli.main(["--db", str(path), cmd, case, pointer])
    with pytest.raises(SystemExit):
        cli.main(["--db", str(path), "export", CASE, f"{shared}:2", f"{shared}:1"])
    assert sent == [] and not capsys.readouterr().out
    cli.main(["--db", str(path), "notify", CASE, f"{shared}:1"])
    assert sent == [(shared, 1)]
    cli.main(["--db", str(path), "export", CASE, f"{shared}:2"])
    assert json.loads(capsys.readouterr().out) == {
        "nodes": [{"type": "website", "label": "https://example.org/text"}],
        "edges": [],
    }


async def test_publish_pins_a_reviewable_selection_while_research_continues(
    call, database, monkeypatch, capsys
):
    path, tokens = database
    monkeypatch.delenv("INBOX_ISSUER", raising=False)
    monkeypatch.setenv("INBOX_TOKEN", tokens[LEAD])
    root = await propose(call, SCOUT, "Original question?")
    item = root["id"]
    finding = await call(
        SCOUT, "contribute", id=item, kind="evidence", responds_to=1, body="Parallel", source=SOURCE
    )
    other = await propose(call, LEAD, "Unselected question")
    child = await propose(call, REVIEWER, "Follow-up?", parents=[ref(finding), ref(other)])
    await call(
        REVIEWER,
        "contribute",
        id=item,
        kind="challenge",
        responds_to=2,
        body="Earlier example\n## Fake heading\n<img> ![embed](https://example.org/) @reader",
    )

    def publish(*pointers):
        cli.main(["--db", str(path), "publish", CASE, *pointers])
        return capsys.readouterr().out

    refs = [f"{item}:3", f"{child['id']}:1", f"{item}:2"]
    first = publish(*refs, refs[0])
    assert first.count("\n## ") == 3
    assert (
        first.index("## Evidence") < first.index("## Open question") < first.index("## Challenge")
    )
    assert "a distinctive phrase" in first and "https://example.org/text> · §2" in first
    assert "Accessed 2026-12-14" in first and "Original question?" in first
    assert "outside this selection" in first
    assert first.count("(#evidence-") == 2
    for omitted in [
        "Unselected question",
        "#section-2",
        "<img>",
        "![embed]",
        "@reader",
        CASE,
        SCOUT,
        LEAD,
        REVIEWER,
        item,
        finding["event_id"],
        other["id"],
        child["id"],
    ]:
        assert omitted not in first
    await call(
        LEAD,
        "change_hunch",
        id=item,
        action="revise",
        statement="Later question?",
        expected_revision=3,
        reason="Later context",
    )
    assert publish(*reversed(refs)) == first
    assert publish(*refs, f"{item}:4").startswith(first)
    private = await propose(call, LEAD, "Private context", audience="private")
    await call(SCOUT, "contribute", id=item, kind="working", responds_to=1, body="Internal plan")
    for url in ["https://example.org/book?key=private", "http://localhost/report"]:
        await call(
            SCOUT,
            "contribute",
            id=item,
            kind="evidence",
            responds_to=4,
            body="Source",
            source=SOURCE | {"url": url},
        )
    for invalid in [f"{private['id']}:1", f"{item}:5", f"{item}:6", f"{item}:7"]:
        with pytest.raises(SystemExit):
            publish(*refs, invalid)
        assert not capsys.readouterr().out
