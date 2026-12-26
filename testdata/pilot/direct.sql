INSERT INTO reporting_feeds VALUES ('fixture-feed','rehearsal','openai','proj_fixture','sdk')
    ON CONFLICT DO NOTHING;
INSERT INTO reporting_cutovers (project_id, provider, scope_id, feed_id, effective_at, selected_by)
    SELECT 'rehearsal','openai','proj_fixture','fixture-feed',now() - interval '5 days','test-admin'
    WHERE NOT EXISTS (SELECT FROM reporting_cutovers WHERE feed_id='fixture-feed');
INSERT INTO reconciliation_ledger_scopes (provider, scope_id, provider_account, effective_from_utc)
    VALUES ('openai', 'proj_fixture', 'direct:proj_fixture', (now() AT TIME ZONE 'UTC')::date - 4)
    ON CONFLICT DO NOTHING;
