BEGIN;
GRANT USAGE, CREATE ON SCHEMA public TO mr_control;
SET LOCAL ROLE mr_control;
CREATE TABLE schema_version (version integer PRIMARY KEY CHECK (version = 1));
INSERT INTO schema_version VALUES (1);

CREATE TABLE targets (
    id text PRIMARY KEY CHECK (id IN ('target_app', 'target_test')),
    state text NOT NULL CHECK (state IN ('ready', 'executing', 'blocked', 'resetting')),
    generation bigint NOT NULL DEFAULT 0 CHECK (generation >= 0),
    fixture_hash text NOT NULL,
    fingerprint text NOT NULL,
    prefix jsonb NOT NULL DEFAULT '[]',
    transform text,
    execution_id text,
    maintenance text
);

CREATE TABLE runs (
    id text PRIMARY KEY,
    target_id text NOT NULL REFERENCES targets(id),
    scope text NOT NULL,
    mode text NOT NULL CHECK (mode IN ('local', 'live')),
    state text NOT NULL,
    verdict text,
    revision integer NOT NULL DEFAULT 1,
    result jsonb NOT NULL DEFAULT '{}',
    progress jsonb NOT NULL DEFAULT '{}',
    config_hash text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX runs_state_target ON runs (target_id, state);
CREATE TABLE run_revisions (
    run_id text NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    revision integer NOT NULL,
    declaration jsonb NOT NULL,
    specification text NOT NULL,
    PRIMARY KEY (run_id, revision)
);
CREATE TABLE plans (
    id text PRIMARY KEY,
    run_id text NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    revision integer NOT NULL,
    ordinal integer NOT NULL,
    snapshot jsonb NOT NULL,
    UNIQUE(run_id, revision, ordinal)
);
CREATE TABLE events (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id text REFERENCES runs(id) ON DELETE CASCADE,
    event text NOT NULL,
    data jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX event_run ON events (run_id, seq DESC);
CREATE TABLE evidence (
    id text PRIMARY KEY,
    scope text NOT NULL,
    attempt text NOT NULL,
    key text NOT NULL,
    dependencies jsonb NOT NULL,
    result jsonb NOT NULL,
    source_run text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX evidence_lookup ON evidence (scope, key, created_at DESC);
CREATE INDEX evidence_scope ON evidence (scope, created_at DESC);
CREATE TABLE memory (
    id text PRIMARY KEY,
    scope text NOT NULL,
    run_id text,
    kind text NOT NULL,
    body jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX memory_scope ON memory (scope, created_at DESC);
CREATE TABLE copies (
    name text PRIMARY KEY CHECK (name ~ '^mr_run_[a-f0-9]{32}$'),
    owner_pid integer NOT NULL,
    owner_start timestamptz NOT NULL,
    registration jsonb NOT NULL,
    database_oid oid,
    state text NOT NULL CHECK (state IN ('creating', 'ready', 'quarantined')),
    issue text
);
CREATE TABLE attestations (
    id text PRIMARY KEY,
    target_id text NOT NULL REFERENCES targets(id),
    writer text NOT NULL CHECK (writer = 'v1'),
    action text NOT NULL CHECK (action IN ('retire', 'revoke')),
    writer_since timestamptz NOT NULL,
    reviewer text NOT NULL,
    previous_id text REFERENCES attestations(id),
    prefix jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX attestation_target ON attestations(target_id, created_at DESC);
CREATE TABLE approvals (
    id text PRIMARY KEY,
    run_id text NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    revision integer NOT NULL,
    state text NOT NULL CHECK (state IN ('pending', 'approved', 'consumed', 'rejected', 'stale')),
    binding text NOT NULL,
    intent jsonb NOT NULL,
    receipt jsonb NOT NULL DEFAULT '{}',
    parent_id text UNIQUE REFERENCES approvals(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX approvals_state ON approvals(state, created_at DESC);
CREATE INDEX approvals_run ON approvals(run_id, revision);
CREATE TABLE executions (
    id text PRIMARY KEY,
    approval_id text NOT NULL UNIQUE REFERENCES approvals(id) ON DELETE CASCADE,
    target_id text NOT NULL REFERENCES targets(id),
    state text NOT NULL CHECK (state IN ('running', 'done', 'failed', 'verification_failed', 'blocked')),
    intent jsonb NOT NULL,
    progress jsonb NOT NULL DEFAULT '{}',
    receipts jsonb NOT NULL DEFAULT '[]',
    started_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX executing_once_per_target ON executions(target_id) WHERE state = 'running';
CREATE TABLE consumptions (
    approval_id text PRIMARY KEY REFERENCES approvals(id) ON DELETE CASCADE,
    execution_id text UNIQUE NOT NULL REFERENCES executions(id) ON DELETE CASCADE,
    reviewer text NOT NULL,
    consumed_at timestamptz NOT NULL DEFAULT now()
);
COMMIT;
