CREATE TABLE IF NOT EXISTS console_workspaces (
    id text PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE IF NOT EXISTS console_projects (
    id text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES console_workspaces (id),
    name text NOT NULL,
    UNIQUE (workspace_id, id)
);

CREATE TABLE IF NOT EXISTS console_memberships (
    workspace_id text NOT NULL REFERENCES console_workspaces (id),
    subject text NOT NULL,
    role text NOT NULL CHECK (role IN ('viewer', 'investigator', 'admin')),
    PRIMARY KEY (workspace_id, subject)
);

CREATE TABLE IF NOT EXISTS console_project_access (
    workspace_id text NOT NULL,
    subject text NOT NULL,
    project_id text NOT NULL,
    PRIMARY KEY (workspace_id, subject, project_id),
    FOREIGN KEY (workspace_id, subject) REFERENCES console_memberships (workspace_id, subject) ON DELETE CASCADE,
    FOREIGN KEY (workspace_id, project_id) REFERENCES console_projects (workspace_id, id)
);

CREATE TABLE IF NOT EXISTS console_billing_scopes (
    provider text NOT NULL CHECK (provider IN ('openai', 'anthropic')),
    scope_id text NOT NULL,
    project_id text NOT NULL REFERENCES console_projects (id),
    PRIMARY KEY (provider, scope_id)
);

ALTER TABLE daily_ledger_comparisons
    ADD COLUMN IF NOT EXISTS project_id text REFERENCES console_projects (id);

CREATE INDEX IF NOT EXISTS requests_console_page
    ON requests (project_id, start_day_utc DESC, started_at DESC, attempt_id DESC);
