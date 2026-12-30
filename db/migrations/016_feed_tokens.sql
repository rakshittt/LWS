-- Console-created feeds authenticate with a stored digest. Legacy operator
-- feeds can keep a null digest and continue using LWS_FEEDS_JSON.
ALTER TABLE reporting_feeds ADD COLUMN IF NOT EXISTS token_sha256 text;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'reporting_feeds'::regclass
          AND conname = 'reporting_feeds_token_sha256_check'
    ) THEN
        ALTER TABLE reporting_feeds ADD CONSTRAINT reporting_feeds_token_sha256_check
            CHECK (token_sha256 IS NULL OR token_sha256 ~ '^[a-f0-9]{64}$');
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS reporting_feeds_token_sha256
    ON reporting_feeds (token_sha256) WHERE token_sha256 IS NOT NULL;
