"""
Sample mode: two synthetic sources with REALISTIC pathologies, so the
entire pipeline runs and demos with zero API keys / zero network.

Deliberately injected (this is the demo script):
  * name-format differences ('Nikola Jokić' vs 'Nikola Jokic',
    'Jalen Williams Jr.' vs 'Jalen Williams') -> entity resolution
  * minutes rounding differences (34.5 vs 35)   -> tolerance strategy
  * a REB disagreement (7 vs 8)                 -> precedence + soft flag
  * a PTS disagreement (24 vs 26) on ONE player -> agreement_required
    violation -> the row quarantines instead of silently picking
  * one internally-broken stat line in espn only (FGM > FGA)
    -> hard quality check catches it IF that source wins precedence
  * run 2 simulates a scorer's revision: nba_stats revises one
    player's REB two days later -> corrections pipeline fires
"""
import copy
import json

GAME_DATE = "2026-07-12"

def _line(name, team, mn, pts, reb, ast, fgm, fga, fg3m, ftm, fta, home, away):
    return {"player_name": name, "team": team, "min": mn, "pts": pts, "reb": reb,
            "ast": ast, "fgm": fgm, "fga": fga, "fg3m": fg3m, "ftm": ftm, "fta": fta,
            "home_team": home, "away_team": away}

# ---- Source A: nba_stats (official-leaning). game id 0022600999 ----
_NBA_STATS = [
    _line("Nikola Jokić",      "DEN", 34.5, 27, 12, 9, 10, 18, 1, 6, 7, "DEN", "OKC"),
    _line("Jamal Murray",      "DEN", 36.2, 24,  4, 6,  9, 20, 2, 4, 4, "DEN", "OKC"),
    _line("Aaron Gordon",      "DEN", 30.0, 14,  7, 2,  6, 11, 0, 2, 3, "DEN", "OKC"),
    _line("Peyton Watson",     "DEN", 22.8,  8,  3, 1,  3,  7, 1, 1, 2, "DEN", "OKC"),
    _line("Christian Braun",   "DEN", 27.1, 11,  5, 3,  4,  9, 1, 2, 2, "DEN", "OKC"),
    _line("Shai Gilgeous-Alexander", "OKC", 37.4, 33, 5, 7, 12, 24, 2, 7, 8, "DEN", "OKC"),
    _line("Jalen Williams Jr.","OKC", 33.0, 21,  6, 4,  8, 15, 2, 3, 4, "DEN", "OKC"),
    _line("Chet Holmgren",     "OKC", 29.6, 16, 10, 2,  6, 12, 1, 3, 3, "DEN", "OKC"),
    _line("Luguentz Dort",     "OKC", 28.3,  9,  4, 1,  3,  8, 2, 1, 1, "DEN", "OKC"),
    _line("Isaiah Hartenstein","OKC", 24.9,  6,  9, 3,  3,  5, 0, 0, 1, "DEN", "OKC"),
]

# ---- Source B: espn. Same game, id 401700123, with pathologies ----
def _espn_from(nba):
    espn = copy.deepcopy(nba)
    for row in espn:
        # accent folding difference
        if row["player_name"] == "Nikola Jokić":
            row["player_name"] = "Nikola Jokic"
            row["reb"] = 13                       # REB disagreement -> precedence, soft flag
        # suffix difference
        if row["player_name"] == "Jalen Williams Jr.":
            row["player_name"] = "Jalen Williams"
        # minutes rounding on everyone (espn rounds to integers)
        row["min"] = round(row["min"])
        # PTS disagreement -> agreement_required violation -> quarantine
        if row["player_name"] == "Jamal Murray":
            row["pts"] = 26                       # nba_stats says 24
            row["ftm"] = 6                        # keeps espn's own line internally consistent
        # internally-broken line only in espn (FGM > FGA)
        if row["player_name"] == "Luguentz Dort":
            row["fga"] = 2                        # fgm=3 > fga=2
    return espn

_ESPN = _espn_from(_NBA_STATS)

def _rows(source, game_id, lines):
    return [
        {
            "source": source,
            "source_game_id": game_id,
            "source_player_id": f"{source}:{l['player_name']}",
            "source_team": l["team"],
            "game_date": GAME_DATE,
            "payload": l,
        }
        for l in lines
    ]

def fetch(run_number: int = 1):
    """Return raw rows for both sources. run 2 = the scorer's revision."""
    nba = copy.deepcopy(_NBA_STATS)
    if run_number >= 2:
        for l in nba:
            if l["player_name"] == "Nikola Jokić":
                l["reb"] = 11                     # official revision: 12 -> 11
    return _rows("nba_stats", "0022600999", nba) + _rows("espn", "401700123", _ESPN)

def insert_raw(conn, rows):
    with conn.cursor() as cur:
        for r in rows:
            cur.execute(
                """INSERT INTO raw_player_game
                   (source, source_game_id, source_player_id, source_team, game_date, payload)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (r["source"], r["source_game_id"], r["source_player_id"],
                 r["source_team"], r["game_date"], json.dumps(r["payload"])),
            )
    conn.commit()
    return len(rows)
