CREATE TABLE IF NOT EXISTS price_versions (
    version text PRIMARY KEY,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    effective_from timestamptz NOT NULL,
    currency text NOT NULL CHECK (currency = 'USD'),
    yaml_body text NOT NULL,
    UNIQUE (version, sha256)
);

CREATE TABLE IF NOT EXISTS requests (
    start_day_utc date NOT NULL,
    attempt_id text NOT NULL CHECK (attempt_id ~ '^[0-9a-f]{32}$'),
    request_id text NOT NULL,
    project_id text NOT NULL,
    virtual_key_id text NOT NULL,
    provider text NOT NULL,
    provider_account text NOT NULL,
    provider_request_id text,
    endpoint text NOT NULL,
    requested_model text NOT NULL,
    served_model text,
    service_tier text,
    customer text NOT NULL,
    feature text NOT NULL,
    team text NOT NULL,
    run_id text NOT NULL,
    env text NOT NULL,
    stream boolean NOT NULL,
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    ttfb_us bigint,
    status text NOT NULL,
    http_status smallint,
    usage jsonb,
    price_version text NOT NULL,
    price_sha256 text NOT NULL,
    cost_pico_usd bigint,
    cost_status text NOT NULL CHECK (
        cost_status IN ('priced', 'missing_usage', 'invalid_usage', 'unsupported_usage', 'unpriced')
    ),
    PRIMARY KEY (start_day_utc, attempt_id),
    FOREIGN KEY (price_version, price_sha256) REFERENCES price_versions (version, sha256),
    CHECK ((cost_status = 'priced') = (cost_pico_usd IS NOT NULL)),
    CHECK (cost_pico_usd >= 0)
) PARTITION BY RANGE (start_day_utc);

CREATE INDEX IF NOT EXISTS requests_attribution
    ON requests (project_id, start_day_utc, customer, feature);
CREATE INDEX IF NOT EXISTS requests_provider
    ON requests (provider, provider_account, start_day_utc, served_model);

CREATE TABLE IF NOT EXISTS reservations (
    id text PRIMARY KEY,
    start_day_utc date NOT NULL,
    attempt_id text NOT NULL,
    state text NOT NULL,
    reserved_nano_usd bigint NOT NULL CHECK (reserved_nano_usd >= 0),
    actual_nano_usd bigint CHECK (actual_nano_usd >= 0),
    budget_windows jsonb NOT NULL,
    soft_budgets jsonb NOT NULL,
    FOREIGN KEY (start_day_utc, attempt_id) REFERENCES requests (start_day_utc, attempt_id)
);
