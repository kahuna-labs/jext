-- Each transition is exactly {"from": <status>, "to": <status>}; both
-- endpoints must occur in statuses. For a Task's current status, the distinct
-- "to" values of matching "from" entries are the configured destinations.
-- Edges are directed: no inverse or transitive transition is implied. An
-- empty array permits no status change, and a configured edge is not an
-- authorization decision. Consumers must also check current Task authority,
-- membership and completion invariants.
--
-- revision identifies this Project's entire rule snapshot. Consumers bind it
-- to the project_workflow expected revision for project_id and reject stale
-- commands; eligibility projections carry the same workflow revision alongside
-- the Task revision. Rule changes must advance revision atomically.
CREATE TABLE project_workflow_rules (
    project_id TEXT PRIMARY KEY NOT NULL REFERENCES projects(id),
    statuses TEXT NOT NULL
        CHECK (json_valid(statuses) AND json_type(statuses) = 'array'),
    transitions TEXT NOT NULL
        CHECK (json_valid(transitions) AND json_type(transitions) = 'array'),
    revision INTEGER NOT NULL CHECK (revision >= 0)
) STRICT;

CREATE TRIGGER project_workflow_statuses_insert
BEFORE INSERT ON project_workflow_rules
WHEN EXISTS (
    SELECT 1 FROM json_each(NEW.statuses)
    WHERE type <> 'text'
       OR value NOT IN ('backlog', 'in_progress', 'review', 'done')
)
BEGIN
    SELECT RAISE(ABORT, 'unsupported workflow status');
END;

CREATE TRIGGER project_workflow_transitions_insert
BEFORE INSERT ON project_workflow_rules
WHEN EXISTS (
    SELECT 1 FROM json_each(NEW.transitions) AS transition
    WHERE CASE
        WHEN transition.type <> 'object' THEN 1
        WHEN (SELECT count(*) FROM json_each(transition.value)) <> 2 THEN 1
        WHEN (SELECT count(*) FROM json_each(transition.value)
              WHERE key = 'from' AND type = 'text') <> 1 THEN 1
        WHEN (SELECT count(*) FROM json_each(transition.value)
              WHERE key = 'to' AND type = 'text') <> 1 THEN 1
        WHEN NOT EXISTS (
            SELECT 1 FROM json_each(NEW.statuses) AS status
            WHERE status.type = 'text'
              AND status.value = json_extract(transition.value, '$.from')
        ) THEN 1
        WHEN NOT EXISTS (
            SELECT 1 FROM json_each(NEW.statuses) AS status
            WHERE status.type = 'text'
              AND status.value = json_extract(transition.value, '$.to')
        ) THEN 1
        ELSE 0
    END
)
BEGIN
    SELECT RAISE(ABORT, 'invalid workflow transition');
END;

CREATE TRIGGER project_workflow_transitions_update
BEFORE UPDATE OF statuses, transitions ON project_workflow_rules
WHEN EXISTS (
    SELECT 1 FROM json_each(NEW.transitions) AS transition
    WHERE CASE
        WHEN transition.type <> 'object' THEN 1
        WHEN (SELECT count(*) FROM json_each(transition.value)) <> 2 THEN 1
        WHEN (SELECT count(*) FROM json_each(transition.value)
              WHERE key = 'from' AND type = 'text') <> 1 THEN 1
        WHEN (SELECT count(*) FROM json_each(transition.value)
              WHERE key = 'to' AND type = 'text') <> 1 THEN 1
        WHEN NOT EXISTS (
            SELECT 1 FROM json_each(NEW.statuses) AS status
            WHERE status.type = 'text'
              AND status.value = json_extract(transition.value, '$.from')
        ) THEN 1
        WHEN NOT EXISTS (
            SELECT 1 FROM json_each(NEW.statuses) AS status
            WHERE status.type = 'text'
              AND status.value = json_extract(transition.value, '$.to')
        ) THEN 1
        ELSE 0
    END
)
BEGIN
    SELECT RAISE(ABORT, 'invalid workflow transition');
END;

CREATE TRIGGER project_workflow_revision_update
BEFORE UPDATE OF statuses, transitions, revision ON project_workflow_rules
WHEN NEW.revision < OLD.revision
  OR ((NEW.statuses IS NOT OLD.statuses OR NEW.transitions IS NOT OLD.transitions)
      AND NEW.revision = OLD.revision)
BEGIN
    SELECT RAISE(ABORT, 'workflow rule change requires a newer revision');
END;

CREATE TRIGGER project_workflow_statuses_update
BEFORE UPDATE OF statuses ON project_workflow_rules
WHEN EXISTS (
    SELECT 1 FROM json_each(NEW.statuses)
    WHERE type <> 'text'
       OR value NOT IN ('backlog', 'in_progress', 'review', 'done')
)
BEGIN
    SELECT RAISE(ABORT, 'unsupported workflow status');
END;
