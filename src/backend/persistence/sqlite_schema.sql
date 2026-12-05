PRAGMA foreign_keys = ON;

BEGIN;

CREATE TABLE schema_migrations (
    version TEXT PRIMARY KEY NOT NULL,
    checksum TEXT NOT NULL
) STRICT;

CREATE TABLE accounts (
    id TEXT PRIMARY KEY NOT NULL,
    username TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    active INTEGER NOT NULL CHECK (active IN (0, 1)),
    revision INTEGER NOT NULL CHECK (revision >= 0)
) STRICT;

CREATE TABLE workspaces (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    standard_week_hours REAL NOT NULL CHECK (standard_week_hours >= 0),
    revision INTEGER NOT NULL CHECK (revision >= 0)
) STRICT;

-- A missing row means the workspace has not established a daily distribution.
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

CREATE TABLE workspace_memberships (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    account_id TEXT NOT NULL REFERENCES accounts(id),
    active INTEGER NOT NULL CHECK (active IN (0, 1)),
    weekly_available_hours REAL
        CHECK (weekly_available_hours IS NULL OR weekly_available_hours >= 0),
    PRIMARY KEY (workspace_id, account_id)
) STRICT;

CREATE TABLE account_sessions (
    id TEXT PRIMARY KEY NOT NULL,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    originating_attempt_id TEXT NOT NULL,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at_utc TEXT NOT NULL,
    revoked INTEGER NOT NULL CHECK (revoked IN (0, 1))
) STRICT;

CREATE TABLE account_mfa_credentials (
    account_id TEXT PRIMARY KEY NOT NULL REFERENCES accounts(id),
    totp_secret BLOB NOT NULL
) STRICT;

CREATE TABLE authentication_rate_limits (
    bucket_key TEXT PRIMARY KEY NOT NULL,
    window_start_utc TEXT NOT NULL,
    attempt_count INTEGER NOT NULL CHECK (attempt_count >= 0)
) STRICT;

CREATE TABLE authentication_challenges (
    id TEXT PRIMARY KEY NOT NULL,
    account_id TEXT NOT NULL REFERENCES accounts(id),
    expires_at_utc TEXT NOT NULL,
    consumed INTEGER NOT NULL CHECK (consumed IN (0, 1))
) STRICT;

CREATE TABLE products (
    id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    name TEXT NOT NULL,
    goal TEXT NOT NULL,
    summary TEXT NOT NULL,
    archived INTEGER NOT NULL CHECK (archived IN (0, 1)),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (workspace_id, id)
) STRICT;

CREATE TABLE teams (
    id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    name TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (workspace_id, id)
) STRICT;

CREATE TABLE team_memberships (
    workspace_id TEXT NOT NULL,
    team_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    PRIMARY KEY (team_id, account_id),
    FOREIGN KEY (workspace_id, team_id)
        REFERENCES teams(workspace_id, id),
    FOREIGN KEY (workspace_id, account_id)
        REFERENCES workspace_memberships(workspace_id, account_id)
) STRICT;

CREATE TABLE projects (
    id TEXT PRIMARY KEY NOT NULL
        REFERENCES project_team_associations(project_id)
        DEFERRABLE INITIALLY DEFERRED,
    workspace_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    project_key TEXT NOT NULL,
    name TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (workspace_id, id),
    UNIQUE (workspace_id, project_key),
    UNIQUE (product_id, id),
    FOREIGN KEY (workspace_id, product_id)
        REFERENCES products(workspace_id, id)
) STRICT;

CREATE TABLE project_team_associations (
    project_id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    team_id TEXT NOT NULL,
    FOREIGN KEY (workspace_id, project_id)
        REFERENCES projects(workspace_id, id)
        ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    FOREIGN KEY (workspace_id, team_id)
        REFERENCES teams(workspace_id, id)
) STRICT;

CREATE TABLE roles (
    id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    name TEXT NOT NULL,
    business_role TEXT,
    scope_kind TEXT NOT NULL
        CHECK (scope_kind IN ('workspace', 'project', 'team', 'item')),
    scope_id TEXT NOT NULL,
    capability_ids TEXT NOT NULL
        CHECK (json_valid(capability_ids) AND json_type(capability_ids) = 'array'),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (workspace_id, id)
) STRICT;

