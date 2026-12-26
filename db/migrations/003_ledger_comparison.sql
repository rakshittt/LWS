CREATE TABLE IF NOT EXISTS reconciliation_ledger_scopes (
    provider text NOT NULL CHECK (provider IN ('openai', 'anthropic')),
    scope_id text NOT NULL,
    provider_account text NOT NULL,
    effective_from_utc date NOT NULL,
    PRIMARY KEY (provider, scope_id),
    UNIQUE (provider, provider_account)
);

CREATE TABLE IF NOT EXISTS daily_ledger_comparisons (
    provider text NOT NULL,
    scope_id text NOT NULL,
    day_utc date NOT NULL,
    run_id bigint NOT NULL,
    status text NOT NULL CHECK (status IN (
        'provider_missing', 'provisional', 'ledger_missing', 'ledger_unpriced',
        'provider_adjustment', 'zero_baseline_mismatch', 'over_threshold', 'within_threshold'
    )),
    ledger_usd numeric,
    difference_usd numeric,
    gap_ratio numeric,
    attempts_by_cost_status jsonb NOT NULL,
    cross_midnight_attempts bigint NOT NULL,
    PRIMARY KEY (provider, scope_id, day_utc),
    FOREIGN KEY (provider, scope_id, day_utc) REFERENCES provider_daily_costs (provider, scope_id, day_utc),
    FOREIGN KEY (provider, scope_id, run_id) REFERENCES reconciliation_runs (provider, scope_id, id)
);
