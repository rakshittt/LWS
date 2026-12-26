CREATE TABLE IF NOT EXISTS correction_policy (
    workspace_id text PRIMARY KEY REFERENCES console_workspaces(id),
    independent boolean NOT NULL DEFAULT false,
    pending_disable_by text,
    version bigint NOT NULL DEFAULT 1,
    CHECK (independent OR pending_disable_by IS NULL)
);

CREATE TABLE IF NOT EXISTS corrections (
    id uuid PRIMARY KEY,
    workspace_id text NOT NULL,
    project_id text NOT NULL,
    issue_id uuid NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK (status IN ('queued','ready','pending','published','rejected','stale','failed')),
    version bigint NOT NULL DEFAULT 1,
    independent boolean NOT NULL,
    provider text NOT NULL,
    scope_id text NOT NULL,
    start_day date NOT NULL,
    end_day date NOT NULL,
    model text NOT NULL,
    tier text NOT NULL,
    component text NOT NULL,
    long_context boolean NOT NULL,
    rate_usd_per_million text NOT NULL,
    reason text NOT NULL,
    rate_source text NOT NULL,
    calculator text NOT NULL,
    preview_digest text,
    reversal_of uuid REFERENCES corrections(id),
    FOREIGN KEY (workspace_id,project_id,issue_id) REFERENCES spend_issues(workspace_id,project_id,id),
    CHECK (end_day-start_day BETWEEN 0 AND 30)
);
CREATE INDEX IF NOT EXISTS correction_inbox ON corrections (project_id, issue_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS one_reversal ON corrections(reversal_of)
    WHERE reversal_of IS NOT NULL AND status NOT IN ('stale','failed','rejected');

CREATE TABLE IF NOT EXISTS correction_days (
    correction_id uuid REFERENCES corrections(id),
    day_utc date NOT NULL,
    comparison_id bigint NOT NULL REFERENCES ledger_comparisons(id),
    selection_id bigint NOT NULL,
    published_revision bigint REFERENCES ledger_revisions(id),
    PRIMARY KEY(correction_id,day_utc)
);

CREATE TABLE IF NOT EXISTS correction_books (
    correction_id uuid NOT NULL REFERENCES corrections(id),
    version text NOT NULL,
    sha256 text NOT NULL,
    yaml_body text NOT NULL,
    effective_from timestamptz NOT NULL,
    PRIMARY KEY(correction_id,version)
);

CREATE TABLE IF NOT EXISTS correction_changes (
    correction_id uuid NOT NULL,
    day_utc date NOT NULL,
    attempt_id text NOT NULL,
    before_pico bigint,
    after_pico bigint,
    before_evidence jsonb,
    after_evidence jsonb,
    old_version text NOT NULL,
    old_sha text NOT NULL,
    new_version text,
    new_sha text,
    outcome text NOT NULL CHECK (outcome IN ('changed','unchanged','unresolved')),
    PRIMARY KEY(correction_id,day_utc,attempt_id),
    FOREIGN KEY(correction_id,day_utc) REFERENCES correction_days(correction_id,day_utc),
    FOREIGN KEY(day_utc,attempt_id) REFERENCES requests(start_day_utc,attempt_id)
);

CREATE TABLE IF NOT EXISTS finance_events (
    workspace_id text NOT NULL REFERENCES console_workspaces(id),
    project_id text REFERENCES console_projects(id),
    correction_id uuid REFERENCES corrections(id),
    actor text NOT NULL,
    operation_id uuid NOT NULL,
    request_hash text NOT NULL,
    action text NOT NULL,
    detail jsonb NOT NULL,
    happened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(workspace_id,actor,operation_id)
);
CREATE INDEX IF NOT EXISTS finance_history ON finance_events (workspace_id,correction_id,happened_at);
