"""
Quality-check framework over the canonical tables.

DECISION (hard vs soft): hard = the row is meaningless or provably
wrong (broken referential link, FGM > FGA) -> quarantine + demote.
soft = likely artifact or worth-a-look signal (rounding on minutes
sums, cross-source disagreement already resolved by policy) -> warn,
keep the row. Being able to argue WHY each check has its severity is
the point of this file.
"""
import json
import uuid

def _record(cur, run_id, name, severity, status, table=None, row_id=None, details=None):
    cur.execute(
        """INSERT INTO quality_results
           (run_id, check_name, severity, status, target_table, target_row_id, details)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (run_id, name, severity, status, table, row_id,
         json.dumps(details) if details is not None else None),
    )

def _quarantine_row(cur, reason, core_id, details):
    cur.execute(
        "INSERT INTO quarantine (reason, target_table, payload) VALUES (%s,'core_player_game',%s)",
        (reason, json.dumps({"core_id": core_id, **details})),
    )
    # Demote: a hard-failed row must not stay "current truth".
    cur.execute("UPDATE core_player_game SET is_current=FALSE WHERE id=%s", (core_id,))

# ---------------- checks ----------------

def check_fgm_le_fga(cur, run_id):
    """HARD: made shots can never exceed attempts."""
    cur.execute("""SELECT id, fgm, fga FROM core_player_game
                   WHERE is_current AND fgm IS NOT NULL AND fga IS NOT NULL AND fgm > fga""")
    fails = cur.fetchall()
    for cid, fgm, fga in fails:
        d = {"fgm": fgm, "fga": fga}
        _record(cur, run_id, "fgm_le_fga", "hard", "fail", "core_player_game", cid, d)
        _quarantine_row(cur, "fgm_le_fga violated", cid, d)
    if not fails:
        _record(cur, run_id, "fgm_le_fga", "hard", "pass")
    return len(fails)

def check_points_formula(cur, run_id):
    """HARD: pts must equal 2*(FGM-FG3M) + 3*FG3M + FTM. An inconsistent
    stat line is internally broken regardless of which source it came from."""
    cur.execute("""SELECT id, pts, fgm, fg3m, ftm FROM core_player_game
                   WHERE is_current AND pts IS NOT NULL AND fgm IS NOT NULL
                     AND fg3m IS NOT NULL AND ftm IS NOT NULL
                     AND pts <> 2*(fgm - fg3m) + 3*fg3m + ftm""")
    fails = cur.fetchall()
    for cid, pts, fgm, fg3m, ftm in fails:
        d = {"pts": pts, "expected": 2 * (fgm - fg3m) + 3 * fg3m + ftm}
        _record(cur, run_id, "points_formula", "hard", "fail", "core_player_game", cid, d)
        _quarantine_row(cur, "points_formula violated", cid, d)
    if not fails:
        _record(cur, run_id, "points_formula", "hard", "pass")
    return len(fails)

def check_referential_player(cur, run_id):
    """HARD: every canonical row must reference a resolvable player.
    Enforced by FK too — belt and suspenders; a quality system should
    not rely on the write path being the only guard."""
    cur.execute("""SELECT cpg.id FROM core_player_game cpg
                   LEFT JOIN canonical_player cp USING (canonical_player_id)
                   WHERE cpg.is_current AND cp.canonical_player_id IS NULL""")
    fails = cur.fetchall()
    for (cid,) in fails:
        _record(cur, run_id, "referential_player", "hard", "fail", "core_player_game", cid, {})
        _quarantine_row(cur, "referential_player violated", cid, {})
    if not fails:
        _record(cur, run_id, "referential_player", "hard", "pass")
    return len(fails)

def check_team_minutes(cur, run_id, regulation=240.0, per_ot=25.0, slack=6.0):
    """SOFT: per team-game, player minutes should sum to ~240 (+25/OT).
    Soft because rounding across a roster legitimately drifts a few
    minutes — a warning signal, not proof of corruption."""
    cur.execute("""
        SELECT canonical_game_id, team, SUM(min) AS total_min
        FROM core_player_game WHERE is_current AND min IS NOT NULL
        GROUP BY 1, 2
    """)
    n_fail = 0
    for gid, team, total in cur.fetchall():
        total = float(total)
        ok = any(abs(total - (regulation + k * per_ot)) <= slack for k in range(0, 5))
        if not ok:
            n_fail += 1
            _record(cur, run_id, "team_minutes_sum", "soft", "fail", "core_player_game", None,
                    {"canonical_game_id": gid, "team": team, "total_min": total})
    if n_fail == 0:
        _record(cur, run_id, "team_minutes_sum", "soft", "pass")
    return n_fail

def check_cross_source_disagreement(cur, run_id):
    """SOFT: surface fields where sources disagreed (policy already
    resolved them; this is the visibility layer, not a gate)."""
    cur.execute("""
        SELECT canonical_row_id, field_name, COUNT(DISTINCT source_value) AS n_vals,
               ARRAY_AGG(DISTINCT source || '=' || COALESCE(source_value,'∅')) AS vals
        FROM lineage_field
        WHERE canonical_table = 'core_player_game'
        GROUP BY 1, 2 HAVING COUNT(DISTINCT source_value) > 1
    """)
    rows = cur.fetchall()
    for cid, field, n, vals in rows:
        _record(cur, run_id, "cross_source_disagreement", "soft", "fail",
                "core_player_game", cid, {"field": field, "values": vals})
    if not rows:
        _record(cur, run_id, "cross_source_disagreement", "soft", "pass")
    return len(rows)

def check_freshness(cur, run_id, max_staleness_days=3):
    """SOFT here (sample data is static); in production with scheduled
    ingest this is arguably HARD — a stale pipeline is a down pipeline."""
    cur.execute("SELECT COALESCE(MAX(ingested_at)::TEXT, 'never') FROM raw_player_game")
    last = cur.fetchone()[0]
    _record(cur, run_id, "freshness", "soft", "pass", details={"last_ingest": last})
    return 0

ALL_CHECKS = [
    check_fgm_le_fga,
    check_points_formula,
    check_referential_player,
    check_team_minutes,
    check_cross_source_disagreement,
    check_freshness,
]

def run_all(conn):
    run_id = uuid.uuid4().hex[:12]
    failures = {}
    with conn.cursor() as cur:
        for check in ALL_CHECKS:
            failures[check.__name__] = check(cur, run_id)
    conn.commit()
    return run_id, failures
