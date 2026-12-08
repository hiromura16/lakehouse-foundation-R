-- CDC専用制御データベースでのみ実行。業務payloadは保管しない。
CREATE TABLE cdc_control.cdc_sources (
    source_id text PRIMARY KEY CHECK (source_id ~ '^[0-9a-f]{64}$'),
    logical_server text NOT NULL,
    source_database text NOT NULL,
    source_schema text NOT NULL,
    source_table text NOT NULL,
    topic text NOT NULL,
    cluster_id text NOT NULL,
    topic_id text NOT NULL,
    primary_key text[] NOT NULL,
    current_state boolean NOT NULL,
    capture_generation text NOT NULL
        CHECK (capture_generation ~ '^capture-[0-9a-f]{64}$'),
    schema_fingerprint text,
    schema_contract jsonb,
    status text NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'blocked', 'retired')),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    UNIQUE (logical_server, source_database, source_schema, source_table),
    UNIQUE (cluster_id, topic_id),
    CHECK (NOT current_state OR cardinality(primary_key) > 0),
    CHECK ((schema_fingerprint IS NULL) = (schema_contract IS NULL)),
    CHECK (schema_fingerprint IS NULL OR
           schema_fingerprint ~ '^[0-9a-f]{64}$'),
    CHECK (schema_contract IS NULL OR (
        jsonb_typeof(schema_contract) = 'object' AND
        octet_length(schema_contract::text) <= 262144
    ))
);

CREATE TABLE cdc_control.cdc_partition_checkpoints (
    source_id text REFERENCES cdc_control.cdc_sources NOT NULL,
    partition integer NOT NULL CHECK (partition >= 0),
    cluster_id text NOT NULL,
    topic_id text NOT NULL,
    applied_offset bigint NOT NULL CHECK (applied_offset >= -1),
    last_lsn text,
    raw_table_uuid uuid,
    raw_snapshot_id bigint CHECK (raw_snapshot_id > 0),
    bronze_table_uuid uuid,
    bronze_snapshot_id bigint CHECK (bronze_snapshot_id > 0),
    generation bigint NOT NULL CHECK (generation > 0),
    schema_fingerprint text,
    schema_contract jsonb,
    CHECK ((schema_fingerprint IS NULL) = (schema_contract IS NULL)),
    CHECK (schema_fingerprint IS NULL OR
           schema_fingerprint ~ '^[0-9a-f]{64}$'),
    CHECK (schema_contract IS NULL OR (
        jsonb_typeof(schema_contract) = 'object' AND
        octet_length(schema_contract::text) <= 262144
    )),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (source_id, partition),
    CHECK ((raw_table_uuid IS NULL) = (raw_snapshot_id IS NULL)),
    CHECK (bronze_table_uuid IS NOT NULL OR bronze_snapshot_id IS NULL),
    CHECK ((raw_table_uuid IS NULL) = (bronze_table_uuid IS NULL))
);

CREATE TABLE cdc_control.cdc_ingest_batches (
    batch_id text PRIMARY KEY CHECK (batch_id ~ '^[0-9a-f]{64}$'),
    source_id text NOT NULL,
    partition integer NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    first_offset bigint NOT NULL CHECK (first_offset >= 0),
    last_offset bigint NOT NULL CHECK (last_offset >= first_offset),
    phase text NOT NULL CHECK (phase IN (
        'polled', 'raw_committed', 'bronze_committed',
        'checkpointed', 'kafka_committed', 'failed'
    )),
    raw_table_uuid uuid,
    raw_snapshot_id bigint CHECK (raw_snapshot_id > 0),
    bronze_table_uuid uuid,
    bronze_snapshot_id bigint CHECK (bronze_snapshot_id > 0),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    UNIQUE (batch_id, source_id, partition),
    FOREIGN KEY (source_id, partition)
        REFERENCES cdc_control.cdc_partition_checkpoints,
    CHECK ((raw_table_uuid IS NULL) = (raw_snapshot_id IS NULL)),
    CHECK (bronze_table_uuid IS NOT NULL OR bronze_snapshot_id IS NULL)
);

CREATE UNIQUE INDEX cdc_one_unfinished_batch
ON cdc_control.cdc_ingest_batches (source_id, partition)
WHERE phase <> 'kafka_committed';

CREATE TABLE cdc_control.cdc_source_blocks (
    source_id text PRIMARY KEY REFERENCES cdc_control.cdc_sources,
    partition integer NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    reason_code text NOT NULL CHECK (reason_code ~ '^[A-Z][A-Z0-9_]{1,63}$'),
    blocked_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    resolved_at timestamptz,
    FOREIGN KEY (source_id, partition)
        REFERENCES cdc_control.cdc_partition_checkpoints
);

CREATE TABLE cdc_control.cdc_failures (
    failure_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id text NOT NULL REFERENCES cdc_control.cdc_ingest_batches,
    phase text NOT NULL CHECK (phase IN (
        'polled', 'raw_committed', 'bronze_committed', 'checkpointed'
    )),
    generation bigint NOT NULL CHECK (generation > 0),
    reason_code text NOT NULL CHECK (reason_code ~ '^[A-Z][A-Z0-9_]{1,63}$'),
    retryable boolean NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    resolved_at timestamptz
);

CREATE TABLE cdc_control.cdc_replay_runs (
    replay_id text PRIMARY KEY CHECK (replay_id ~ '^[0-9a-f]{64}$'),
    source_id text NOT NULL,
    partition integer NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    first_offset bigint NOT NULL CHECK (first_offset >= 0),
    last_offset bigint NOT NULL CHECK (last_offset >= first_offset),
    pending_batch_id text,
    status text NOT NULL CHECK (status IN (
        'running', 'complete', 'blocked', 'interrupted'
    )),
    reason_code text CHECK (reason_code ~ '^[A-Z][A-Z0-9_]{1,63}$'),
    started_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    finished_at timestamptz,
    FOREIGN KEY (source_id, partition)
        REFERENCES cdc_control.cdc_partition_checkpoints,
    FOREIGN KEY (pending_batch_id, source_id, partition)
        REFERENCES cdc_control.cdc_ingest_batches
        (batch_id, source_id, partition),
    CHECK ((status = 'running') = (finished_at IS NULL)),
    CHECK (status <> 'interrupted' OR (
        pending_batch_id IS NOT NULL AND
        reason_code IS NOT NULL AND
        reason_code = 'CDC_REPLAY_TERMINAL_UNVERIFIED'
    ))
);

CREATE INDEX cdc_replay_pending_generation
ON cdc_control.cdc_replay_runs (source_id, partition, generation)
WHERE status = 'running' AND pending_batch_id IS NOT NULL;
