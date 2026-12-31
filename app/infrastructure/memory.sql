CREATE TABLE IF NOT EXISTS preference_queue (
    id uuid PRIMARY KEY, buyer text NOT NULL, message_id text NOT NULL,
    source text, kind text, subject text, revision bigint,
    status text NOT NULL DEFAULT 'queued', attempts int NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days',
    UNIQUE (buyer, message_id)
);
CREATE INDEX IF NOT EXISTS preference_ready ON preference_queue(status, available_at);
CREATE TABLE IF NOT EXISTS preference_owner (buyer text PRIMARY KEY, revision bigint DEFAULT 0 NOT NULL);
CREATE TABLE IF NOT EXISTS preference_fact (
    id uuid PRIMARY KEY, buyer text NOT NULL REFERENCES preference_owner,
    kind text NOT NULL CHECK (kind IN ('like','dislike')), subject text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (buyer,subject)
);
