"""
Optional Dagster orchestration (pip install dagster dagster-webserver).

Same steps as run_pipeline.py expressed as software-defined assets, so
Dagster's UI gives you scheduling + asset lineage on top. The pipeline
works fine without Dagster — this file is the "buy" half of the
build-vs-buy decision: scheduling and asset lineage are commodity;
cross-source reconciliation (core/) is not, so that stays custom.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from dagster import asset, Definitions, ScheduleDefinition, define_asset_job
except ImportError:  # Dagster optional
    asset = None

if asset:
    from core.db import get_conn, apply_schema
    from core.entity_resolution import resolve_entities
    from core.reconciliation import reconcile
    from core.quality_checks import run_all
    from core.corrections import detect_corrections

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    @asset
    def raw_ingest():
        from ingestion import sample_mode  # swap to live_sources for production
        conn = get_conn()
        apply_schema(conn, os.path.join(ROOT, "db", "schema.sql"))
        n = sample_mode.insert_raw(conn, sample_mode.fetch())
        conn.close()
        return n

    @asset(deps=[raw_ingest])
    def entity_maps():
        conn = get_conn()
        result = resolve_entities(conn)
        conn.close()
        return result

    @asset(deps=[entity_maps])
    def canonical_tables():
        conn = get_conn()
        stats = reconcile(conn, os.path.join(ROOT, "config", "reconciliation_policy.yaml"))
        conn.close()
        return stats

    @asset(deps=[canonical_tables])
    def corrections_log():
        conn = get_conn()
        n = detect_corrections(conn)
        conn.close()
        return n

    @asset(deps=[canonical_tables])
    def quality_report():
        conn = get_conn()
        run_id, failures = run_all(conn)
        conn.close()
        return {"run_id": run_id, "failures": failures}

    nightly = ScheduleDefinition(
        job=define_asset_job("nightly_pipeline"),
        cron_schedule="0 7 * * *",  # 7am UTC: after West Coast games finish
    )

    defs = Definitions(
        assets=[raw_ingest, entity_maps, canonical_tables, corrections_log, quality_report],
        schedules=[nightly],
    )
