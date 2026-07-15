# Cross-Source Sports Data Quality & Lineage Platform

Ingests the same NBA games from two independent sources, reconciles their
disagreements with a config-driven policy, validates the result against
domain rules, and can trace any canonical value back to exactly which
source and rule produced it — including when a stat gets revised days later.

Built because sources genuinely disagree about the same games, and data
genuinely mutates after the fact. Those two problems are the entire reason
data-quality and lineage systems exist.

## Quickstart (zero API keys — sample mode)

```bash
# 1. Postgres (or use your own; see .env.example)
docker compose up -d db

# 2. Deps
pip install -r requirements.txt

# 3. First ingest: two sources, deliberate disagreements
python -m pipeline.run_pipeline --mode sample

# 4. The scorer's revision, two days later
python -m pipeline.run_pipeline --mode sample --run 2

# 5. Look at everything
streamlit run dashboard/app.py

# tests
python -m pytest tests/
```

## What to look at (the demo script)

Sample mode injects realistic pathologies. After the two runs above:

| What happened | Where to see it |
|---|---|
| `Nikola Jokić` (nba_stats) and `Nikola Jokic` (espn) resolved to ONE player; same for `Jalen Williams Jr.`/`Jalen Williams` | Lineage explorer — one player, two sources |
| Minutes rounding differences resolved by `tolerance`, official source preferred | Lineage explorer: `min` rows, `chosen` flags |
| REB disagreement (12 vs 13) resolved by `precedence`, flagged soft | Source disagreements tab |
| PTS disagreement (24 vs 26) on Jamal Murray — `agreement_required` violated → row **quarantined**, not silently resolved | Quarantine tab |
| An internally broken espn stat line (FGM > FGA) — caught at reconciliation by the FGA agreement rule *before* the quality check even saw it (defense in depth) | Quarantine tab |
| Team minutes ≪ 240 → the completeness check notices the 5-man sample rosters are incomplete box scores | Quality checks tab (soft fail) |
| Run 2: official source revises Jokić's REB 12→11 → correction logged, canonical row versioned v1→v2, old version kept | Corrections tab + Lineage explorer (`version`, `is_current`) |

## Live mode

```bash
cp .env.example .env        # fill in what you need
pip install nba_api
python -m pipeline.run_pipeline --mode live --date 2026-07-12
```

`ingestion/live_sources.py` has two connectors shaped to land the exact
same raw format as sample mode. **Verify current endpoints, rate limits,
and terms for each source before running** — they change, and treating
every source as unreliable is part of the design. `TODO` markers show
where a key goes if you swap in a keyed provider.

## Architecture

```
sources (2x) ──> raw (append-only) ──> staging (typed views / dbt)
                                 └──> corrections (diff latest 2 ingests)
staging ──> entity resolution (crosswalk + manual_override)
        ──> reconciliation engine (YAML policy)  ──> canonical (versioned)
                     │                                    │
                     └──> lineage_field (captured         └──> quality checks
                          AT decision time)                    hard → quarantine + demote
                                                               soft → warn
dashboard (Streamlit) reads all of it · Dagster defs optional (pipeline/dagster_defs.py)
```

## The decisions (interview index)

Every `DECISION:` comment in the code marks a defensible design choice.
The map:

| Decision | Where | The short version |
|---|---|---|
| Deterministic matching + override table, not fuzzy | `core/entity_resolution.py` | fuzzy matches can't be audited; residual hard cases get a human note |
| Per-field, config-driven conflict policy | `config/reconciliation_policy.yaml` | pts=agreement_required (a diff means someone's wrong); min=tolerance (rounding is legit); reb=precedence (scorer of record) |
| Quarantine instead of silently picking a winner | `core/reconciliation.py` | picking silently launders an error into "truth" |
| Lineage captured at reconciliation time | `core/reconciliation.py` | only the engine knows *why* a value won; re-deriving later loses that |
| Field-level lineage granularity | `db/schema.sql` | coarse enough to be cheap, fine enough to explain any value |
| Hard vs soft severity, quarantine + demote | `core/quality_checks.py` | hard = row is meaningless/provably wrong; soft = likely artifact |
| Versioned canonical rows, never overwrite | `db/schema.sql` | reproducibility = knowing what a value WAS when downstream used it |
| Corrections at raw layer, versions at canonical layer | `core/corrections.py` | "which source revises?" and "when did our truth change?" are different questions |
| Clean in staging, never at ingest | `ingestion/live_sources.py` | else you can't tell source weirdness from your own bugs |
| Buy dbt/Dagster for the commodity layer, build reconciliation | `pipeline/dagster_defs.py`, `dbt_project/` | tools stop exactly where cross-source reconciliation starts |

## Make it yours (do these before putting it on a resume)

This repo is a working scaffold. The depth only counts if you own it:

1. **Rebuild `resolve_field()` from scratch** without looking, then diff
   against the original. It's ~50 lines. If you can't, you don't own the
   crux of the project yet.
2. **Fix the quarantine dedup bug** (left in deliberately): re-running the
   pipeline re-inserts the same unresolved conflicts into `quarantine`
   every run. Decide the right idempotency key and implement it.
3. **Migrate staging fully to dbt**: move parsing out of the schema.sql
   views into `dbt_project/models/staging/`, add tests, retire the views.
4. **Add a third source.** Watch what breaks — the policy assumes two-ish
   sources in places. Generalizing it is a real design exercise.
5. **Change the policy and predict the outcome** before running: make
   `reb` agreement_required — which rows quarantine? Check yourself.
6. Then: alerting on hard failures, statistical anomaly detection,
   incremental live backfill.

## Layout

```
config/reconciliation_policy.yaml   the conflict policy (the design artifact)
db/schema.sql                       all layers: raw→staging→canonical + lineage/quality/corrections
ingestion/sample_mode.py            zero-key demo data with injected pathologies
ingestion/live_sources.py           nba_stats + espn connectors (keys/TODOs marked)
core/entity_resolution.py           crosswalk + manual overrides
core/reconciliation.py              THE CRUX: policy engine + lineage capture
core/quality_checks.py              pluggable checks, hard/soft, quarantine
core/corrections.py                 post-hoc mutation detection + per-source rates
pipeline/run_pipeline.py            end-to-end runner
pipeline/dagster_defs.py            optional orchestration (assets + nightly schedule)
dashboard/app.py                    Streamlit observability
dbt_project/                        staging models + tests (Phase 1 hardening path)
tests/                              policy engine + normalization unit tests
```
