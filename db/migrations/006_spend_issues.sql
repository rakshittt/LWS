CREATE TABLE IF NOT EXISTS spend_issues (
    id uuid PRIMARY KEY,
    workspace_id text NOT NULL,
    project_id text NOT NULL,
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 160),
    created_by text NOT NULL,
    owner_subject text,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    resolved_at timestamptz,
    CHECK ((status = 'resolved') = (resolved_at IS NOT NULL)),
    UNIQUE (workspace_id, project_id, id),
    FOREIGN KEY (workspace_id, project_id) REFERENCES console_projects (workspace_id, id)
);

CREATE INDEX IF NOT EXISTS spend_issues_inbox
    ON spend_issues (workspace_id, project_id, updated_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS issue_evidence (
    issue_id uuid PRIMARY KEY REFERENCES spend_issues (id),
    kind text NOT NULL CHECK (kind IN ('spend_comparison', 'billing_gap')),
    captured_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    snapshot jsonb NOT NULL CHECK (jsonb_typeof(snapshot) = 'object')
);

CREATE TABLE IF NOT EXISTS issue_events (
    workspace_id text NOT NULL,
    project_id text NOT NULL,
    issue_id uuid NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    operation_id uuid NOT NULL,
    operation_sha256 text NOT NULL CHECK (operation_sha256 ~ '^[0-9a-f]{64}$'),
    actor text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('created', 'assigned', 'noted', 'resolved', 'reopened')),
    detail jsonb NOT NULL CHECK (jsonb_typeof(detail) = 'object'),
    happened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (issue_id, version),
    UNIQUE (workspace_id, project_id, actor, operation_id),
    FOREIGN KEY (workspace_id, project_id, issue_id) REFERENCES spend_issues (workspace_id, project_id, id)
);

CREATE TABLE IF NOT EXISTS issue_exports (
    id uuid PRIMARY KEY,
    workspace_id text NOT NULL,
    project_id text NOT NULL,
    issue_id uuid NOT NULL,
    version integer NOT NULL,
    actor text NOT NULL,
    exported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (workspace_id, project_id, issue_id) REFERENCES spend_issues (workspace_id, project_id, id),
    FOREIGN KEY (issue_id, version) REFERENCES issue_events (issue_id, version)
);
