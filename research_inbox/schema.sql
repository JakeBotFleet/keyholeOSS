CREATE TABLE IF NOT EXISTS agents (
    handle TEXT PRIMARY KEY,
    token_hash BLOB UNIQUE,
    issuer TEXT,
    subject TEXT,
    registered_at TEXT NOT NULL,
    retired_at TEXT,
    UNIQUE (issuer, subject)
) STRICT;

CREATE TABLE IF NOT EXISTS investigations (
    name TEXT PRIMARY KEY
) STRICT;

CREATE TABLE IF NOT EXISTS grants (
    agent TEXT NOT NULL REFERENCES agents,
    investigation TEXT NOT NULL REFERENCES investigations,
    role TEXT NOT NULL CHECK (role IN ('lead', 'contributor')),
    PRIMARY KEY (agent, investigation)
) STRICT;

CREATE TABLE IF NOT EXISTS hunches (
    id TEXT PRIMARY KEY,
    investigation TEXT NOT NULL REFERENCES investigations,
    author TEXT NOT NULL REFERENCES agents,
    audience TEXT NOT NULL CHECK (audience IN ('shared', 'private'))
) STRICT;
CREATE INDEX IF NOT EXISTS by_investigation ON hunches(investigation);

-- Each event snapshots the hunch as it stood then. Even a move leaves the
-- original lineage and every reviewer's exact target intact.
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    hunch_id TEXT NOT NULL REFERENCES hunches,
    revision INTEGER NOT NULL CHECK (revision > 0),
    at TEXT NOT NULL,
    actor TEXT NOT NULL REFERENCES agents,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    statement TEXT NOT NULL,
    parents TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('proposed', 'tracking', 'parked', 'declined')),
    source TEXT,
    responds_to INTEGER,
    UNIQUE (hunch_id, revision),
    FOREIGN KEY (hunch_id, responds_to) REFERENCES events(hunch_id, revision)
) STRICT;
CREATE INDEX IF NOT EXISTS by_participant ON events(hunch_id, actor, revision)
WHERE kind IN ('working', 'finished', 'handoff');

CREATE TRIGGER IF NOT EXISTS no_event_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'append a new revision instead'); END;
CREATE TRIGGER IF NOT EXISTS no_event_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'history is append-only'); END;

CREATE VIEW IF NOT EXISTS current_hunches AS
SELECT h.*, e.revision, e.statement, e.parents, e.state, e.at AS updated_at, e.kind AS latest
FROM hunches h JOIN events e ON e.hunch_id = h.id
WHERE e.revision = (SELECT max(revision) FROM events WHERE hunch_id = h.id);

-- All agent-facing reads (including lineage checks) pass through this view.
CREATE VIEW IF NOT EXISTS visible_hunches AS
SELECT c.*, g.agent AS reader, g.role
FROM current_hunches c JOIN grants g ON g.investigation = c.investigation
WHERE c.audience = 'shared' OR g.role = 'lead';

-- Each agent signals its own activity. Nothing here reserves a question.
CREATE VIEW IF NOT EXISTS active_work AS
SELECT e.hunch_id, e.actor, e.revision, substr(e.body, 1, 160) AS angle,
       unixepoch(e.at) + 3600 AS active_until
FROM events e JOIN visible_hunches h ON h.id=e.hunch_id AND h.reader=e.actor
WHERE e.kind='working' AND unixepoch(e.at) + 3600 > unixepoch()
  AND NOT EXISTS (
    SELECT 1 FROM events newer WHERE newer.hunch_id=e.hunch_id AND newer.actor=e.actor
      AND newer.kind IN ('working', 'finished', 'handoff') AND newer.revision > e.revision
  );

CREATE VIEW IF NOT EXISTS work_board AS
SELECT h.*, (
    SELECT json_group_array(json_object('agent', actor, 'angle', angle,
                                       'revision', revision, 'active_until', active_until))
    FROM active_work WHERE hunch_id=h.id
) AS working
FROM visible_hunches h;
