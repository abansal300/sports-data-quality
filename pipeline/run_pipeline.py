"""
End-to-end pipeline runner.

  python -m pipeline.run_pipeline --mode sample            # first ingest
  python -m pipeline.run_pipeline --mode sample --run 2    # scorer's revision -> corrections
  python -m pipeline.run_pipeline --mode live --date 2026-07-12

Flow: ensure schema -> ingest -> entity resolution -> reconcile
      (+ lineage + quarantine) -> detect corrections -> quality checks.
Dagster wrapper in pipeline/dagster_defs.py orchestrates these same
steps as assets if you want scheduling + asset lineage UI.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.db import get_conn, apply_schema
from core.entity_resolution import resolve_entities
from core.reconciliation import reconcile
from core.quality_checks import run_all
from core.corrections import detect_corrections, correction_rate_by_source

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["sample", "live"], default="sample")
    ap.add_argument("--run", type=int, default=1, help="sample mode: run 2 injects the revision")
    ap.add_argument("--date", default=None, help="live mode: YYYY-MM-DD")
    args = ap.parse_args()

    conn = get_conn()
    apply_schema(conn, os.path.join(ROOT, "db", "schema.sql"))
    print("schema: ok")

    # ---- ingest ----
    if args.mode == "sample":
        from ingestion import sample_mode
        n = sample_mode.insert_raw(conn, sample_mode.fetch(run_number=args.run))
    else:
        from ingestion import live_sources
        if not args.date:
            ap.error("--date required in live mode")
        rows = live_sources.fetch_nba_stats(args.date) + live_sources.fetch_espn(args.date)
        n = live_sources.insert_raw(conn, rows)
    print(f"ingest: {n} raw rows ({args.mode})")

    # ---- entity resolution ----
    er = resolve_entities(conn)
    if er["unresolved"]:
        print(f"entity resolution: {len(er['unresolved'])} UNRESOLVED -> add manual_override rows:")
        for u in er["unresolved"]:
            print(f"  {u}")
    if er["single_source_players"]:
        print(f"entity resolution: {len(er['single_source_players'])} single-source players (check for failed matches):")
        for s in er["single_source_players"]:
            print(f"  {s['name']}  (only in {s['sources']})")

    # ---- reconcile ----
    stats = reconcile(conn, os.path.join(ROOT, "config", "reconciliation_policy.yaml"))
    print(f"reconcile: promoted={stats['promoted']} unchanged={stats['unchanged']} "
          f"quarantined={stats['quarantined']} lineage_rows={stats['lineage_rows']}")

    # ---- corrections ----
    n_corr = detect_corrections(conn)
    print(f"corrections: {n_corr} field-level corrections detected")
    for r in correction_rate_by_source(conn):
        print(f"  {r['source']}: {r['corrections']} corrections / {r['rows']} rows (rate {r['rate']})")

    # ---- quality ----
    run_id, failures = run_all(conn)
    print(f"quality run {run_id}:")
    for name, nf in failures.items():
        marker = "FAIL" if nf else "pass"
        print(f"  {marker:4}  {name}: {nf} failure(s)")

    conn.close()
    print("done. dashboard: streamlit run dashboard/app.py")

if __name__ == "__main__":
    main()
