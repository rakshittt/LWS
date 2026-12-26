-- Direct reports use an isolated consumer. Accounting windows are append-only.
CREATE TABLE IF NOT EXISTS reporting_feeds (
    id text PRIMARY KEY CHECK (id ~ '^[a-zA-Z0-9._-]{1,96}$'),
    project_id text NOT NULL REFERENCES console_projects(id),
    provider text NOT NULL CHECK (provider IN ('openai','anthropic')),
    scope_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('records','sdk')),
    UNIQUE (project_id,provider,scope_id,id)
);

CREATE TABLE IF NOT EXISTS reporting_cutovers (
    project_id text NOT NULL,
    provider text NOT NULL,
    scope_id text NOT NULL,
    feed_id text NOT NULL,
    effective_at timestamptz NOT NULL,
    selected_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    selected_by text NOT NULL,
    PRIMARY KEY (project_id,provider,scope_id,effective_at),
    FOREIGN KEY (project_id,provider,scope_id,feed_id)
        REFERENCES reporting_feeds(project_id,provider,scope_id,id)
);

ALTER TABLE requests ALTER COLUMN virtual_key_id DROP NOT NULL;
ALTER TABLE requests ADD COLUMN IF NOT EXISTS feed_id text REFERENCES reporting_feeds(id);
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='requests'::regclass AND conname='request_origin') THEN
        ALTER TABLE requests ADD CONSTRAINT request_origin CHECK ((virtual_key_id IS NULL) <> (feed_id IS NULL));
    END IF;
END $$;

-- The upstream identity is scoped to the authenticated feed. Preview records
-- retain normalized evidence separately and cannot enter request aggregates.
CREATE TABLE IF NOT EXISTS reporting_receipts (
    feed_id text NOT NULL REFERENCES reporting_feeds(id),
    delivery_id text NOT NULL CHECK (delivery_id ~ '^[a-f0-9]{32}$'),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[a-f0-9]{64}$'),
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    cost_status text NOT NULL,
    start_day_utc date,
    attempt_id text,
    preview jsonb,
    PRIMARY KEY (feed_id,delivery_id),
    FOREIGN KEY (start_day_utc,attempt_id) REFERENCES requests(start_day_utc,attempt_id)
        DEFERRABLE INITIALLY DEFERRED,
    CHECK ((preview IS NULL AND attempt_id IS NOT NULL AND start_day_utc IS NOT NULL)
        OR (preview IS NOT NULL AND attempt_id IS NULL AND start_day_utc IS NULL))
);
CREATE INDEX IF NOT EXISTS reporting_receipts_recent ON reporting_receipts(feed_id,received_at DESC);

-- Stream IDs make redelivery after a crash distinct from a producer resend.
CREATE TABLE IF NOT EXISTS reporting_outcomes (
    stream_id text PRIMARY KEY,
    feed_id text NOT NULL REFERENCES reporting_feeds(id),
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    outcome text NOT NULL CHECK (outcome IN ('accepted','preview','duplicate','conflict','rejected'))
);
CREATE INDEX IF NOT EXISTS reporting_outcomes_recent ON reporting_outcomes(feed_id,observed_at DESC);

CREATE OR REPLACE VIEW reporting_feed_health AS
SELECT f.id, f.project_id, f.provider, f.scope_id, f.kind,
       current_source.feed_id = f.id AS active, current_source.effective_at AS current_since,
       upcoming.effective_at AS scheduled_at,
       r.last_receipt, r.recorded, r.previews, r.delayed, r.unpriced, o.duplicates, o.rejected, o.conflicts
FROM reporting_feeds f
JOIN console_billing_scopes b USING (project_id,provider,scope_id)
LEFT JOIN LATERAL (
    SELECT feed_id, effective_at FROM reporting_cutovers c
    WHERE (c.project_id,c.provider,c.scope_id)=(f.project_id,f.provider,f.scope_id) AND effective_at <= now()
    ORDER BY effective_at DESC LIMIT 1
) current_source ON true
LEFT JOIN LATERAL (
    SELECT min(effective_at) AS effective_at FROM reporting_cutovers c
    WHERE c.feed_id=f.id AND effective_at > now()
) upcoming ON true
CROSS JOIN LATERAL (
    SELECT max(received_at) AS last_receipt,
        count(*) FILTER (WHERE attempt_id IS NOT NULL) AS recorded,
        count(*) FILTER (WHERE attempt_id IS NULL) AS previews,
        count(*) FILTER (WHERE received_at > finished_at + interval '5 minutes') AS delayed,
        count(*) FILTER (WHERE cost_status <> 'priced') AS unpriced
    FROM reporting_receipts WHERE feed_id=f.id
) r
CROSS JOIN LATERAL (
    SELECT count(*) FILTER (WHERE outcome='duplicate') AS duplicates,
           count(*) FILTER (WHERE outcome='rejected') AS rejected,
           count(*) FILTER (WHERE outcome='conflict') AS conflicts
    FROM reporting_outcomes WHERE feed_id=f.id
) o;
