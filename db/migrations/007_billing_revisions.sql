ALTER TABLE reconciliation_runs
    ADD COLUMN IF NOT EXISTS project_id text REFERENCES console_projects (id);

CREATE TABLE IF NOT EXISTS provider_daily_cost_revisions (
    provider text NOT NULL,
    scope_id text NOT NULL,
    day_utc date NOT NULL,
    run_id bigint NOT NULL,
    project_id text REFERENCES console_projects (id),
    fetched_at timestamptz NOT NULL,
    data_refreshed_at timestamptz,
    currency text NOT NULL CHECK (currency = 'USD'),
    cost_basis text NOT NULL CHECK (cost_basis IN ('project_cost', 'messages_post_discount_pre_credit')),
    amount_usd numeric,
    list_amount_usd numeric,
    provider_requests bigint CHECK (provider_requests >= 0),
    PRIMARY KEY (provider, scope_id, day_utc, run_id),
    FOREIGN KEY (provider, scope_id, run_id) REFERENCES reconciliation_runs (provider, scope_id, id),
    CHECK (amount_usd IS NOT NULL OR (list_amount_usd IS NULL AND provider_requests IS NULL))
);

CREATE TABLE IF NOT EXISTS daily_ledger_comparison_revisions (
    provider text NOT NULL,
    scope_id text NOT NULL,
    day_utc date NOT NULL,
    run_id bigint NOT NULL,
    project_id text REFERENCES console_projects (id),
    status text NOT NULL CHECK (status IN (
        'provider_missing', 'provisional', 'ledger_missing', 'ledger_unpriced', 'provider_adjustment',
        'zero_baseline_mismatch', 'over_threshold', 'within_threshold'
    )),
    ledger_usd numeric,
    difference_usd numeric,
    gap_ratio numeric,
    ledger_unattributed_usd numeric,
    attempts_by_cost_status jsonb NOT NULL,
    cross_midnight_attempts bigint NOT NULL,
    PRIMARY KEY (provider, scope_id, day_utc, run_id),
    FOREIGN KEY (provider, scope_id, day_utc, run_id)
        REFERENCES provider_daily_cost_revisions (provider, scope_id, day_utc, run_id)
);

-- Older imports only retained the current provider total. Copy the evidence still available.
INSERT INTO provider_daily_cost_revisions (
    provider, scope_id, day_utc, run_id, project_id, fetched_at, data_refreshed_at,
    currency, cost_basis, amount_usd, list_amount_usd
)
SELECT d.provider, d.scope_id, d.day_utc, d.run_id, b.project_id, d.fetched_at, d.data_refreshed_at,
       d.currency, d.cost_basis, d.amount_usd, d.list_amount_usd
FROM provider_daily_costs d LEFT JOIN console_billing_scopes b USING (provider, scope_id)
ON CONFLICT DO NOTHING;

INSERT INTO daily_ledger_comparison_revisions (
    provider, scope_id, day_utc, run_id, project_id, status, ledger_usd, difference_usd, gap_ratio,
    attempts_by_cost_status, cross_midnight_attempts
)
SELECT c.provider, c.scope_id, c.day_utc, c.run_id, c.project_id, c.status, c.ledger_usd, c.difference_usd, c.gap_ratio,
       c.attempts_by_cost_status, c.cross_midnight_attempts
FROM daily_ledger_comparisons c
JOIN provider_daily_cost_revisions r USING (provider, scope_id, day_utc, run_id)
ON CONFLICT DO NOTHING;