CREATE TABLE security_groups (
    id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    UNIQUE (workspace_id, id)
) STRICT;

CREATE TABLE security_group_memberships (
    workspace_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    PRIMARY KEY (group_id, account_id),
    FOREIGN KEY (workspace_id, group_id)
        REFERENCES security_groups(workspace_id, id),
    FOREIGN KEY (workspace_id, account_id)
        REFERENCES workspace_memberships(workspace_id, account_id)
) STRICT;

CREATE TABLE role_bindings (
    workspace_id TEXT NOT NULL,
    role_id TEXT NOT NULL,
    principal_kind TEXT NOT NULL
        CHECK (principal_kind IN ('account', 'security_group')),
    principal_id TEXT NOT NULL,
    scope_kind TEXT NOT NULL
        CHECK (scope_kind IN ('workspace', 'project', 'team', 'item')),
    scope_id TEXT NOT NULL,
    PRIMARY KEY (
        workspace_id, role_id, principal_kind, principal_id, scope_kind, scope_id
    ),
    FOREIGN KEY (workspace_id, role_id)
        REFERENCES roles(workspace_id, id)
) STRICT;

CREATE TRIGGER role_bindings_principal_insert
BEFORE INSERT ON role_bindings
WHEN (
    NEW.principal_kind = 'account'
    AND NOT EXISTS (
        SELECT 1 FROM workspace_memberships
        WHERE workspace_id = NEW.workspace_id AND account_id = NEW.principal_id
    )
) OR (
    NEW.principal_kind = 'security_group'
    AND NOT EXISTS (
        SELECT 1 FROM security_groups
        WHERE workspace_id = NEW.workspace_id AND id = NEW.principal_id
    )
)
BEGIN
    SELECT RAISE(ABORT, 'invalid role-binding principal');
END;

CREATE TRIGGER role_bindings_principal_update
BEFORE UPDATE ON role_bindings
WHEN (
    NEW.principal_kind = 'account'
    AND NOT EXISTS (
        SELECT 1 FROM workspace_memberships
        WHERE workspace_id = NEW.workspace_id AND account_id = NEW.principal_id
    )
) OR (
    NEW.principal_kind = 'security_group'
    AND NOT EXISTS (
        SELECT 1 FROM security_groups
        WHERE workspace_id = NEW.workspace_id AND id = NEW.principal_id
    )
)
BEGIN
    SELECT RAISE(ABORT, 'invalid role-binding principal');
END;

CREATE TRIGGER role_bindings_single_role_insert
AFTER INSERT ON role_bindings
WHEN EXISTS (
    SELECT 1 FROM (
        SELECT workspace_id, principal_id AS account_id, role_id
        FROM role_bindings WHERE principal_kind = 'account'
        UNION ALL
        SELECT b.workspace_id, m.account_id, b.role_id
        FROM role_bindings AS b
        JOIN security_group_memberships AS m
          ON m.workspace_id = b.workspace_id AND m.group_id = b.principal_id
        WHERE b.principal_kind = 'security_group'
    ) AS effective_roles
    GROUP BY workspace_id, account_id
    HAVING COUNT(DISTINCT role_id) > 1
)
BEGIN
    SELECT RAISE(ABORT, 'conflicting effective workspace roles');
END;

CREATE TRIGGER role_bindings_single_role_update
AFTER UPDATE ON role_bindings
WHEN EXISTS (
    SELECT 1 FROM (
        SELECT workspace_id, principal_id AS account_id, role_id
        FROM role_bindings WHERE principal_kind = 'account'
        UNION ALL
        SELECT b.workspace_id, m.account_id, b.role_id
        FROM role_bindings AS b
        JOIN security_group_memberships AS m
          ON m.workspace_id = b.workspace_id AND m.group_id = b.principal_id
        WHERE b.principal_kind = 'security_group'
    ) AS effective_roles
    GROUP BY workspace_id, account_id
    HAVING COUNT(DISTINCT role_id) > 1
)
BEGIN
    SELECT RAISE(ABORT, 'conflicting effective workspace roles');
