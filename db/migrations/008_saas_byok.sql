-- Hosted BYOK SaaS: accounts, encrypted provider credentials, gateway API keys.

CREATE TABLE IF NOT EXISTS accounts (
    id text PRIMARY KEY,
    email text NOT NULL UNIQUE,
    password_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS account_workspaces (
    account_id text NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    workspace_id text NOT NULL REFERENCES console_workspaces (id) ON DELETE CASCADE,
    PRIMARY KEY (account_id, workspace_id)
);

CREATE TABLE IF NOT EXISTS provider_credentials (
    project_id text NOT NULL REFERENCES console_projects (id) ON DELETE CASCADE,
    provider text NOT NULL CHECK (provider IN ('openai', 'anthropic')),
    ciphertext bytea NOT NULL,
    provider_account text NOT NULL DEFAULT 'default',
    key_hint text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, provider)
);

CREATE TABLE IF NOT EXISTS gateway_api_keys (
    id text PRIMARY KEY,
    project_id text NOT NULL REFERENCES console_projects (id) ON DELETE CASCADE,
    sha256 text NOT NULL UNIQUE CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    prefix text NOT NULL,
    label text NOT NULL DEFAULT 'default',
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);

CREATE INDEX IF NOT EXISTS gateway_api_keys_project ON gateway_api_keys (project_id)
    WHERE revoked_at IS NULL;
