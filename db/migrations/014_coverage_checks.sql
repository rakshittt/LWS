-- Local operator checks. Keep only counts, never the independent ID list.
CREATE TABLE IF NOT EXISTS ledger_coverage_checks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    revision_id bigint NOT NULL REFERENCES ledger_revisions(id),
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expected_web integer NOT NULL CHECK (expected_web BETWEEN 0 AND 100000),
    expected_job integer NOT NULL CHECK (expected_job BETWEEN 0 AND 100000),
    missing_web integer NOT NULL CHECK (missing_web BETWEEN 0 AND expected_web),
    missing_job integer NOT NULL CHECK (missing_job BETWEEN 0 AND expected_job),
    unexpected bigint NOT NULL CHECK (unexpected >= 0),
    duplicate_ids bigint NOT NULL CHECK (duplicate_ids >= 0),
    recorded bigint NOT NULL CHECK (recorded >= 0),
    CHECK (expected_web + expected_job BETWEEN 1 AND 100000),
    CHECK (recorded = expected_web + expected_job - missing_web - missing_job + unexpected + duplicate_ids)
);
CREATE INDEX IF NOT EXISTS ledger_coverage_latest ON ledger_coverage_checks (revision_id, id DESC);
CREATE INDEX IF NOT EXISTS reporting_receipts_by_attempt
    ON reporting_receipts (start_day_utc, attempt_id) WHERE attempt_id IS NOT NULL;