END;

CREATE TRIGGER security_group_memberships_single_role_insert
AFTER INSERT ON security_group_memberships
WHEN EXISTS (
    SELECT 1 FROM (
        SELECT workspace_id, principal_id AS account_id, role_id
        FROM role_bindings WHERE principal_kind = 'account'
        UNION ALL
        SELECT b.workspace_id, m.account_id, b.role_id
        FROM role_bindings AS b
        JOIN security_group_memberships AS m
          ON m.workspace_id = b.workspace_id AND m.group_id = b.principal_id
        WHERE b.principal_kind = 'security_group'
    ) AS effective_roles
    GROUP BY workspace_id, account_id
    HAVING COUNT(DISTINCT role_id) > 1
)
BEGIN
    SELECT RAISE(ABORT, 'conflicting effective workspace roles');
END;

CREATE TRIGGER security_group_memberships_single_role_update
AFTER UPDATE ON security_group_memberships
WHEN EXISTS (
    SELECT 1 FROM (
        SELECT workspace_id, principal_id AS account_id, role_id
        FROM role_bindings WHERE principal_kind = 'account'
        UNION ALL
        SELECT b.workspace_id, m.account_id, b.role_id
        FROM role_bindings AS b
        JOIN security_group_memberships AS m
          ON m.workspace_id = b.workspace_id AND m.group_id = b.principal_id
        WHERE b.principal_kind = 'security_group'
    ) AS effective_roles
    GROUP BY workspace_id, account_id
    HAVING COUNT(DISTINCT role_id) > 1
)
BEGIN
    SELECT RAISE(ABORT, 'conflicting effective workspace roles');
END;

CREATE TRIGGER security_groups_bound_delete
BEFORE DELETE ON security_groups
WHEN EXISTS (
    SELECT 1 FROM role_bindings
    WHERE workspace_id = OLD.workspace_id
      AND principal_kind = 'security_group'
      AND principal_id = OLD.id
)
BEGIN
    SELECT RAISE(ABORT, 'security group has role bindings');
END;

CREATE TRIGGER workspace_memberships_bound_delete
BEFORE DELETE ON workspace_memberships
WHEN EXISTS (
    SELECT 1 FROM role_bindings
    WHERE workspace_id = OLD.workspace_id
      AND principal_kind = 'account'
      AND principal_id = OLD.account_id
)
BEGIN
    SELECT RAISE(ABORT, 'workspace member has role bindings');
END;

CREATE TABLE security_policies (
    id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    scope_kind TEXT NOT NULL
        CHECK (scope_kind IN ('workspace', 'project', 'team', 'item')),
    scope_id TEXT NOT NULL,
    settings TEXT NOT NULL CHECK (json_valid(settings) AND json_type(settings) = 'object'),
    revision INTEGER NOT NULL CHECK (revision >= 0)
) STRICT;

CREATE TABLE security_impact_reviews (
    id TEXT PRIMARY KEY NOT NULL,
    actor_id TEXT NOT NULL REFERENCES accounts(id),
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    intent TEXT NOT NULL CHECK (json_valid(intent) AND json_type(intent) = 'object'),
    basis TEXT NOT NULL CHECK (json_valid(basis) AND json_type(basis) = 'object'),
    projection TEXT NOT NULL CHECK (json_valid(projection) AND json_type(projection) = 'object'),
    valid_until_utc TEXT NOT NULL
) STRICT;

CREATE TABLE security_audit_events (
    id TEXT PRIMARY KEY NOT NULL,
    actor_id TEXT NOT NULL REFERENCES accounts(id),
    action TEXT NOT NULL,
    resource TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (json_valid(scope) AND json_type(scope) = 'object'),
    result TEXT NOT NULL,
    changed_values TEXT NOT NULL
        CHECK (json_valid(changed_values) AND json_type(changed_values) = 'object'),
    reason TEXT,
    recorded_at_utc TEXT NOT NULL
) STRICT;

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

