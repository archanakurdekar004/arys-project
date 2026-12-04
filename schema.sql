-- S = 7115
-- Transport-level idempotency key: (cart_id, boot_id, seq).
CREATE TABLE IF NOT EXISTS telemetry (
    cart_id        text        NOT NULL,
    boot_id        bigint      NOT NULL,
    seq            bigint      NOT NULL,
    ts_s           double precision NOT NULL,   -- device-reported, NOT trusted as wall clock
    cabin_temp     real,
    door           smallint,
    compressor     smallint,
    soc_pct        real,
    phash          bigint      NOT NULL,        -- 8-byte payload hash: detects same key / different payload
    schema_version smallint    NOT NULL,
    time_valid     boolean     NOT NULL,
    recv_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cart_id, boot_id, seq)
);
CREATE INDEX IF NOT EXISTS telemetry_cart_ts ON telemetry (cart_id, ts_s);

-- One row per cart, updated in the same transaction as ingest (fast fleet view).
CREATE TABLE IF NOT EXISTS cart_status (
    cart_id         text PRIMARY KEY,
    last_ts_s       double precision NOT NULL,
    last_cabin_temp real,
    last_door       smallint,
    last_compressor smallint,
    last_soc_pct    real,
    last_boot_id    bigint NOT NULL,
    last_seq        bigint NOT NULL,
    last_recv_at    timestamptz NOT NULL DEFAULT now()
);

-- Conflicts (same key, different payload) are logged for audit; the original row is never overwritten.
CREATE TABLE IF NOT EXISTS ingest_conflicts (
    id       bigserial PRIMARY KEY,
    cart_id  text,
    boot_id  bigint,
    seq      bigint,
    seen_at  timestamptz NOT NULL DEFAULT now()
);
