-- Run as the migration owner before the first feed and monthly thereafter.
-- Never grant schema ownership or partition DDL to a public service.
DO $$
DECLARE
    day date;
BEGIN
    PERFORM pg_advisory_xact_lock(1145129986);
    FOR offset_days IN -31..62 LOOP
        day := (now() AT TIME ZONE 'UTC')::date + offset_days;
        EXECUTE format('CREATE TABLE IF NOT EXISTS %I PARTITION OF requests FOR VALUES FROM (%L) TO (%L)',
            'requests_' || to_char(day,'YYYYMMDD'), day, day + 1);
    END LOOP;
END $$;
