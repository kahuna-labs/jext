-- Explicit upgrade from the preceding checked schema. Stop writers and back up first.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;
CREATE TEMP TABLE _working_day_upgrade_guard (ok INTEGER NOT NULL CHECK (ok = 1)) STRICT;
INSERT INTO _working_day_upgrade_guard (ok)
SELECT CASE WHEN
    (SELECT count(*) FROM schema_migrations) = 2
    AND EXISTS (SELECT 1 FROM schema_migrations WHERE version = 'baseline-schema-v1' AND checksum = '17ed5329553c3b32a63e09f92ff0bd359ae890f336695ed8822cf420c2c34494')
    AND EXISTS (SELECT 1 FROM schema_migrations WHERE version = 'baseline-workflow-v1' AND checksum = '0318a2f278c450c0a7fd1ddb6ae7312a17933b965f4374abf531107068d2544c')
    AND NOT EXISTS (SELECT 1 FROM sqlite_schema WHERE name = 'workspace_working_day_weights')
    THEN 1 ELSE 0 END;
CREATE TABLE workspace_working_day_weights (
    workspace_id TEXT PRIMARY KEY NOT NULL REFERENCES workspaces(id),
    monday INTEGER NOT NULL CHECK (monday >= 0),
    tuesday INTEGER NOT NULL CHECK (tuesday >= 0),
    wednesday INTEGER NOT NULL CHECK (wednesday >= 0),
    thursday INTEGER NOT NULL CHECK (thursday >= 0),
    friday INTEGER NOT NULL CHECK (friday >= 0),
    saturday INTEGER NOT NULL CHECK (saturday >= 0),
    sunday INTEGER NOT NULL CHECK (sunday >= 0),
    CHECK (monday + tuesday + wednesday + thursday + friday + saturday + sunday > 0)
) STRICT;
UPDATE schema_migrations SET checksum = '6f598168f0e4fc38b5916346bfac234c376d8014502ccb999d64fc8d7fa7f22f' WHERE version = 'baseline-schema-v1';
DROP TABLE _working_day_upgrade_guard;
COMMIT;
