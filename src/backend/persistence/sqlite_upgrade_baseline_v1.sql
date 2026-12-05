-- Explicit upgrade from the original baseline-schema-v1 only.
-- Run on a backed-up database with SQLite foreign keys enabled and no active
-- application writers. Unknown histories and malformed legacy outcomes fail
-- closed. This is never applied automatically at application startup.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;

CREATE TEMP TABLE _upgrade_guard (ok INTEGER NOT NULL CHECK (ok = 1)) STRICT;
INSERT INTO _upgrade_guard (ok)
SELECT CASE WHEN
    (SELECT count(*) FROM schema_migrations) = 2
    AND EXISTS (SELECT 1 FROM schema_migrations WHERE version = 'baseline-schema-v1'
        AND checksum = '5cd5f61f61086a23ebea819e4d649fba04540eeda18e5819f14613376ff90b58')
    AND EXISTS (SELECT 1 FROM schema_migrations WHERE version = 'baseline-workflow-v1'
        AND checksum = '63a77fad365130482dee02578456eb845ad478eab7bfcb7f73ce78629af39bbb')
    AND (SELECT count(*) FROM pragma_table_xinfo('product_owners')) = 3
    AND (SELECT count(*) FROM pragma_table_xinfo('work_activity_events')) = 10
    AND (SELECT count(*) FROM pragma_table_xinfo('operation_outcomes')) = 8
    AND NOT EXISTS (SELECT 1 FROM pragma_table_xinfo('operation_outcomes')
        WHERE name IN ('task_project_id', 'task_sprint_id', 'task_id'))
    AND NOT EXISTS (SELECT 1 FROM sqlite_schema WHERE name = 'work_activity_objects')
    THEN 1 ELSE 0 END;

-- Preserve each association while assigning its first independent identity
-- and initial association revision. Product/account identities are unchanged.
CREATE TEMP TABLE _upgrade_product_owners AS
    SELECT product_id, workspace_id, account_id FROM product_owners;
DROP TABLE product_owners;
CREATE TABLE product_owners (
    id TEXT PRIMARY KEY NOT NULL CHECK (length(id) > 0),
    product_id TEXT NOT NULL,
    workspace_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (product_id, workspace_id, account_id),
    FOREIGN KEY (workspace_id, product_id)
        REFERENCES products(workspace_id, id),
    FOREIGN KEY (workspace_id, account_id)
        REFERENCES workspace_memberships(workspace_id, account_id)
) STRICT;
INSERT INTO product_owners (id, product_id, workspace_id, account_id, revision)
SELECT lower(hex(randomblob(16))), product_id, workspace_id, account_id, 0
FROM _upgrade_product_owners;
DROP TABLE _upgrade_product_owners;

-- Seed every extant work identity before restoring existing activity.
CREATE TABLE work_activity_objects (
    object_type TEXT NOT NULL CHECK (object_type IN ('initiative', 'epic', 'story', 'task')),
    object_id TEXT NOT NULL CHECK (length(object_id) > 0),
    PRIMARY KEY (object_type, object_id)
) STRICT;
INSERT INTO work_activity_objects SELECT 'initiative', id FROM initiatives;
INSERT INTO work_activity_objects SELECT 'epic', id FROM epics;
INSERT INTO work_activity_objects SELECT 'story', id FROM stories;
INSERT INTO work_activity_objects SELECT 'task', id FROM tasks;

CREATE TRIGGER work_activity_initiative_identity_insert
AFTER INSERT ON initiatives BEGIN
    INSERT INTO work_activity_objects VALUES ('initiative', NEW.id);
END;

CREATE TRIGGER work_activity_epic_identity_insert
AFTER INSERT ON epics BEGIN
    INSERT INTO work_activity_objects VALUES ('epic', NEW.id);
END;

CREATE TRIGGER work_activity_story_identity_insert
AFTER INSERT ON stories BEGIN
    INSERT INTO work_activity_objects VALUES ('story', NEW.id);
END;

CREATE TRIGGER work_activity_task_identity_insert
AFTER INSERT ON tasks BEGIN
    INSERT INTO work_activity_objects VALUES ('task', NEW.id);
END;

CREATE TEMP TABLE _upgrade_work_activity_events AS
    SELECT id, initiative_id, epic_id, story_id, task_id, actor_id, action,
           before_values, after_values, recorded_at_utc FROM work_activity_events;
