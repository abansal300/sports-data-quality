"""Observability dashboard.  streamlit run dashboard/app.py"""
import os
import sys

import pandas as pd
import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.db import get_conn, dict_rows
from core.corrections import correction_rate_by_source

st.set_page_config(page_title="Sports Data Quality & Lineage", layout="wide")
st.title("Cross-Source Sports Data Quality & Lineage")

conn = get_conn()

tab_quality, tab_disagree, tab_lineage, tab_quarantine, tab_corrections = st.tabs(
    ["Quality checks", "Source disagreements", "Lineage explorer", "Quarantine", "Corrections"]
)

with tab_quality:
    st.subheader("Latest quality run")
    runs = dict_rows(conn, "SELECT DISTINCT run_id, MAX(created_at) t FROM quality_results GROUP BY run_id ORDER BY t DESC LIMIT 1")
    if runs:
        run_id = runs[0]["run_id"]
        df = pd.DataFrame(dict_rows(conn,
            "SELECT check_name, severity, status, target_row_id, details FROM quality_results WHERE run_id=%s ORDER BY status DESC, severity",
            (run_id,)))
        fails = df[df.status == "fail"]
        c1, c2, c3 = st.columns(3)
        c1.metric("Checks run", df.check_name.nunique())
        c2.metric("Hard failures", int((fails.severity == "hard").sum()))
        c3.metric("Soft failures", int((fails.severity == "soft").sum()))
        st.dataframe(df, use_container_width=True)
    else:
        st.info("No quality runs yet — run the pipeline first.")

with tab_disagree:
    st.subheader("Fields where sources disagreed")
    df = pd.DataFrame(dict_rows(conn, """
        SELECT lf.canonical_row_id, cp.display_name AS player, lf.field_name,
               STRING_AGG(DISTINCT lf.source || ' = ' || COALESCE(lf.source_value,'∅'), ' | ') AS values,
               MAX(lf.rule_applied) AS rule
        FROM lineage_field lf
        JOIN core_player_game cpg ON cpg.id = lf.canonical_row_id
        JOIN canonical_player cp USING (canonical_player_id)
        WHERE lf.canonical_table='core_player_game'
        GROUP BY 1,2,3 HAVING COUNT(DISTINCT lf.source_value) > 1
        ORDER BY player, field_name
    """))
    st.dataframe(df, use_container_width=True) if len(df) else st.success("Sources fully agree.")

with tab_lineage:
    st.subheader("Trace any canonical value to its sources")
    players = dict_rows(conn, """
        SELECT DISTINCT cp.canonical_player_id, cp.display_name
        FROM canonical_player cp JOIN core_player_game cpg USING (canonical_player_id)
        ORDER BY display_name""")
    if players:
        pick = st.selectbox("Player", players, format_func=lambda p: p["display_name"])
        df = pd.DataFrame(dict_rows(conn, """
            SELECT lf.field_name, lf.source, lf.source_value, lf.chosen, lf.rule_applied,
                   cpg.version, cpg.is_current
            FROM lineage_field lf
            JOIN core_player_game cpg ON cpg.id = lf.canonical_row_id
            WHERE cpg.canonical_player_id = %s
            ORDER BY cpg.version DESC, lf.field_name, lf.source""",
            (pick["canonical_player_id"],)))
        st.dataframe(df, use_container_width=True)
        st.caption("`chosen = true` is the value that made it into canonical; `rule_applied` is why.")

with tab_quarantine:
    st.subheader("Quarantined rows (hard failures & agreement violations)")
    df = pd.DataFrame(dict_rows(conn,
        "SELECT id, reason, payload, created_at, resolved FROM quarantine ORDER BY created_at DESC"))
    st.dataframe(df, use_container_width=True) if len(df) else st.success("Quarantine is empty.")

with tab_corrections:
    st.subheader("Post-hoc corrections by source")
    rates = pd.DataFrame(correction_rate_by_source(conn))
    if len(rates):
        st.dataframe(rates, use_container_width=True)
    df = pd.DataFrame(dict_rows(conn,
        "SELECT source, natural_key, field_name, old_value, new_value, detected_at FROM corrections ORDER BY detected_at DESC"))
    st.dataframe(df, use_container_width=True) if len(df) else st.info("No corrections detected yet — re-run ingest after data changes (sample: --run 2).")

conn.close()
