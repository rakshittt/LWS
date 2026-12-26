-- Historical pre-migration comparisons cannot establish exact membership.
-- Leave those rows on their original snapshots.
CREATE TABLE IF NOT EXISTS ledger_revisions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id text NOT NULL REFERENCES console_projects(id),
    provider text NOT NULL,
    scope_id text NOT NULL,
    provider_account text NOT NULL,
    day_utc date NOT NULL,
    parent_id bigint REFERENCES ledger_revisions(id),
    reason text NOT NULL CHECK (reason IN ('observed','correction','reversal')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (project_id,provider,scope_id,day_utc,id),
    UNIQUE (id,day_utc)
);
CREATE INDEX IF NOT EXISTS ledger_current
    ON ledger_revisions (project_id, provider, provider_account, day_utc, id DESC);

CREATE TABLE IF NOT EXISTS ledger_members (
    revision_id bigint NOT NULL,
    day_utc date NOT NULL,
    attempt_id text NOT NULL,
    cost_pico_usd bigint CHECK (cost_pico_usd >= 0),
    cost_status text NOT NULL,
    price_version text NOT NULL,
    price_sha256 text NOT NULL,
    cost_evidence jsonb,
    PRIMARY KEY (revision_id, attempt_id),
    FOREIGN KEY (revision_id,day_utc) REFERENCES ledger_revisions (id,day_utc),
    FOREIGN KEY (day_utc,attempt_id) REFERENCES requests (start_day_utc,attempt_id),
    FOREIGN KEY (price_version,price_sha256) REFERENCES price_versions (version,sha256),
    CHECK ((cost_status='priced') = (cost_pico_usd IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS ledger_comparisons (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id text NOT NULL,
    provider text NOT NULL,
    scope_id text NOT NULL,
    day_utc date NOT NULL,
    run_id bigint NOT NULL,
    revision_id bigint NOT NULL,
    selection_id bigint NOT NULL DEFAULT 0,
    rule_version integer NOT NULL DEFAULT 1,
    compared_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL,
    ledger_usd numeric,
    difference_usd numeric,
    gap_ratio numeric,
    attempts_by_cost_status jsonb NOT NULL,
    cross_midnight_attempts bigint NOT NULL,
    ledger_unattributed_usd numeric,
    UNIQUE (run_id,revision_id,selection_id,rule_version),
    FOREIGN KEY (project_id,provider,scope_id,day_utc,revision_id)
        REFERENCES ledger_revisions(project_id,provider,scope_id,day_utc,id),
    FOREIGN KEY (provider,scope_id,day_utc,run_id)
        REFERENCES provider_daily_cost_revisions(provider,scope_id,day_utc,run_id)
);
CREATE INDEX IF NOT EXISTS comparison_history ON ledger_comparisons
    (project_id,provider,scope_id,day_utc,run_id,id DESC);

-- This setting is local to a read transaction and validated by the admin API.
-- No pin means current charges plus newly arrived calls. A pin strictly
-- restricts the rows to its immutable membership, including unresolved rows.
CREATE OR REPLACE VIEW accounting_requests AS
SELECT r.start_day_utc,r.attempt_id,r.request_id,r.project_id,r.virtual_key_id,r.provider,
       r.provider_account,r.provider_request_id,r.endpoint,r.requested_model,r.served_model,
       r.service_tier,r.customer,r.feature,r.team,r.run_id,r.env,r.stream,r.started_at,r.finished_at,
       r.ttfb_us,r.status,r.http_status,r.usage,r.recorded_at,r.feed_id,
       CASE WHEN m.revision_id IS NULL THEN r.cost_pico_usd ELSE m.cost_pico_usd END AS cost_pico_usd,
       coalesce(m.cost_status,r.cost_status) AS cost_status,
       coalesce(m.price_version,r.price_version) AS price_version,
       coalesce(m.price_sha256,r.price_sha256) AS price_sha256,
       CASE WHEN m.revision_id IS NULL THEN r.cost_evidence ELSE m.cost_evidence END AS cost_evidence,
       m.revision_id AS ledger_revision, r.cost_pico_usd AS original_pico_usd, r.cost_evidence AS original_evidence
FROM requests r
CROSS JOIN LATERAL (SELECT nullif(current_setting('lws.ledger_revision',true),'')::bigint AS id) pin
LEFT JOIN LATERAL (
    SELECT id FROM ledger_revisions l
    WHERE (l.project_id,l.provider,l.provider_account,l.day_utc) =
          (r.project_id,r.provider,r.provider_account,r.start_day_utc)
      AND (pin.id IS NULL OR l.id=pin.id)
    ORDER BY id DESC LIMIT 1
) h ON true
LEFT JOIN ledger_members m ON m.revision_id=h.id AND m.attempt_id=r.attempt_id
WHERE (pin.id IS NULL OR m.revision_id IS NOT NULL) AND has_table_privilege(current_user,'requests','SELECT');
