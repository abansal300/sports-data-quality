"""Unit tests for the policy engine — the logic worth locking down."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.reconciliation import resolve_field
from core.entity_resolution import normalize_name

POLICY = {
    "source_order": ["nba_stats", "espn"],
    "fields": {
        "pts": {"strategy": "agreement_required", "tolerance": 0},
        "min": {"strategy": "tolerance", "tolerance": 1.0, "prefer": "nba_stats"},
        "reb": {"strategy": "precedence"},
    },
    "default": {"strategy": "precedence"},
}

def test_agreement_required_quarantines_on_conflict():
    src, val, rule, verdict = resolve_field("pts", {"nba_stats": 24, "espn": 26}, POLICY)
    assert verdict == "quarantine" and src is None and val is None

def test_agreement_required_passes_when_equal():
    src, val, rule, verdict = resolve_field("pts", {"nba_stats": 24, "espn": 24}, POLICY)
    assert verdict == "ok" and val == 24

def test_tolerance_within_prefers_configured_source():
    src, val, rule, verdict = resolve_field("min", {"nba_stats": 34.5, "espn": 35}, POLICY)
    assert src == "nba_stats" and val == 34.5 and verdict == "soft_disagreement"

def test_tolerance_exceeded_flags_loudly():
    src, val, rule, verdict = resolve_field("min", {"nba_stats": 30.0, "espn": 38}, POLICY)
    assert verdict == "soft_disagreement" and "tolerance_exceeded" in rule

def test_precedence_picks_first_and_flags_disagreement():
    src, val, rule, verdict = resolve_field("reb", {"nba_stats": 12, "espn": 13}, POLICY)
    assert src == "nba_stats" and val == 12 and verdict == "soft_disagreement"

def test_single_source_passes_through():
    src, val, rule, verdict = resolve_field("reb", {"espn": 9}, POLICY)
    assert src == "espn" and val == 9 and verdict == "ok"

def test_no_data():
    src, val, rule, verdict = resolve_field("reb", {}, POLICY)
    assert val is None and verdict == "ok"

def test_default_strategy_for_unlisted_field():
    src, val, rule, verdict = resolve_field("fta", {"nba_stats": 5, "espn": 5}, POLICY)
    assert val == 5 and verdict == "ok"

def test_normalize_name_folds_accents_and_suffixes():
    assert normalize_name("Nikola Jokić") == normalize_name("nikola jokic")
    assert normalize_name("Jalen Williams Jr.") == normalize_name("Jalen Williams")
    assert normalize_name("P.J. Washington") == normalize_name("p j washington")
