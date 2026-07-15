"""
Live source connectors. Both are written and shaped to land the exact
same raw-row format as sample_mode, so the rest of the pipeline does
not care which mode fed it.

>>> FILL IN YOURSELF (marked with TODO): API keys / endpoint choices.
Also verify each source's current endpoints, rate limits, and terms of
use before running against them — these change, and part of the
project's realism is treating every source as unreliable by design.

DECISION: each connector normalizes to the shared raw shape at the
edge, but the payload keeps the source's values untouched. Cleaning
happens in staging, never at ingest — otherwise you can't tell later
whether a weird value came from the source or from your own code.
"""
import os
import time
import json
import datetime as dt

import requests

REQUEST_TIMEOUT = 20
RETRY_ATTEMPTS = 3
RETRY_BACKOFF_S = 2.0

def _get_json(url, headers=None, params=None):
    """GET with basic retry/backoff. Rate limiting is per-source below."""
    last_err = None
    for attempt in range(RETRY_ATTEMPTS):
        try:
            resp = requests.get(url, headers=headers or {}, params=params or {},
                                timeout=REQUEST_TIMEOUT)
            if resp.status_code == 429:
                time.sleep(RETRY_BACKOFF_S * (attempt + 1) * 2)
                continue
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as e:  # noqa: PERF203
            last_err = e
            time.sleep(RETRY_BACKOFF_S * (attempt + 1))
    raise RuntimeError(f"GET {url} failed after {RETRY_ATTEMPTS} attempts: {last_err}")

# --------------------------------------------------------------------
# Source A: NBA official stats.
# Easiest path: `pip install nba_api` (community wrapper around the
# official stats endpoints; no key, but strict informal rate limits —
# sleep >= 0.75s between calls and set a browser-like User-Agent).
# --------------------------------------------------------------------
def fetch_nba_stats(game_date: str):
    """Return raw rows for all games on `game_date` (YYYY-MM-DD)."""
    try:
        from nba_api.stats.endpoints import scoreboardv2, boxscoretraditionalv2
    except ImportError as e:
        raise RuntimeError("pip install nba_api to use the live nba_stats source") from e

    rows = []
    sb = scoreboardv2.ScoreboardV2(game_date=game_date).get_normalized_dict()
    time.sleep(0.8)  # informal rate limit — do not hammer
    for game in sb.get("GameHeader", []):
        game_id = game["GAME_ID"]
        home, away = game["HOME_TEAM_ID"], game["VISITOR_TEAM_ID"]
        box = boxscoretraditionalv2.BoxScoreTraditionalV2(game_id=game_id).get_normalized_dict()
        time.sleep(0.8)
        team_abbr = {t["TEAM_ID"]: t["TEAM_ABBREVIATION"] for t in box.get("TeamStats", [])}
        for p in box.get("PlayerStats", []):
            if p.get("MIN") is None:
                continue  # DNP
            mins = p["MIN"]
            if isinstance(mins, str) and ":" in mins:   # "34:30" -> 34.5
                m, s = mins.split(":")
                mins = int(m) + int(s) / 60.0
            rows.append({
                "source": "nba_stats",
                "source_game_id": str(game_id),
                "source_player_id": str(p["PLAYER_ID"]),
                "source_team": p["TEAM_ABBREVIATION"],
                "game_date": game_date,
                "payload": {
                    "player_name": p["PLAYER_NAME"],
                    "team": p["TEAM_ABBREVIATION"],
                    "home_team": team_abbr.get(home, str(home)),
                    "away_team": team_abbr.get(away, str(away)),
                    "min": round(float(mins), 1),
                    "pts": p["PTS"], "reb": p["REB"], "ast": p["AST"],
                    "fgm": p["FGM"], "fga": p["FGA"], "fg3m": p["FG3M"],
                    "ftm": p["FTM"], "fta": p["FTA"],
                },
            })
    return rows

# --------------------------------------------------------------------
# Source B: ESPN public scoreboard/boxscore JSON.
# TODO: ESPN's public JSON endpoints are unofficial; verify the current
# URL shape before relying on it. If you prefer a keyed provider
# (e.g. a free sports-data API), set SPORTS_API_KEY in .env and swap
# the fetch below — keep the output shape identical.
# --------------------------------------------------------------------
ESPN_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
ESPN_SUMMARY = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary"

# TODO: only needed if you swap in a keyed provider:
SPORTS_API_KEY = os.environ.get("SPORTS_API_KEY", "")  # <-- fill in .env

def fetch_espn(game_date: str):
    """Return raw rows for all games on `game_date` (YYYY-MM-DD)."""
    yyyymmdd = game_date.replace("-", "")
    sb = _get_json(ESPN_SCOREBOARD, params={"dates": yyyymmdd})
    rows = []
    for event in sb.get("events", []):
        game_id = event["id"]
        comp = event["competitions"][0]
        teams = {c["homeAway"]: c["team"]["abbreviation"] for c in comp["competitors"]}
        summary = _get_json(ESPN_SUMMARY, params={"event": game_id})
        time.sleep(0.5)
        for team_block in summary.get("boxscore", {}).get("players", []):
            team = team_block["team"]["abbreviation"]
            for stat_group in team_block.get("statistics", []):
                keys = stat_group.get("keys", [])
                for athlete in stat_group.get("athletes", []):
                    if athlete.get("didNotPlay"):
                        continue
                    stats = dict(zip(keys, athlete.get("stats", [])))
                    def _i(k):
                        v = stats.get(k)
                        if v in (None, "", "--"):
                            return None
                        return int(str(v).split("-")[0])
                    fgm_fga = str(stats.get("fieldGoalsMade-fieldGoalsAttempted", "-")).split("-")
                    ftm_fta = str(stats.get("freeThrowsMade-freeThrowsAttempted", "-")).split("-")
                    fg3 = str(stats.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted", "-")).split("-")
                    rows.append({
                        "source": "espn",
                        "source_game_id": str(game_id),
                        "source_player_id": str(athlete["athlete"]["id"]),
                        "source_team": team,
                        "game_date": game_date,
                        "payload": {
                            "player_name": athlete["athlete"]["displayName"],
                            "team": team,
                            "home_team": teams.get("home"),
                            "away_team": teams.get("away"),
                            "min": float(stats.get("minutes") or 0),
                            "pts": int(stats.get("points") or 0),
                            "reb": int(stats.get("rebounds") or 0),
                            "ast": int(stats.get("assists") or 0),
                            "fgm": int(fgm_fga[0] or 0) if fgm_fga[0].isdigit() else None,
                            "fga": int(fgm_fga[1] or 0) if len(fgm_fga) > 1 and fgm_fga[1].isdigit() else None,
                            "fg3m": int(fg3[0] or 0) if fg3[0].isdigit() else None,
                            "ftm": int(ftm_fta[0] or 0) if ftm_fta[0].isdigit() else None,
                            "fta": int(ftm_fta[1] or 0) if len(ftm_fta) > 1 and ftm_fta[1].isdigit() else None,
                        },
                    })
    return rows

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