CREATE TABLE initiatives (
    id TEXT PRIMARY KEY NOT NULL,
    product_id TEXT NOT NULL REFERENCES products(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    notes TEXT NOT NULL,
    rank ANY CHECK (rank IS NULL OR typeof(rank) IN ('text', 'integer', 'real')),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (product_id, id)
) STRICT;

CREATE TABLE epics (
    id TEXT PRIMARY KEY NOT NULL,
    product_id TEXT NOT NULL,
    initiative_id TEXT NOT NULL,
    default_project_id TEXT,
    work_key TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    business_value TEXT NOT NULL,
    horizon TEXT NOT NULL CHECK (horizon IN ('now', 'next', 'later', 'done')),
    rank ANY CHECK (rank IS NULL OR typeof(rank) IN ('text', 'integer', 'real')),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (product_id, id),
    FOREIGN KEY (product_id, initiative_id)
        REFERENCES initiatives(product_id, id),
    FOREIGN KEY (product_id, default_project_id)
        REFERENCES projects(product_id, id)
) STRICT;

CREATE TABLE personas (
    id TEXT PRIMARY KEY NOT NULL,
    product_id TEXT NOT NULL REFERENCES products(id),
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    attributes TEXT NOT NULL
        CHECK (json_valid(attributes) AND json_type(attributes) = 'object'),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (product_id, id)
) STRICT;

CREATE TABLE stories (
    id TEXT PRIMARY KEY NOT NULL,
    product_id TEXT NOT NULL,
    epic_id TEXT NOT NULL,
    default_project_id TEXT,
    persona_id TEXT,
    work_key TEXT NOT NULL,
    title TEXT NOT NULL,
    narrative TEXT NOT NULL,
    description TEXT NOT NULL,
    acceptance_criteria TEXT NOT NULL,
    horizon TEXT NOT NULL CHECK (horizon IN ('now', 'next', 'later', 'done')),
    rank ANY CHECK (rank IS NULL OR typeof(rank) IN ('text', 'integer', 'real')),
    product_complete INTEGER NOT NULL CHECK (product_complete IN (0, 1)),
    provisional_points REAL
        CHECK (provisional_points IS NULL OR provisional_points >= 0),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    FOREIGN KEY (product_id, epic_id) REFERENCES epics(product_id, id),
    FOREIGN KEY (product_id, default_project_id) REFERENCES projects(product_id, id),
    FOREIGN KEY (product_id, persona_id) REFERENCES personas(product_id, id)
) STRICT;

CREATE TABLE tasks (
    id TEXT PRIMARY KEY NOT NULL,
    story_id TEXT NOT NULL REFERENCES stories(id),
    work_key TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    completion_criteria TEXT NOT NULL,
    story_points REAL CHECK (story_points IS NULL OR story_points >= 0),
    workflow_status TEXT NOT NULL
        CHECK (workflow_status IN ('backlog', 'in_progress', 'review', 'done')),
    completion_percentage REAL NOT NULL
        CHECK (completion_percentage >= 0 AND completion_percentage <= 100),
    completed INTEGER NOT NULL CHECK (completed IN (0, 1)),
    owner_id TEXT REFERENCES accounts(id),
    blocked INTEGER NOT NULL CHECK (blocked IN (0, 1)),
    reassignment_pending INTEGER NOT NULL CHECK (reassignment_pending IN (0, 1)),
    reassignment_original_owner_id TEXT REFERENCES accounts(id),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    UNIQUE (id, story_id),
    CHECK (
        (workflow_status = 'done' AND completion_percentage = 100 AND completed = 1)
        OR
        (workflow_status <> 'done' AND completion_percentage < 100 AND completed = 0)
    ),
    CHECK (
        (reassignment_pending = 1 AND owner_id IS NOT NULL
            AND reassignment_original_owner_id IS NOT NULL)
        OR
        (reassignment_pending = 0 AND reassignment_original_owner_id IS NULL)
    )
) STRICT;

CREATE TABLE sprints (
    id TEXT PRIMARY KEY NOT NULL
        REFERENCES sprint_teams(sprint_id)
        DEFERRABLE INITIALLY DEFERRED,
    workspace_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL,
    goal TEXT NOT NULL,
    start_date TEXT NOT NULL CHECK (date(start_date, '+0 days') IS start_date),
    end_date TEXT NOT NULL CHECK (date(end_date, '+0 days') IS end_date),
    story_point_capacity REAL NOT NULL DEFAULT 30 CHECK (story_point_capacity >= 0),
    state TEXT NOT NULL CHECK (state IN ('draft', 'planned', 'active', 'completed', 'cancelled')),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    CHECK (start_date <= end_date),
    FOREIGN KEY (workspace_id, project_id) REFERENCES projects(workspace_id, id)
) STRICT;

CREATE TABLE sprint_teams (
    sprint_id TEXT PRIMARY KEY NOT NULL
        REFERENCES sprints(id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
    team_id TEXT NOT NULL REFERENCES teams(id)
) STRICT;

CREATE TRIGGER sprints_legal_transition
BEFORE UPDATE OF state ON sprints
WHEN NEW.state <> OLD.state AND NOT (
    (OLD.state = 'draft' AND NEW.state IN ('planned', 'cancelled'))
    OR (OLD.state = 'planned' AND NEW.state IN ('active', 'cancelled'))
    OR (OLD.state = 'active' AND NEW.state IN ('completed', 'cancelled'))
)
BEGIN
    SELECT RAISE(ABORT, 'illegal sprint transition');
END;

CREATE TABLE story_proposals (
    story_id TEXT PRIMARY KEY NOT NULL REFERENCES stories(id),
    id TEXT NOT NULL UNIQUE,
    sprint_id TEXT NOT NULL REFERENCES sprints(id),
    proposed_by TEXT NOT NULL REFERENCES accounts(id),
    proposed_at_utc TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 0)
) STRICT;

CREATE TABLE sprint_stories (
    sprint_id TEXT NOT NULL REFERENCES sprints(id),
    story_id TEXT NOT NULL REFERENCES stories(id),
    admitted_at_utc TEXT NOT NULL,
    removed_at_utc TEXT,
    revision INTEGER NOT NULL CHECK (revision >= 0),
    PRIMARY KEY (sprint_id, story_id)
) STRICT;

CREATE TABLE sprint_tasks (
    sprint_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    story_id TEXT NOT NULL,
    admitted_at_utc TEXT NOT NULL,
    removed_at_utc TEXT,
    revision INTEGER NOT NULL CHECK (revision >= 0),
    PRIMARY KEY (sprint_id, task_id),
    FOREIGN KEY (sprint_id, story_id) REFERENCES sprint_stories(sprint_id, story_id),
    FOREIGN KEY (task_id, story_id) REFERENCES tasks(id, story_id)
) STRICT;

CREATE TABLE sprint_baselines (
    id TEXT PRIMARY KEY NOT NULL,
    sprint_id TEXT NOT NULL UNIQUE REFERENCES sprints(id),
    captured_at_utc TEXT NOT NULL
) STRICT;

CREATE TABLE sprint_baseline_tasks (
    baseline_id TEXT NOT NULL REFERENCES sprint_baselines(id),
    task_id TEXT NOT NULL REFERENCES tasks(id),
    story_points REAL NOT NULL CHECK (story_points >= 0),
    owner_id TEXT NOT NULL REFERENCES accounts(id),
    PRIMARY KEY (baseline_id, task_id)
) STRICT;

CREATE TABLE sprint_lifecycle_events (
    id TEXT PRIMARY KEY NOT NULL,
    sprint_id TEXT NOT NULL REFERENCES sprints(id),
    previous_state TEXT NOT NULL
        CHECK (previous_state IN ('draft', 'planned', 'active', 'completed', 'cancelled')),
    new_state TEXT NOT NULL
        CHECK (new_state IN ('draft', 'planned', 'active', 'completed', 'cancelled')),
    actor_id TEXT NOT NULL REFERENCES accounts(id),
    recorded_at_utc TEXT NOT NULL,
    CHECK (
        (previous_state = 'draft' AND new_state IN ('planned', 'cancelled'))
        OR (previous_state = 'planned' AND new_state IN ('active', 'cancelled'))
        OR (previous_state = 'active' AND new_state IN ('completed', 'cancelled'))
    )
) STRICT;

CREATE TABLE sprint_scope_events (
    id TEXT PRIMARY KEY NOT NULL,
    sprint_id TEXT NOT NULL REFERENCES sprints(id),
    event_kind TEXT NOT NULL,
    story_id TEXT REFERENCES stories(id),
    task_id TEXT REFERENCES tasks(id),
    previous_points REAL CHECK (previous_points IS NULL OR previous_points >= 0),
    new_points REAL CHECK (new_points IS NULL OR new_points >= 0),
    actor_id TEXT NOT NULL REFERENCES accounts(id),
    recorded_at_utc TEXT NOT NULL,
    CHECK (story_id IS NOT NULL OR task_id IS NOT NULL)
) STRICT;

CREATE TABLE task_execution_events (
    id TEXT PRIMARY KEY NOT NULL,
    sprint_id TEXT NOT NULL REFERENCES sprints(id),
    task_id TEXT NOT NULL REFERENCES tasks(id),
    previous_workflow_status TEXT
        CHECK (previous_workflow_status IS NULL OR
               previous_workflow_status IN ('backlog', 'in_progress', 'review', 'done')),
    new_workflow_status TEXT
        CHECK (new_workflow_status IS NULL OR
               new_workflow_status IN ('backlog', 'in_progress', 'review', 'done')),
    previous_percentage REAL
        CHECK (previous_percentage IS NULL OR previous_percentage BETWEEN 0 AND 100),
    new_percentage REAL
        CHECK (new_percentage IS NULL OR new_percentage BETWEEN 0 AND 100),
    previous_completed INTEGER
        CHECK (previous_completed IS NULL OR previous_completed IN (0, 1)),
    new_completed INTEGER
        CHECK (new_completed IS NULL OR new_completed IN (0, 1)),
    actor_id TEXT NOT NULL REFERENCES accounts(id),
    recorded_at_utc TEXT NOT NULL
) STRICT;

CREATE TRIGGER sprint_baselines_immutable_update
BEFORE UPDATE ON sprint_baselines
BEGIN
    SELECT RAISE(ABORT, 'immutable sprint baseline');
END;

CREATE TRIGGER sprint_baselines_immutable_delete
BEFORE DELETE ON sprint_baselines
BEGIN
    SELECT RAISE(ABORT, 'immutable sprint baseline');
END;

CREATE TRIGGER sprint_baseline_tasks_immutable_update
BEFORE UPDATE ON sprint_baseline_tasks
BEGIN
    SELECT RAISE(ABORT, 'immutable baseline task');
END;

CREATE TRIGGER sprint_baseline_tasks_immutable_delete
BEFORE DELETE ON sprint_baseline_tasks
BEGIN
    SELECT RAISE(ABORT, 'immutable baseline task');
END;

CREATE TRIGGER sprint_lifecycle_events_immutable_update
BEFORE UPDATE ON sprint_lifecycle_events
BEGIN
    SELECT RAISE(ABORT, 'immutable lifecycle event');
END;

CREATE TRIGGER sprint_lifecycle_events_immutable_delete
BEFORE DELETE ON sprint_lifecycle_events
BEGIN
    SELECT RAISE(ABORT, 'immutable lifecycle event');
END;

CREATE TRIGGER sprint_scope_events_immutable_update
BEFORE UPDATE ON sprint_scope_events
BEGIN
    SELECT RAISE(ABORT, 'immutable scope event');
END;

CREATE TRIGGER sprint_scope_events_immutable_delete
BEFORE DELETE ON sprint_scope_events
BEGIN
    SELECT RAISE(ABORT, 'immutable scope event');
END;

CREATE TRIGGER task_execution_events_immutable_update
BEFORE UPDATE ON task_execution_events
BEGIN
    SELECT RAISE(ABORT, 'immutable execution event');
END;

CREATE TRIGGER task_execution_events_immutable_delete
BEFORE DELETE ON task_execution_events
BEGIN
    SELECT RAISE(ABORT, 'immutable execution event');
END;

CREATE TABLE work_messages (
    id TEXT PRIMARY KEY NOT NULL,
    epic_id TEXT REFERENCES epics(id),
    task_id TEXT REFERENCES tasks(id),
    author_id TEXT NOT NULL REFERENCES accounts(id),
    body TEXT NOT NULL CHECK (length(trim(body)) > 0),
    flag TEXT CHECK (flag IS NULL OR flag IN ('blocker', 'reassignment', 'review')),
    created_at_utc TEXT NOT NULL,
    CHECK ((epic_id IS NOT NULL) <> (task_id IS NOT NULL)),
    CHECK (flag IS NULL OR task_id IS NOT NULL)
) STRICT;

CREATE TRIGGER work_messages_review_state_insert
BEFORE INSERT ON work_messages
WHEN NEW.flag = 'review' AND NOT EXISTS (
    SELECT 1 FROM tasks WHERE id = NEW.task_id AND workflow_status = 'review'
)
BEGIN
    SELECT RAISE(ABORT, 'review message requires a task in review');
END;

-- Work identities outlive their source so deletion and split activity can be
-- recorded without retaining the source row or discarding earlier history.
CREATE TABLE work_activity_objects (
    object_type TEXT NOT NULL CHECK (object_type IN ('initiative', 'epic', 'story', 'task')),
    object_id TEXT NOT NULL CHECK (length(object_id) > 0),
    PRIMARY KEY (object_type, object_id)
) STRICT;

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

CREATE TABLE team_project_allocation_defaults (
    team_id TEXT NOT NULL REFERENCES teams(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    percentage REAL NOT NULL CHECK (percentage BETWEEN 0 AND 100),
    valid_from TEXT NOT NULL CHECK (date(valid_from, '+0 days') IS valid_from),
    valid_to TEXT CHECK (valid_to IS NULL OR date(valid_to, '+0 days') IS valid_to),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    PRIMARY KEY (team_id, project_id, valid_from),
    CHECK (valid_to IS NULL OR valid_from <= valid_to)
) STRICT;

CREATE TRIGGER team_project_allocation_no_overlap_insert
BEFORE INSERT ON team_project_allocation_defaults
WHEN EXISTS (
    SELECT 1 FROM team_project_allocation_defaults AS a
    WHERE a.team_id = NEW.team_id
      AND a.project_id = NEW.project_id
      AND a.valid_from <= COALESCE(NEW.valid_to, '9999-12-31')
      AND NEW.valid_from <= COALESCE(a.valid_to, '9999-12-31')
)
BEGIN
    SELECT RAISE(ABORT, 'overlapping team project share');
END;

CREATE TRIGGER team_project_allocation_no_overlap_update
BEFORE UPDATE ON team_project_allocation_defaults
WHEN EXISTS (
    SELECT 1 FROM team_project_allocation_defaults AS a
    WHERE a.team_id = NEW.team_id
      AND a.project_id = NEW.project_id
      AND NOT (
          a.team_id = OLD.team_id AND a.project_id = OLD.project_id
          AND a.valid_from = OLD.valid_from
      )
      AND a.valid_from <= COALESCE(NEW.valid_to, '9999-12-31')
      AND NEW.valid_from <= COALESCE(a.valid_to, '9999-12-31')
)
BEGIN
    SELECT RAISE(ABORT, 'overlapping team project share');
END;

CREATE TABLE work_allocations (
    id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    start_date TEXT NOT NULL CHECK (date(start_date, '+0 days') IS start_date),
    end_date TEXT NOT NULL CHECK (date(end_date, '+0 days') IS end_date),
    weekly_rate_unit TEXT NOT NULL
        CHECK (weekly_rate_unit IN ('hours_per_week', 'percentage')),
    weekly_rate_value REAL NOT NULL CHECK (weekly_rate_value >= 0),
    epic_id TEXT REFERENCES epics(id),
    story_id TEXT REFERENCES stories(id),
    task_id TEXT REFERENCES tasks(id),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    FOREIGN KEY (workspace_id, account_id)
        REFERENCES workspace_memberships(workspace_id, account_id),
    FOREIGN KEY (workspace_id, project_id)
        REFERENCES projects(workspace_id, id),
    CHECK (start_date <= end_date),
    CHECK (strftime('%w', start_date) = '1' AND strftime('%w', end_date) = '0'),
    CHECK ((epic_id IS NOT NULL) + (story_id IS NOT NULL) + (task_id IS NOT NULL) <= 1)
) STRICT;

CREATE TRIGGER work_allocations_no_overlap_insert
BEFORE INSERT ON work_allocations
WHEN EXISTS (
    SELECT 1 FROM work_allocations AS a
    WHERE a.account_id = NEW.account_id AND a.project_id = NEW.project_id
      AND a.start_date <= NEW.end_date AND NEW.start_date <= a.end_date
)
BEGIN
    SELECT RAISE(ABORT, 'overlapping work allocation');
END;

CREATE TRIGGER work_allocations_no_overlap_update
BEFORE UPDATE ON work_allocations
WHEN EXISTS (
    SELECT 1 FROM work_allocations AS a
    WHERE a.id <> OLD.id
      AND a.account_id = NEW.account_id AND a.project_id = NEW.project_id
      AND a.start_date <= NEW.end_date AND NEW.start_date <= a.end_date
)
BEGIN
    SELECT RAISE(ABORT, 'overlapping work allocation');
END;

CREATE TABLE member_availability_periods (
    id TEXT PRIMARY KEY NOT NULL,
    workspace_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    start_date TEXT NOT NULL CHECK (date(start_date, '+0 days') IS start_date),
    end_date TEXT NOT NULL CHECK (date(end_date, '+0 days') IS end_date),
    availability_percentage REAL NOT NULL CHECK (availability_percentage BETWEEN 0 AND 100),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    FOREIGN KEY (workspace_id, account_id)
        REFERENCES workspace_memberships(workspace_id, account_id),
    CHECK (start_date <= end_date)
) STRICT;

CREATE TRIGGER member_availability_no_overlap_insert
BEFORE INSERT ON member_availability_periods
WHEN EXISTS (
    SELECT 1 FROM member_availability_periods AS p
    WHERE p.workspace_id = NEW.workspace_id AND p.account_id = NEW.account_id
      AND p.start_date <= NEW.end_date AND NEW.start_date <= p.end_date
)
BEGIN
    SELECT RAISE(ABORT, 'overlapping availability period');
END;

CREATE TRIGGER member_availability_no_overlap_update
BEFORE UPDATE ON member_availability_periods
WHEN EXISTS (
    SELECT 1 FROM member_availability_periods AS p
    WHERE p.id <> OLD.id
      AND p.workspace_id = NEW.workspace_id AND p.account_id = NEW.account_id
      AND p.start_date <= NEW.end_date AND NEW.start_date <= p.end_date
)
BEGIN
    SELECT RAISE(ABORT, 'overlapping availability period');
END;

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

CREATE TABLE workspace_invalidation_outbox (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    scope TEXT NOT NULL CHECK (json_valid(scope) AND json_type(scope) = 'object'),
    kind TEXT NOT NULL
) STRICT;

CREATE TABLE personal_workspace_arrangements (
    workspace_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    personal_context TEXT NOT NULL,
    collapsed_columns TEXT NOT NULL
        CHECK (json_valid(collapsed_columns) AND json_type(collapsed_columns) = 'array'),
    revision INTEGER NOT NULL CHECK (revision >= 0),
    PRIMARY KEY (workspace_id, account_id, personal_context),
    FOREIGN KEY (workspace_id, account_id)
        REFERENCES workspace_memberships(workspace_id, account_id)
) STRICT;

COMMIT;
