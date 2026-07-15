"""
Reconciliation engine — the crux of the whole project.

For each canonical (game, player), gather the per-source staged rows,
apply the YAML policy field by field, and produce ONE canonical row.
Lineage is captured HERE, at decision time — not re-derived later —
because the engine is the only component that knows *why* each value
won (DECISION: reconciliation-time lineage capture).

Outcomes per row:
  promoted    -> new/updated core_player_game version + lineage rows
  quarantined -> agreement_required violated; row NOT promoted
"""
import json
import yaml

RECONCILED_FIELDS = ["min", "pts", "reb", "ast", "fgm", "fga", "fg3m", "ftm", "fta"]

def load_policy(path):
    with open(path) as f:
        return yaml.safe_load(f)

def _num(v):
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def resolve_field(field, values_by_source, policy):
    """Apply the policy to one field.

    values_by_source: {source: value} (may be missing sources)
    Returns (chosen_source, chosen_value, rule_str, verdict)
      verdict in {'ok', 'soft_disagreement', 'quarantine'}
    """
    cfg = policy["fields"].get(field, policy["default"])
    strategy = cfg["strategy"]
    order = cfg.get("order", policy["source_order"])
    present = [(s, values_by_source[s]) for s in order if values_by_source.get(s) is not None]

    if not present:
        return None, None, f"{strategy}:no_data", "ok"
    if len(present) == 1:
        s, v = present[0]
        return s, v, f"{strategy}:single_source({s})", "ok"

    nums = [_num(v) for _, v in present]
    all_numeric = all(n is not None for n in nums)
    spread = (max(nums) - min(nums)) if all_numeric else None
    agree = (spread == 0) if all_numeric else len({str(v) for _, v in present}) == 1

    if strategy == "precedence":
        s, v = present[0]
        verdict = "ok" if agree else "soft_disagreement"
        return s, v, f"precedence({'>'.join(order)})", verdict

    if strategy == "tolerance":
        tol = cfg.get("tolerance", 0)
        prefer = cfg.get("prefer", order[0])
        s, v = next(((s, v) for s, v in present if s == prefer), present[0])
        if all_numeric and spread <= tol:
            verdict = "ok" if agree else "soft_disagreement"
            return s, v, f"tolerance(<= {tol}, prefer {prefer})", verdict
        # Beyond tolerance: don't hide it — precedence fallback, loud flag.
        return s, v, f"tolerance_exceeded(spread={spread}, tol={tol})", "soft_disagreement"

    if strategy == "agreement_required":
        tol = cfg.get("tolerance", 0)
        if all_numeric and spread <= tol:
            s, v = present[0]
            return s, v, f"agreement_required(ok, tol={tol})", "ok"
        # DECISION: sources disagree on a must-agree field -> we do NOT
        # pick a winner. Silently picking would launder an error into
        # "truth". The whole row goes to quarantine for review.
        return None, None, f"agreement_required(VIOLATED, spread={spread})", "quarantine"

    raise ValueError(f"unknown strategy {strategy!r} for field {field!r}")

def reconcile(conn, policy_path):
    policy = load_policy(policy_path)
    stats = {"promoted": 0, "unchanged": 0, "quarantined": 0, "lineage_rows": 0}

    with conn.cursor() as cur:
        # All (canonical game, player) pairs with their per-source staged rows
        cur.execute("""
            SELECT emg.canonical_game_id, emp.canonical_player_id,
                   s.source, s.raw_id, s.source_team,
                   s.min, s.pts, s.reb, s.ast, s.fgm, s.fga, s.fg3m, s.ftm, s.fta
            FROM stg_player_game s
            JOIN entity_map_game   emg ON emg.source = s.source AND emg.source_game_id = s.source_game_id
            JOIN entity_map_player emp ON emp.source = s.source AND emp.source_player_id = s.source_player_id
            ORDER BY emg.canonical_game_id, emp.canonical_player_id, s.source
        """)
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        groups = {}
        for r in rows:
            groups.setdefault((r["canonical_game_id"], r["canonical_player_id"]), []).append(r)

        for (gid, pid), source_rows in groups.items():
            by_source = {r["source"]: r for r in source_rows}
            chosen, lineage, quarantine_fields = {}, [], []

            for field in RECONCILED_FIELDS:
                values = {s: r[field] for s, r in by_source.items()}
                src, val, rule, verdict = resolve_field(field, values, policy)
                if verdict == "quarantine":
                    quarantine_fields.append({"field": field, "values": {k: str(v) for k, v in values.items()}, "rule": rule})
                chosen[field] = val
                for s, r in by_source.items():
                    lineage.append({
                        "field": field, "source": s, "raw_id": r["raw_id"],
                        "value": r[field], "chosen": (s == src and verdict != "quarantine"),
                        "rule": rule,
                    })

            if quarantine_fields:
                cur.execute(
                    """INSERT INTO quarantine (reason, target_table, payload) VALUES (%s, %s, %s)""",
                    ("agreement_required violated",
                     "core_player_game",
                     json.dumps({"canonical_game_id": gid, "canonical_player_id": pid,
                                 "conflicts": quarantine_fields})),
                )
                stats["quarantined"] += 1
                continue

            team = next(iter(by_source.values()))["source_team"]

            # Versioning: compare against current row; only new version if changed.
            cur.execute(
                """SELECT id, min, pts, reb, ast, fgm, fga, fg3m, ftm, fta, version
                   FROM core_player_game
                   WHERE canonical_game_id=%s AND canonical_player_id=%s AND is_current""",
                (gid, pid),
            )
            existing = cur.fetchone()
            new_vals = tuple(chosen[f] for f in RECONCILED_FIELDS)
            if existing:
                old_vals = tuple(
                    float(x) if x is not None and f == "min" else x
                    for f, x in zip(RECONCILED_FIELDS, existing[1:10])
                )
                cmp_new = tuple(float(x) if x is not None and f == "min" else x
                                for f, x in zip(RECONCILED_FIELDS, new_vals))
                if old_vals == cmp_new:
                    stats["unchanged"] += 1
                    continue
                cur.execute("UPDATE core_player_game SET is_current=FALSE WHERE id=%s", (existing[0],))
                version = existing[10] + 1
            else:
                version = 1

            cur.execute(
                """INSERT INTO core_player_game
                   (canonical_game_id, canonical_player_id, version, is_current, team,
                    min, pts, reb, ast, fgm, fga, fg3m, ftm, fta)
                   VALUES (%s,%s,%s,TRUE,%s, %s,%s,%s,%s,%s,%s,%s,%s,%s)
                   RETURNING id""",
                (gid, pid, version, team, *new_vals),
            )
            core_id = cur.fetchone()[0]
            stats["promoted"] += 1

            for ln in lineage:
                cur.execute(
                    """INSERT INTO lineage_field
                       (canonical_table, canonical_row_id, field_name, source,
                        source_raw_id, source_value, chosen, rule_applied)
                       VALUES ('core_player_game', %s, %s, %s, %s, %s, %s, %s)""",
                    (core_id, ln["field"], ln["source"], ln["raw_id"],
                     None if ln["value"] is None else str(ln["value"]),
                     ln["chosen"], ln["rule"]),
                )
                stats["lineage_rows"] += 1

    conn.commit()
    return stats
