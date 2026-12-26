-- Operators assign each hosted invitation to an existing project and role.
CREATE TABLE IF NOT EXISTS pilot_invitations (
    code_sha256 text PRIMARY KEY CHECK (code_sha256 ~ '^[a-f0-9]{64}$'),
    email text NOT NULL UNIQUE,
    workspace_id text NOT NULL,
    project_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('admin', 'investigator', 'viewer')),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '48 hours',
    redeemed_at timestamptz,
    FOREIGN KEY (workspace_id, project_id) REFERENCES console_projects(workspace_id, id)
);
