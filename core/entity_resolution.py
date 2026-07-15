"""
Entity resolution: map each source's players/games to canonical entities.

DECISION: deterministic normalization + a manual-override table, NOT
fuzzy/probabilistic matching. Fuzzy matching produces matches you can't
audit; for v1 the residual hard cases (nicknames, "Jr." differences the
normalizer can't safely strip) go to `manual_override` where a human
made the call and left a note. Fuzzy matching is the known v2 extension.
"""
import json
import unicodedata
import re

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}

def normalize_name(name: str) -> str:
    """Deterministic match key: fold accents, lowercase, strip
    punctuation and generational suffixes, collapse whitespace.
    'Nikola Jokić' and 'nikola jokic' -> 'nikola jokic'.
    """
    if not name:
        return ""
    # fold accents: Jokić -> Jokic
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    folded = folded.lower()
    folded = re.sub(r"[^a-z\s]", " ", folded)          # drop punctuation/dots
    tokens = [t for t in folded.split() if t not in SUFFIXES]
    return " ".join(tokens)

def normalize_team(team: str) -> str:
    """Teams are a small closed set; uppercase code is enough for v1."""
    return (team or "").strip().upper()

def resolve_entities(conn):
    """Build/refresh the player and game crosswalks from staging.

    Returns a summary dict incl. any unresolved names that need a
    manual_override row (surfaced, never silently dropped).
    """
    unresolved = []
    with conn.cursor() as cur:
        # ---- load manual overrides for players ----
        cur.execute("SELECT source, source_key, canonical_key FROM manual_override WHERE entity_type='player'")
        overrides = {(s, k): ck for s, k, ck in cur.fetchall()}

        # ---- players ----
        cur.execute("""SELECT DISTINCT source, source_player_id, player_name
                       FROM stg_player_game""")
        for source, spid, pname in cur.fetchall():
            override = overrides.get((source, pname)) or overrides.get((source, spid))
            norm = normalize_name(override) if override else normalize_name(pname)
            method = "manual_override" if override else "deterministic"
            if not norm:
                unresolved.append({"source": source, "source_player_id": spid, "name": pname})
                continue
            cur.execute(
                """INSERT INTO canonical_player (normalized_name, display_name)
                   VALUES (%s, %s)
                   ON CONFLICT (normalized_name) DO UPDATE SET display_name = canonical_player.display_name
                   RETURNING canonical_player_id""",
                (norm, pname),
            )
            cid = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO entity_map_player (source, source_player_id, canonical_player_id, match_method)
                   VALUES (%s, %s, %s, %s)
                   ON CONFLICT (source, source_player_id) DO UPDATE
                     SET canonical_player_id = EXCLUDED.canonical_player_id,
                         match_method = EXCLUDED.match_method""",
                (source, spid, cid, method),
            )

        # ---- games: deterministic key = (date, home, away) ----
        cur.execute("""SELECT DISTINCT source, source_game_id, game_date, home_team, away_team
                       FROM stg_player_game""")
        for source, sgid, gdate, home, away in cur.fetchall():
            home_n, away_n = normalize_team(home), normalize_team(away)
            cur.execute(
                """INSERT INTO canonical_game (game_date, home_team, away_team)
                   VALUES (%s, %s, %s)
                   ON CONFLICT (game_date, home_team, away_team) DO UPDATE SET home_team = EXCLUDED.home_team
                   RETURNING canonical_game_id""",
                (gdate, home_n, away_n),
            )
            gid = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO entity_map_game (source, source_game_id, canonical_game_id, match_method)
                   VALUES (%s, %s, %s, 'deterministic')
                   ON CONFLICT (source, source_game_id) DO UPDATE
                     SET canonical_game_id = EXCLUDED.canonical_game_id""",
                (source, sgid, gid),
            )

        # Any player mapped from only ONE source is suspicious: either a
        # genuinely one-source player or a failed match. Surface, don't hide.
        cur.execute("""
            SELECT cp.canonical_player_id, cp.display_name,
                   ARRAY_AGG(DISTINCT emp.source) AS sources
            FROM canonical_player cp
            JOIN entity_map_player emp USING (canonical_player_id)
            GROUP BY 1, 2 HAVING COUNT(DISTINCT emp.source) = 1
        """)
        single_source = [
            {"canonical_player_id": r[0], "name": r[1], "sources": r[2]}
            for r in cur.fetchall()
        ]
    conn.commit()
    return {"unresolved": unresolved, "single_source_players": single_source}
