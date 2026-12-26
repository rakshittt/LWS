-- Existing rows lack provenance. Only new workers can label a run as API or CSV.
ALTER TABLE reconciliation_runs
    ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'unknown'
        CHECK (source IN ('unknown','api','csv')),
    ADD COLUMN IF NOT EXISTS generated_at timestamptz,
    ADD COLUMN IF NOT EXISTS import_fingerprint text,
    ADD COLUMN IF NOT EXISTS confirmed_by text;

CREATE UNIQUE INDEX IF NOT EXISTS billing_confirm_once
    ON reconciliation_runs (project_id, provider, scope_id, import_fingerprint)
    WHERE source = 'csv';

-- Each decision supersedes the previous one at the same UTC boundary.
-- A window ends at the next distinct boundary. No prior decision is overwritten.
CREATE TABLE IF NOT EXISTS billing_source_selections (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id text NOT NULL REFERENCES console_projects (id),
    provider text NOT NULL CHECK (provider IN ('openai','anthropic')),
    scope_id text NOT NULL,
    effective_from date NOT NULL,
    source text NOT NULL CHECK (source IN ('api','csv')),
    selected_by text NOT NULL,
    selected_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    previous_id bigint NOT NULL CHECK (previous_id >= 0),
    UNIQUE (project_id, provider, scope_id, previous_id)
);
CREATE INDEX IF NOT EXISTS billing_source_effective
    ON billing_source_selections (project_id, provider, scope_id, effective_from DESC, id DESC);

-- provider_daily_costs remains the API job's last successful result. File
-- revisions have their own head. Missing or older evidence cannot displace
-- a fresher file. Equal watermarks and generation times keep the first run.
CREATE OR REPLACE VIEW billing_csv_heads AS
SELECT DISTINCT ON (d.project_id, d.provider, d.scope_id, d.day_utc)
    d.project_id, d.provider, d.scope_id, d.day_utc, d.run_id, d.amount_usd,
    d.currency, d.cost_basis, d.data_refreshed_at, r.generated_at
FROM provider_daily_cost_revisions d
JOIN reconciliation_runs r ON (r.id, r.project_id) = (d.run_id, d.project_id)
WHERE r.source = 'csv' AND r.status = 'succeeded' AND d.amount_usd IS NOT NULL
ORDER BY d.project_id, d.provider, d.scope_id, d.day_utc,
    (r.generated_at >= ((d.day_utc + 2)::timestamp AT TIME ZONE 'UTC')
        AND (d.provider <> 'anthropic' OR d.data_refreshed_at >= ((d.day_utc + 1)::timestamp AT TIME ZONE 'UTC')))
        DESC NULLS LAST,
    (r.generated_at IS NOT NULL) DESC, d.data_refreshed_at DESC NULLS LAST,
    r.generated_at DESC NULLS LAST, d.run_id;
