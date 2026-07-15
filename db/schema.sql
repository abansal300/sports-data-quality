-- =============================================================
-- Cross-Source Sports Data Quality & Lineage Platform — schema
-- Layers: raw -> staging (views) -> crosswalk -> canonical
--         + lineage, quality, quarantine, corrections
-- =============================================================

-- ---------- RAW (append-only, never mutated) ----------
-- DECISION: single raw table with a `source` column instead of one
-- table per source. Trade-off: per-source tables isolate schema
-- drift better; a single table keeps v1 generic code simple. If a
-- third source with a very different shape arrives, revisit.
CREATE TABLE IF NOT EXISTS raw_player_game (
    id                BIGSERIAL PRIMARY KEY,
    source            TEXT        NOT NULL,             -- 'nba_stats' | 'espn'
    source_game_id    TEXT        NOT NULL,
    source_player_id  TEXT        NOT NULL,
    source_team       TEXT        NOT NULL,
    game_date         DATE        NOT NULL,
    payload           JSONB       NOT NULL,             -- full stat line as delivered
    ingested_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_raw_pg_natkey
    ON raw_player_game (source, source_game_id, source_player_id, ingested_at DESC);

-- ---------- STAGING (typed views over raw; dbt mirrors these) ----------
-- Latest ingested payload per (source, game, player), parsed to columns.
CREATE OR REPLACE VIEW stg_player_game AS
SELECT DISTINCT ON (source, source_game_id, source_player_id)
    id AS raw_id,
    source,
    source_game_id,
    source_player_id,
    source_team,
    game_date,
    payload->>'player_name'                AS player_name,
    payload->>'home_team'                  AS home_team,
    payload->>'away_team'                  AS away_team,
    (payload->>'min')::NUMERIC             AS min,
    (payload->>'pts')::INT                 AS pts,
    (payload->>'reb')::INT                 AS reb,
    (payload->>'ast')::INT                 AS ast,
    (payload->>'fgm')::INT                 AS fgm,
    (payload->>'fga')::INT                 AS fga,
    (payload->>'fg3m')::INT                AS fg3m,
    (payload->>'ftm')::INT                 AS ftm,
    (payload->>'fta')::INT                 AS fta,
    ingested_at
FROM raw_player_game
ORDER BY source, source_game_id, source_player_id, ingested_at DESC;

-- ---------- CROSSWALK (entity resolution) ----------
CREATE TABLE IF NOT EXISTS canonical_player (
    canonical_player_id BIGSERIAL PRIMARY KEY,
    normalized_name     TEXT NOT NULL UNIQUE,   -- deterministic match key
    display_name        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entity_map_player (
    source              TEXT NOT NULL,
    source_player_id    TEXT NOT NULL,
    canonical_player_id BIGINT NOT NULL REFERENCES canonical_player(canonical_player_id),
    match_method        TEXT NOT NULL,          -- 'deterministic' | 'manual_override'
    PRIMARY KEY (source, source_player_id)
);

CREATE TABLE IF NOT EXISTS canonical_game (
    canonical_game_id BIGSERIAL PRIMARY KEY,
    game_date         DATE NOT NULL,
    home_team         TEXT NOT NULL,            -- normalized team code
    away_team         TEXT NOT NULL,
    UNIQUE (game_date, home_team, away_team)    -- deterministic game key
);

CREATE TABLE IF NOT EXISTS entity_map_game (
    source            TEXT NOT NULL,
    source_game_id    TEXT NOT NULL,
    canonical_game_id BIGINT NOT NULL REFERENCES canonical_game(canonical_game_id),
    match_method      TEXT NOT NULL,
    PRIMARY KEY (source, source_game_id)
);

-- Escape hatch every real entity-resolution system has:
CREATE TABLE IF NOT EXISTS manual_override (
    entity_type   TEXT NOT NULL,                -- 'player' | 'game' | 'team'
    source        TEXT NOT NULL,
    source_key    TEXT NOT NULL,                -- e.g. raw player name or id
    canonical_key TEXT NOT NULL,                -- e.g. normalized name to map to
    note          TEXT,
    PRIMARY KEY (entity_type, source, source_key)
);

-- ---------- CANONICAL (reconciled truth, versioned) ----------
-- DECISION: versioned rows (is_current flag) instead of overwrite.
-- Reproducibility requires knowing what a value WAS when a
-- downstream number was computed. See corrections table.
CREATE TABLE IF NOT EXISTS core_player_game (
    id                  BIGSERIAL PRIMARY KEY,
    canonical_game_id   BIGINT NOT NULL REFERENCES canonical_game(canonical_game_id),
    canonical_player_id BIGINT NOT NULL REFERENCES canonical_player(canonical_player_id),
    version             INT    NOT NULL DEFAULT 1,
    is_current          BOOLEAN NOT NULL DEFAULT TRUE,
    team                TEXT,
    min                 NUMERIC,
    pts                 INT,
    reb                 INT,
    ast                 INT,
    fgm                 INT,
    fga                 INT,
    fg3m                INT,
    ftm                 INT,
    fta                 INT,
    reconciled_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (canonical_game_id, canonical_player_id, version)
);

-- ---------- LINEAGE (the heart of the project) ----------
-- One row per (canonical field x contributing source): reconstructs
-- exactly why every canonical value is what it is.
CREATE TABLE IF NOT EXISTS lineage_field (
    id              BIGSERIAL PRIMARY KEY,
    canonical_table TEXT   NOT NULL,
    canonical_row_id BIGINT NOT NULL,
    field_name      TEXT   NOT NULL,
    source          TEXT   NOT NULL,
    source_raw_id   BIGINT NOT NULL,
    source_value    TEXT,
    chosen          BOOLEAN NOT NULL,
    rule_applied    TEXT   NOT NULL,             -- e.g. 'precedence(nba_stats>espn)'
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_lineage_target
    ON lineage_field (canonical_table, canonical_row_id, field_name);

-- ---------- QUALITY ----------
CREATE TABLE IF NOT EXISTS quality_results (
    id           BIGSERIAL PRIMARY KEY,
    run_id       TEXT NOT NULL,
    check_name   TEXT NOT NULL,
    severity     TEXT NOT NULL CHECK (severity IN ('hard','soft')),
    status       TEXT NOT NULL CHECK (status IN ('pass','fail')),
    target_table TEXT,
    target_row_id BIGINT,
    details      JSONB,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- DECISION: quarantine-vs-block. Hard failures land here and the row
-- is NOT promoted/kept current; soft failures warn but promote.
CREATE TABLE IF NOT EXISTS quarantine (
    id          BIGSERIAL PRIMARY KEY,
    reason      TEXT  NOT NULL,
    target_table TEXT NOT NULL,
    payload     JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved    BOOLEAN NOT NULL DEFAULT FALSE
);

-- ---------- CORRECTIONS (post-hoc mutations detected on re-ingest) ----------
CREATE TABLE IF NOT EXISTS corrections (
    id          BIGSERIAL PRIMARY KEY,
    source      TEXT  NOT NULL,
    natural_key JSONB NOT NULL,                 -- {game_id, player_id}
    field_name  TEXT  NOT NULL,
    old_value   TEXT,
    new_value   TEXT,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
