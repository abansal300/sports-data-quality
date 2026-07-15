"""
Correction detection: the "data mutates after the fact" problem.

On every ingest the raw layer is append-only, so a revised stat shows
up as a NEWER raw row for the same (source, game, player) natural key.
We diff the latest two ingests per key and log field-level changes.

DECISION: corrections are detected at the RAW layer (what did the
source itself change?) while versioning lives at the CANONICAL layer
(what did our reconciled truth change?). Keeping those separate lets
you answer both "which source revises its data?" and "when did our
number change?" independently.
"""
import json

TRACKED_FIELDS = ["min", "pts", "reb", "ast", "fgm", "fga", "fg3m", "ftm", "fta"]

def detect_corrections(conn):
    n = 0
    with conn.cursor() as cur:
        # latest two ingests per natural key
        cur.execute("""
            WITH ranked AS (
                SELECT source, source_game_id, source_player_id, payload, ingested_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY source, source_game_id, source_player_id
                           ORDER BY ingested_at DESC) AS rn
                FROM raw_player_game
            )
            SELECT new.source, new.source_game_id, new.source_player_id,
                   old.payload AS old_payload, new.payload AS new_payload
            FROM ranked new
            JOIN ranked old
              ON old.source = new.source
             AND old.source_game_id = new.source_game_id
             AND old.source_player_id = new.source_player_id
             AND old.rn = 2
            WHERE new.rn = 1
        """)
        for source, gid, pid, old_p, new_p in cur.fetchall():
            for field in TRACKED_FIELDS:
                old_v, new_v = old_p.get(field), new_p.get(field)
                if str(old_v) != str(new_v):
                    # Idempotency: don't re-log a correction we already saw.
                    cur.execute(
                        """SELECT 1 FROM corrections
                           WHERE source=%s AND natural_key=%s AND field_name=%s
                             AND COALESCE(old_value,'∅')=%s AND COALESCE(new_value,'∅')=%s""",
                        (source, json.dumps({"game_id": gid, "player_id": pid}), field,
                         str(old_v) if old_v is not None else "∅",
                         str(new_v) if new_v is not None else "∅"),
                    )
                    if cur.fetchone():
                        continue
                    cur.execute(
                        """INSERT INTO corrections (source, natural_key, field_name, old_value, new_value)
                           VALUES (%s,%s,%s,%s,%s)""",
                        (source, json.dumps({"game_id": gid, "player_id": pid}), field,
                         None if old_v is None else str(old_v),
                         None if new_v is None else str(new_v)),
                    )
                    n += 1
    conn.commit()
    return n

def correction_rate_by_source(conn):
    """The insight the system produces for free: which source revises
    its own data, and how much? ('Source X revised N stat fields across
    M ingested rows.')"""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT r.source,
                   COUNT(DISTINCT (r.source_game_id, r.source_player_id)) AS rows_ingested,
                   COALESCE(c.n_corrections, 0) AS corrections
            FROM raw_player_game r
            LEFT JOIN (
                SELECT source, COUNT(*) AS n_corrections FROM corrections GROUP BY 1
            ) c USING (source)
            GROUP BY r.source, c.n_corrections
            ORDER BY r.source
        """)
        return [
            {"source": s, "rows": rows, "corrections": corr,
             "rate": round(corr / rows, 4) if rows else 0.0}
            for s, rows, corr in cur.fetchall()
        ]
