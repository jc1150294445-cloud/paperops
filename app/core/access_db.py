import secrets


def prepare_access(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS account_users (
            id SERIAL PRIMARY KEY, username VARCHAR(48) UNIQUE NOT NULL,
            password_hash TEXT NOT NULL, admin BOOLEAN NOT NULL DEFAULT false,
            enabled BOOLEAN NOT NULL DEFAULT true, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS account_key (
            singleton BOOLEAN PRIMARY KEY CHECK (singleton), signing_key TEXT NOT NULL
        )
    """)
    cur.execute("INSERT INTO account_key VALUES (true,%s) ON CONFLICT DO NOTHING", (secrets.token_urlsafe(48),))
    cur.execute("""
        CREATE TABLE IF NOT EXISTS account_sessions (
            jti UUID PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES account_users(id) ON DELETE CASCADE,
            expires_at TIMESTAMPTZ NOT NULL
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS sessions_user_idx ON account_sessions(user_id)")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS project_members (
            paper_id INTEGER REFERENCES papers(id) ON DELETE CASCADE,
            user_id INTEGER REFERENCES account_users(id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK(role IN ('owner','editor','viewer')),
            PRIMARY KEY(paper_id,user_id)
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS members_user_idx ON project_members(user_id)")
    cur.execute("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS actor_id INTEGER REFERENCES account_users(id)")
    cur.execute("CREATE INDEX IF NOT EXISTS actor_runs_idx ON agent_runs(actor_id,id DESC)")
