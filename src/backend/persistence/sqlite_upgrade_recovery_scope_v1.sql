-- Explicit upgrade from the immediately preceding checked schema snapshot.
-- Stop writers, back up the database and stop/roll back on any error.
-- Legacy outcomes retain NULL recovery_scope; no scope is inferred from receipts.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;
CREATE TEMP TABLE _recovery_scope_upgrade_guard (ok INTEGER NOT NULL CHECK (ok = 1)) STRICT;
INSERT INTO _recovery_scope_upgrade_guard (ok)
SELECT CASE WHEN
    (SELECT count(*) FROM schema_migrations) = 2
    AND EXISTS (SELECT 1 FROM schema_migrations WHERE version = 'baseline-schema-v1' AND checksum = 'd39d3307e270eccce4e49b20c9822cd516570d0b80a55d39f63a062034626ff9')
    AND EXISTS (SELECT 1 FROM schema_migrations WHERE version = 'baseline-workflow-v1' AND checksum = '0318a2f278c450c0a7fd1ddb6ae7312a17933b965f4374abf531107068d2544c')
    AND (SELECT count(*) FROM pragma_table_xinfo('operation_outcomes')) = 11
    AND NOT EXISTS (SELECT 1 FROM pragma_table_xinfo('operation_outcomes') WHERE name = 'recovery_scope')
    THEN 1 ELSE 0 END;
CREATE TEMP TABLE _old_operation_outcomes AS
    SELECT workspace_id, actor_id, operation_kind, operation_id, intent_digest,
           state, receipt, revision, task_project_id, task_sprint_id, task_id
    FROM operation_outcomes;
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
    recovery_scope TEXT CHECK (recovery_scope IS NULL OR
        (json_valid(recovery_scope) AND json_type(recovery_scope) = 'object')),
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
    (workspace_id, actor_id, operation_kind, operation_id, intent_digest, state, receipt,
     revision, task_project_id, task_sprint_id, task_id, recovery_scope)
SELECT workspace_id, actor_id, operation_kind, operation_id, intent_digest, state, receipt,
       revision, task_project_id, task_sprint_id, task_id, NULL
FROM _old_operation_outcomes;
DROP TABLE _old_operation_outcomes;
UPDATE schema_migrations SET checksum = '17ed5329553c3b32a63e09f92ff0bd359ae890f336695ed8822cf420c2c34494' WHERE version = 'baseline-schema-v1';
DROP TABLE _recovery_scope_upgrade_guard;
COMMIT;
