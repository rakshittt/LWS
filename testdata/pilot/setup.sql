-- For the disposable rehearsal database only. The names are synthetic.
INSERT INTO console_workspaces VALUES ('fixture', 'Local rehearsal') ON CONFLICT DO NOTHING;
INSERT INTO console_projects VALUES ('rehearsal', 'fixture', 'Synthetic calls') ON CONFLICT DO NOTHING;
INSERT INTO console_memberships VALUES ('fixture', 'test-admin', 'admin') ON CONFLICT DO NOTHING;
INSERT INTO console_billing_scopes VALUES ('openai','proj_fixture','rehearsal'),
    ('anthropic','wrkspc_fixture','rehearsal') ON CONFLICT DO NOTHING;
