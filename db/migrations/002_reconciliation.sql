CREATE TABLE IF NOT EXISTS reconciliation_runs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL CHECK (provider IN ('openai', 'anthropic')),
    scope_id text NOT NULL,
    start_day_utc date NOT NULL,
    end_day_utc date NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'succeeded', 'failed')),
    error_code text,
    CHECK (end_day_utc > start_day_utc),
    CHECK ((status = 'running') = (finished_at IS NULL)),
    CHECK ((status = 'failed') = (error_code IS NOT NULL)),
    UNIQUE (provider, scope_id, id)
);

CREATE INDEX IF NOT EXISTS reconciliation_runs_scope
    ON reconciliation_runs (provider, scope_id, id DESC);

CREATE TABLE IF NOT EXISTS provider_daily_costs (
    provider text NOT NULL,
    scope_id text NOT NULL,
    day_utc date NOT NULL,
    run_id bigint NOT NULL,
    fetched_at timestamptz NOT NULL,
    data_refreshed_at timestamptz,
    currency text NOT NULL CHECK (currency = 'USD'),
    cost_basis text NOT NULL CHECK (cost_basis IN ('project_cost', 'messages_post_discount_pre_credit')),
    amount_usd numeric,
    list_amount_usd numeric,
    PRIMARY KEY (provider, scope_id, day_utc),
    FOREIGN KEY (provider, scope_id, run_id) REFERENCES reconciliation_runs (provider, scope_id, id),
    CHECK (amount_usd IS NOT NULL OR list_amount_usd IS NULL)
);
