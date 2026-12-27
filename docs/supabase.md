# Supabase setup

RecallLens supports Supabase Auth and PostgreSQL. Local mode uses SQLite. Switching databases leaves local investigations in the local file.

1. In your Supabase project, run the [migration](../supabase/migrations/202612270001_recall_lens.sql) in the SQL Editor. It creates a private schema, case and event tables, and row-level policies.
2. Enable email/password sign-in and create a test user in Authentication. Use the project's publishable key for browser sign-in.
3. Copy `.env.example` to `.env` in the project root. Set the project URL, publishable key and PostgreSQL connection URL. Use the session pooler connection string from **Connect** when the network requires IPv4. URL-encode the database password and keep the connection URL private. The server loads the file on startup.
4. Run `python server.py` and open [RecallLens](http://127.0.0.1:5000/). Sign in with the test user's email and password. API clients send the Supabase access token in an `Authorization: Bearer` header.

The server verifies the session with Supabase Auth on each case request. It scopes queries to that account and sets the owner ID for the current database transaction. Each evidence update checks the expected revision, then writes the revision and event in a single transaction. The public configuration endpoint exposes only the project URL and publishable key.

The signed-in dashboard keeps the access token in tab session storage. When the token expires, sign in again. The local development server listens on loopback only.

## Test without hosted credentials

```sh
python -m pip install -r requirements.txt pgserver==0.1.4
python -m unittest discover -s tests -v
```

The PostgreSQL tests start an isolated database, apply the migration twice, check the private schema and owner policies, replay evidence, and test concurrent submissions. The authentication tests use simulated Supabase responses. No hosted data is used.
