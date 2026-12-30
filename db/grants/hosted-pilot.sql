-- Apply after migrations on an isolated pilot database as its owner.
-- Supply passwords separately. These are existing LOGIN roles.
GRANT USAGE ON SCHEMA public TO lws_auth,lws_report,lws_billing,lws_issue_writer,lws_writer,lws_importer,lws_collector;
GRANT SELECT ON console_workspaces,console_projects,console_memberships,console_project_access
    TO lws_auth,lws_report,lws_billing,lws_issue_writer;
GRANT SELECT ON console_billing_scopes TO lws_report,lws_billing,lws_importer,lws_writer;
GRANT SELECT, INSERT ON accounts,account_tokens,account_workspaces TO lws_auth;
GRANT UPDATE (password_hash,email_verified_at) ON accounts TO lws_auth;
GRANT UPDATE (used_at) ON account_tokens TO lws_auth;
GRANT SELECT, UPDATE (redeemed_at) ON pilot_invitations TO lws_auth;
GRANT INSERT ON console_memberships,console_project_access TO lws_auth;

GRANT SELECT ON requests,reservations,price_versions,accounting_requests,provider_daily_costs,
    provider_daily_cost_revisions,daily_ledger_comparison_revisions,reconciliation_runs,
    billing_csv_heads,billing_source_selections,reporting_feed_health,ledger_revisions,
    ledger_comparisons,ledger_coverage_checks,spend_issues,issue_events,issue_evidence TO lws_report;

GRANT SELECT, INSERT ON spend_issues,issue_events TO lws_issue_writer;
GRANT INSERT ON issue_evidence,issue_exports TO lws_issue_writer;
GRANT UPDATE (owner_subject,status,resolved_at,updated_at,version) ON spend_issues TO lws_issue_writer;

GRANT SELECT, INSERT ON reporting_feeds TO lws_billing;
GRANT UPDATE (token_sha256) ON reporting_feeds TO lws_billing;
GRANT SELECT ON reporting_feeds TO lws_writer;
GRANT SELECT (id, project_id, provider, scope_id, kind, token_sha256) ON reporting_feeds TO lws_collector;
GRANT SELECT, INSERT ON billing_source_selections,reporting_cutovers,reconciliation_ledger_scopes TO lws_billing;
GRANT SELECT, INSERT ON reconciliation_runs,provider_daily_cost_revisions,
    daily_ledger_comparison_revisions,ledger_revisions,ledger_members,ledger_comparisons TO lws_billing,lws_importer;
GRANT SELECT (provider,provider_account,project_id,start_day_utc,cost_status,cost_pico_usd,
    customer,finished_at,attempt_id,price_version,price_sha256,cost_evidence)
    ON requests TO lws_billing,lws_importer;
GRANT SELECT ON billing_csv_heads,billing_source_selections,reconciliation_ledger_scopes TO lws_importer;
GRANT SELECT, INSERT, UPDATE ON provider_daily_costs,daily_ledger_comparisons TO lws_importer;
GRANT UPDATE (status,finished_at,error_code) ON reconciliation_runs TO lws_importer;

GRANT SELECT ON reporting_cutovers TO lws_writer;
GRANT SELECT, INSERT ON reporting_receipts,reporting_outcomes,price_versions TO lws_writer;
GRANT INSERT, SELECT (start_day_utc,attempt_id) ON requests TO lws_writer;
-- Also apply finance.sql to enable previews and publication.
