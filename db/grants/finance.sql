-- Run as the migration owner. Pre-create a dedicated login named lws_finance.
GRANT USAGE ON SCHEMA public TO lws_finance;
GRANT SELECT ON console_workspaces, console_projects, console_memberships,
    console_project_access, console_billing_scopes, spend_issues, issue_evidence,
    provider_daily_costs, provider_daily_cost_revisions, daily_ledger_comparison_revisions,
    reconciliation_runs, reconciliation_ledger_scopes, billing_source_selections,
    billing_csv_heads, requests TO lws_finance;
GRANT SELECT, INSERT ON correction_policy, corrections, correction_days,
    correction_books, correction_changes, finance_events, price_versions,
    ledger_revisions, ledger_members, ledger_comparisons TO lws_finance;
GRANT UPDATE (status, version, preview_digest, independent) ON corrections TO lws_finance;
GRANT UPDATE (published_revision) ON correction_days TO lws_finance;
GRANT UPDATE (independent, pending_disable_by, version) ON correction_policy TO lws_finance;