DROP TABLE work_activity_events;
CREATE TABLE work_activity_events (
    id TEXT PRIMARY KEY NOT NULL,
    initiative_id TEXT,
    epic_id TEXT,
    story_id TEXT,
    task_id TEXT,
    object_type TEXT GENERATED ALWAYS AS (
        CASE WHEN initiative_id IS NOT NULL THEN 'initiative'
             WHEN epic_id IS NOT NULL THEN 'epic'
             WHEN story_id IS NOT NULL THEN 'story'
             WHEN task_id IS NOT NULL THEN 'task' END
    ) STORED,
    object_id TEXT GENERATED ALWAYS AS (
        coalesce(initiative_id, epic_id, story_id, task_id)
    ) STORED,
    actor_id TEXT NOT NULL REFERENCES accounts(id),
    action TEXT NOT NULL,
    before_values TEXT CHECK (before_values IS NULL OR json_valid(before_values)),
    after_values TEXT CHECK (after_values IS NULL OR json_valid(after_values)),
    recorded_at_utc TEXT NOT NULL,
    CHECK (
        (initiative_id IS NOT NULL) + (epic_id IS NOT NULL)
        + (story_id IS NOT NULL) + (task_id IS NOT NULL) = 1
    ),
    FOREIGN KEY (object_type, object_id)
        REFERENCES work_activity_objects(object_type, object_id)
) STRICT;
INSERT INTO work_activity_events
    (id, initiative_id, epic_id, story_id, task_id, actor_id, action,
     before_values, after_values, recorded_at_utc)
SELECT id, initiative_id, epic_id, story_id, task_id, actor_id, action,
       before_values, after_values, recorded_at_utc FROM _upgrade_work_activity_events;
DROP TABLE _upgrade_work_activity_events;

-- Old rows did not retain the original scope. Preserve them with NULL scope;
-- even a receipt is not used to invent evidence for the original command.
CREATE TEMP TABLE _upgrade_operation_outcomes AS
    SELECT workspace_id, actor_id, operation_kind, operation_id, intent_digest,
           state, receipt, revision FROM operation_outcomes;
DROP TABLE operation_outcomes;
CREATE TABLE operation_outcomes (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    actor_id TEXT NOT NULL REFERENCES accounts(id),
    operation_kind TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    intent_digest TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('confirmed', 'rejected')),
    receipt TEXT CHECK (receipt IS NULL OR (json_valid(receipt) AND json_type(receipt) = 'object')),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    task_project_id TEXT,
    task_sprint_id TEXT,
    task_id TEXT,
    PRIMARY KEY (workspace_id, actor_id, operation_kind, operation_id),
    CHECK ((state = 'confirmed' AND receipt IS NOT NULL) OR
           (state = 'rejected' AND receipt IS NULL)),
    CHECK ((task_project_id IS NULL AND task_sprint_id IS NULL AND task_id IS NULL) OR
           (task_project_id IS NOT NULL AND length(task_project_id) > 0 AND
            task_sprint_id IS NOT NULL AND length(task_sprint_id) > 0 AND
            task_id IS NOT NULL AND length(task_id) > 0)),
    CHECK (
        length(intent_digest) = 71
        AND substr(intent_digest, 1, 7) = 'sha256='
        AND substr(intent_digest, 8) NOT GLOB '*[^0-9a-f]*'
    )
) STRICT;
INSERT INTO operation_outcomes
    (workspace_id, actor_id, operation_kind, operation_id, intent_digest,
     state, receipt, revision, task_project_id, task_sprint_id, task_id)
SELECT workspace_id, actor_id, operation_kind, operation_id, intent_digest,
       state, receipt, revision, NULL, NULL, NULL FROM _upgrade_operation_outcomes;
DROP TABLE _upgrade_operation_outcomes;

-- Upgrade workflow validation from the original baseline as well. Validate
-- every existing rule without altering its revision or silently changing data.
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

UPDATE project_workflow_rules SET statuses = statuses;
UPDATE schema_migrations SET checksum = '0318a2f278c450c0a7fd1ddb6ae7312a17933b965f4374abf531107068d2544c'
WHERE version = 'baseline-workflow-v1';

UPDATE schema_migrations SET checksum = 'd39d3307e270eccce4e49b20c9822cd516570d0b80a55d39f63a062034626ff9'
WHERE version = 'baseline-schema-v1';
DROP TABLE _upgrade_guard;
COMMIT;
