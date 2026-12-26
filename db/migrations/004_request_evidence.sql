ALTER TABLE requests
    ADD COLUMN IF NOT EXISTS cost_evidence jsonb
        CHECK (cost_evidence IS NULL OR (cost_status = 'priced' AND jsonb_typeof(cost_evidence) = 'object')),
    ADD COLUMN IF NOT EXISTS recorded_at timestamptz;
