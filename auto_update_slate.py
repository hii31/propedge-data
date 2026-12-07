"""
PropEdge V6 Live NBA Data Updater
Fixes & Upgrades:
  1. Includes TODAY'S completed games (range 0..21) so finished games today immediately show stats!
  2. Pulls Today's Games (LIVE / TODAY / DONE with live/final scores) + TOMORROW'S full NBA schedule.
  3. Pulls Live NBA Injuries (OUT / DOUBTFUL / QUESTIONABLE / DTD) from ESPN.
  4. Calculates Opponent Defense vs. Position (DvP) for BOTH Today and Tomorrow + 5-zone shot heat map.
  5. Optional Live Odds (The Odds API) + Optional 1-Click GitHub Auto-Push to hii31/propedge-data.
"""

from __future__ import annotations

import os
import json
import math
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

CONFIG_PATH = Path("config.json")
OUTPUT_PATH = Path("slate.json")
CURRENT_SEASON = "2026-27"
DAYS_BACK_FOR_ESPN = 35

GITHUB_OWNER = "hii31"
GITHUB_REPO = "propedge-data"
GITHUB_FILE_PATH = "slate.json"

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

TEAM_NAME_TO_ABBR = {
    "Atlanta Hawks": "ATL", "Boston Celtics": "BOS", "Brooklyn Nets": "BKN",
    "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI", "Cleveland Cavaliers": "CLE",
    "Dallas Mavericks": "DAL", "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
    "Golden State Warriors": "GSW", "Houston Rockets": "HOU", "Indiana Pacers": "IND",
    "LA Clippers": "LAC", "Los Angeles Clippers": "LAC", "Los Angeles Lakers": "LAL",
    "Memphis Grizzlies": "MEM", "Miami Heat": "MIA", "Milwaukee Bucks": "MIL",
    "Minnesota Timberwolves": "MIN", "New Orleans Pelicans": "NOP", "New York Knicks": "NYK",
    "Oklahoma City Thunder": "OKC", "Orlando Magic": "ORL", "Philadelphia 76ers": "PHI",
    "Phoenix Suns": "PHX", "Portland Trail Blazers": "POR", "Sacramento Kings": "SAC",
    "San Antonio Spurs": "SAS", "Toronto Raptors": "TOR", "Utah Jazz": "UTA",
    "Washington Wizards": "WAS",
}

ESPN_ABBR_NORMALIZE = {
    "GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS",
    "UTAH": "UTA", "WSH": "WAS", "PHO": "PHX",
}

ODDS_MARKET_MAP = {
    "player_points": "PTS",
    "player_rebounds": "REB",
    "player_assists": "AST",
    "player_threes": "THREES",
}


def norm_abbr(abbr: str) -> str:
    a = (abbr or "").upper().strip()
    return ESPN_ABBR_NORMALIZE.get(a, a)


def norm_pos(pos: str) -> str:
    p = (pos or "G").upper().strip()
    if p in ("PG", "SG", "SF", "PF", "C"):
        return p
    if p == "G":
        return "PG"
    return "SF"


def load_config() -> dict[str, str]:
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass
    return {}


def save_config(cfg: dict[str, str]) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def load_or_prompt_api_key() -> str:
    key = os.environ.get("ODDS_API_KEY", "").strip()
    if key:
        print("Loaded ODDS_API_KEY from GitHub Secrets.")
    else:
        print("No ODDS_API_KEY secret set — using 10-game averages as default lines.")
    return key


def round_half(value: float) -> float:
    return max(0.5, math.floor(value) + 0.5)


def normalize_name(name: str) -> str:
    cleaned = name.lower().replace(".", "").replace("'", "").replace("-", " ")
    for suffix in (" jr", " sr", " iii", " ii", " iv"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
    return " ".join(cleaned.split())


def _parse_espn_board(date_str: str | None, is_tomorrow: bool) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    url = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
    params = {"dates": date_str} if date_str else {}
    games_out: list[dict[str, Any]] = []
    team_map: dict[str, dict[str, str]] = {}
    try:
        resp = requests.get(url, headers=BROWSER_HEADERS, params=params, timeout=15)
        resp.raise_for_status()
        for ev in resp.json().get("events", []):
            comps = ev.get("competitions", [])
            if not comps:
                continue
            competitors = comps[0].get("competitors", [])
            home_obj = next((c for c in competitors if c.get("homeAway") == "home"), None)
            away_obj = next((c for c in competitors if c.get("homeAway") == "away"), None)
            if not home_obj or not away_obj:
                continue
            home = norm_abbr(home_obj["team"]["abbreviation"])
            away = norm_abbr(away_obj["team"]["abbreviation"])
            home_score = str(home_obj.get("score", "0"))
            away_score = str(away_obj.get("score", "0"))
            st_type = ev.get("status", {}).get("type", {})
            st_state = st_type.get("state", "pre")
            short_detail = str(st_type.get("shortDetail", "Scheduled")).strip()

            if is_tomorrow:
                bucket = "TOMORROW"
                score_text = f"{away} @ {home}"
            elif st_state == "in":
                bucket = "LIVE"
                score_text = f"{away} {away_score} - {home_score} {home}"
            elif st_state == "post":
                bucket = "DONE"
                score_text = f"{away} {away_score} - {home_score} {home}"
            else:
                bucket = "TODAY"
                score_text = f"{away} @ {home}"

            game_id = str(ev.get("id", f"{away}_{home}"))
            matchup_label = f"{home} vs {away}"
            games_out.append(
                {
                    "id": game_id,
                    "matchup": matchup_label,
                    "homeTeam": home,
                    "awayTeam": away,
                    "statusText": short_detail,
                    "scoreText": score_text,
                    "bucket": bucket,
                }
            )
            team_map[home] = {
                "matchup": f"{home} vs {away}",
                "opponent": away,
                "gameTime": short_detail,
                "bucket": bucket,
            }
            team_map[away] = {
                "matchup": f"{away} @ {home}",
                "opponent": home,
                "gameTime": short_detail,
                "bucket": bucket,
            }
    except Exception as exc:
        print(f"      Warning: Schedule fetch issue ({exc}).")
    return games_out, team_map


def fetch_today_and_tomorrow_schedules() -> tuple[list[dict[str, Any]], dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    print("\n[1/4] Fetching Today's (Live/Upcoming/Final) & Tomorrow's NBA schedules...")
    today_games, today_map = _parse_espn_board(None, is_tomorrow=False)

    # Determine NBA tomorrow date (US Eastern-aligned via UTC - 5h + 1 day)
    us_now = datetime.now(timezone.utc) - timedelta(hours=5)
    tmr_str = (us_now + timedelta(days=1)).strftime("%Y%m%d")
    tmr_games, tmr_map = _parse_espn_board(tmr_str, is_tomorrow=True)

    # Deduplicate by game id in case of midnight rollover
    seen_ids = {g["id"] for g in today_games}
    combined_games = today_games + [g for g in tmr_games if g["id"] not in seen_ids]
    print(f"      Found {len(today_games)} games today + {len(tmr_games)} games tomorrow.")
    return combined_games, today_map, tmr_map


def fetch_espn_injuries() -> dict[str, str]:
    url = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
    print("\n[2/4] Fetching live NBA injury report from ESPN...")
    injuries: dict[str, str] = {}
    try:
        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=15)
        resp.raise_for_status()
        for team_block in resp.json().get("injuries", []):
            for item in team_block.get("injuries", []):
                ath = item.get("athlete", {})
                name = normalize_name(str(ath.get("displayName", "")))
                status_raw = str(item.get("status", "")).upper().strip()
                if not name or not status_raw:
                    continue
                if "OUT" in status_raw:
                    tag = "OUT"
                elif "DOUBT" in status_raw:
                    tag = "DOUBTFUL"
                elif "QUEST" in status_raw:
                    tag = "QUESTIONABLE"
                elif "DAY" in status_raw:
                    tag = "DTD"
                else:
                    tag = status_raw[:12]
                injuries[name] = tag
        print(f"      Loaded {len(injuries)} active NBA injury listings.")
    except Exception as exc:
        print(f"      Warning: Could not fetch injury report ({exc}).")
    return injuries


def _fetch_espn_day_events(date_str: str) -> list[tuple[str, str, str, str, str]]:
    url = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
    try:
        r = requests.get(url, headers=BROWSER_HEADERS, params={"dates": date_str}, timeout=12)
        r.raise_for_status()
        events = r.json().get("events", [])
        date_label = datetime.strptime(date_str, "%Y%m%d").strftime("%b %d")
        out = []
        for ev in events:
            if not ev.get("status", {}).get("type", {}).get("completed", False):
                continue
            comps = ev.get("competitions", [])
            if not comps:
                continue
            competitors = comps[0].get("competitors", [])
            home = next((norm_abbr(c["team"]["abbreviation"]) for c in competitors if c.get("homeAway") == "home"), "")
            away = next((norm_abbr(c["team"]["abbreviation"]) for c in competitors if c.get("homeAway") == "away"), "")
            if ev.get("id") and home and away:
                out.append((str(ev["id"]), date_str, date_label, home, away))
        return out
    except Exception:
        return []


def _classify_espn_shot(play: dict[str, Any]) -> str | None:
    text = str(play.get("text", "")).lower()
    if "free throw" in text:
        return None
    is_three = "three point" in text or "3-pt" in text or "3pt" in text
    coord = play.get("coordinate") or {}
    x = coord.get("x")
    y = coord.get("y")
    if x is not None and y is not None:
        try:
            fx = float(x)
            fy = float(y)
            if is_three:
                if fy <= 14.0 and fx < 15.0:
                    return "leftCorner3"
                if fy <= 14.0 and fx > 35.0:
                    return "rightCorner3"
                return "top3"
            if math.hypot(fx - 25.0, fy - 4.0) <= 10.5 or any(k in text for k in ("layup", "dunk", "hook", "tip")):
                return "paint"
            return "midRange"
        except Exception:
            pass
    if is_three:
        return "top3"
    if any(k in text for k in ("layup", "dunk", "hook", "driving")):
        return "paint"
    return "midRange"


def _fetch_espn_boxscore(event_info: tuple[str, str, str, str, str]) -> dict[str, Any]:
    event_id, date_str, date_label, home_abbr, away_abbr = event_info
    url = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary"
    try:
        r = requests.get(url, headers=BROWSER_HEADERS, params={"event": event_id}, timeout=14)
        r.raise_for_status()
        data = r.json()
        team_blocks = data.get("boxscore", {}).get("players", [])
        entries: list[dict[str, Any]] = []

        for tb in team_blocks:
            team_abbr = norm_abbr(tb.get("team", {}).get("abbreviation", ""))
            is_home = team_abbr == home_abbr
            opponent = away_abbr if is_home else home_abbr
            stats_list = tb.get("statistics", [])
            if not stats_list:
                continue
            labels = [lbl.upper() for lbl in stats_list[0].get("labels", [])]
            idx = {lbl: i for i, lbl in enumerate(labels)}
            if "PTS" not in idx or "REB" not in idx or "AST" not in idx:
                continue

            for ath_row in stats_list[0].get("athletes", []):
                if ath_row.get("didNotPlay"):
                    continue
                vals = ath_row.get("stats", [])
                if len(vals) <= max(idx["PTS"], idx["REB"], idx["AST"]):
                    continue
                ath = ath_row.get("athlete", {})
                aid = str(ath.get("id", "")).strip()
                name = str(ath.get("displayName", "")).strip()
                pos = norm_pos(str(ath.get("position", {}).get("abbreviation", "SF") or "SF"))
                headshot = (
                    ath.get("headshot", {}).get("href")
                    or (f"https://a.espncdn.com/i/headshots/nba/players/full/{aid}.png" if aid else "")
                )
                if not aid or not name:
                    continue

                def parse_int(label: str) -> int:
                    if label not in idx:
                        return 0
                    raw = str(vals[idx[label]]).strip()
                    if not raw or raw == "--":
                        return 0
                    try:
                        return int(round(float(raw)))
                    except Exception:
                        return 0

                def parse_made(label: str) -> int:
                    if label not in idx:
                        return 0
                    raw = str(vals[idx[label]]).strip()
                    if "-" in raw:
                        raw = raw.split("-")[0]
                    try:
                        return int(raw)
                    except Exception:
                        return 0

                minutes = parse_int("MIN")
                if minutes <= 0:
                    continue

                entries.append(
                    {
                        "id": f"espn_{aid}",
                        "headshotUrl": headshot,
                        "name": name,
                        "team": team_abbr,
                        "opponent": opponent,
                        "position": pos,
                        "dateStr": date_str,
                        "log": {
                            "date": date_label,
                            "opponent": opponent,
                            "isHome": is_home,
                            "minutes": minutes,
                            "pts": parse_int("PTS"),
                            "reb": parse_int("REB"),
                            "ast": parse_int("AST"),
                            "threes": parse_made("3PT"),
                        },
                    }
                )

        shot_counts: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
        for play in data.get("plays", []):
            if not play.get("shootingPlay"):
                continue
            zone = _classify_espn_shot(play)
            if not zone:
                continue
            participants = play.get("participants") or []
            if not participants:
                continue
            shooter_id = str(participants[0].get("athlete", {}).get("id", "")).strip()
            if not shooter_id:
                continue
            shot_counts[f"espn_{shooter_id}"][zone][1] += 1
            if play.get("scoringPlay"):
                shot_counts[f"espn_{shooter_id}"][zone][0] += 1

        return {"entries": entries, "shots": shot_counts}
    except Exception:
        return {"entries": [], "shots": {}}


def fetch_espn_analytics(days_back: int = DAYS_BACK_FOR_ESPN) -> tuple[list[dict[str, Any]], dict[str, dict[str, dict[str, int]]]]:
    """Pulls full-season ESPN box scores (since 2026-10-20) for accurate team DvP + last 35 days for player L15 & ShotZones."""
    today = datetime.now(timezone.utc)
    season_start = datetime(2026, 10, 20, tzinfo=timezone.utc)
    full_season_days = max(days_back, min(180, (today - season_start).days))
    date_strs = [(today - timedelta(days=d)).strftime("%Y%m%d") for d in range(0, full_season_days + 1)]
    recent_cutoff = (today - timedelta(days=14)).strftime("%Y%m%d")
    shot_cutoff = (today - timedelta(days=28)).strftime("%Y%m%d")
    print(f"\n[3/4] Fetching full-season ({full_season_days}d) ESPN box scores for team defense & L15 logs...")

    ordered_events: list[tuple[str, str, str, str, str]] = []
    seen_ev_ids: set[str] = set()
    with ThreadPoolExecutor(max_workers=10) as pool:
        for evs in pool.map(_fetch_espn_day_events, date_strs):
            for ev in evs:
                if ev[0] not in seen_ev_ids:
                    seen_ev_ids.add(ev[0])
                    ordered_events.append(ev)

    print(f"      Found {len(ordered_events)} season games. Downloading box scores...")
    with ThreadPoolExecutor(max_workers=12) as pool:
        box_results = list(pool.map(_fetch_espn_boxscore, ordered_events))

    by_player: dict[str, list[dict[str, Any]]] = defaultdict(list)
    last_game_date: dict[str, str] = {}
    meta: dict[str, dict[str, str]] = {}
    agg_shots: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    dvp_season_raw: dict[str, dict[str, dict[str, list[float]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    dvp_recent_raw: dict[str, dict[str, dict[str, list[float]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))

    for res in box_results:
        game_opp_pos: dict[tuple[str, str], dict[str, float]] = defaultdict(lambda: defaultdict(float))
        game_date_str = ""
        for item in res["entries"]:
            pid = item["id"]
            game_date_str = item["dateStr"]
            if pid not in meta:
                meta[pid] = {
                    "name": item["name"],
                    "team": item["team"],
                    "position": item["position"],
                    "headshotUrl": item["headshotUrl"],
                }
                last_game_date[pid] = item["dateStr"]
            if len(by_player[pid]) < 15:
                by_player[pid].append(item["log"])

            log = item["log"]
            raw_p = (item["position"] or "").upper().strip()
            # Split generic G/F evenly across PG/SG or SF/PF instead of dumping all into PG/SF
            pos_weights = (
                [("PG", 0.5), ("SG", 0.5)] if raw_p == "G"
                else [("SF", 0.5), ("PF", 0.5)] if raw_p == "F"
                else [("SG", 0.5), ("SF", 0.5)] if raw_p in ("GF", "FG")
                else [("PF", 0.5), ("C", 0.5)] if raw_p in ("FC", "CF")
                else [(raw_p if raw_p in ("PG", "SG", "SF", "PF", "C") else "SF", 1.0)]
            )
            for npos, wt in pos_weights:
                key = (item["opponent"], npos)
                game_opp_pos[key]["PTS"] += log["pts"] * wt
                game_opp_pos[key]["REB"] += log["reb"] * wt
                game_opp_pos[key]["AST"] += log["ast"] * wt
                game_opp_pos[key]["THREES"] += log["threes"] * wt
                game_opp_pos[key]["PRA"] += (log["pts"] + log["reb"] + log["ast"]) * wt

        for (opp, pos), totals in game_opp_pos.items():
            for m_key, val in totals.items():
                dvp_season_raw[opp][pos][m_key].append(val)
                if game_date_str >= recent_cutoff:
                    dvp_recent_raw[opp][pos][m_key].append(val)

        if not game_date_str or game_date_str >= shot_cutoff:
            for pid, zmap in res["shots"].items():
                for z, (m, a) in zmap.items():
                    agg_shots[pid][z][0] += m
                    agg_shots[pid][z][1] += a

    # Blend 70% full-season DvP + 30% recent 14-day DvP before ranking 1..30
    dvp_ranks: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(dict))
    for pos in ("PG", "SG", "SF", "PF", "C"):
        for m in ("PTS", "REB", "AST", "THREES", "PRA"):
            blended_avgs = []
            for team, pmap in dvp_season_raw.items():
                s_vals = pmap[pos][m]
                if not s_vals:
                    continue
                s_avg = sum(s_vals) / len(s_vals)
                r_vals = dvp_recent_raw[team][pos][m]
                r_avg = (sum(r_vals) / len(r_vals)) if r_vals else s_avg
                blended = 0.70 * s_avg + 0.30 * r_avg
                blended_avgs.append((team, blended))
            blended_avgs.sort(key=lambda x: x[1])
            total_teams = max(1, len(blended_avgs))
            for rank_i, (team, _) in enumerate(blended_avgs, 1):
                dvp_ranks[team][pos][m] = max(1, min(30, int(round((rank_i / total_teams) * 30))))

    today_dt = datetime.now(timezone.utc).date()
    players = []
    for pid, logs in by_player.items():
        if not logs:
            continue
        rest_tag = "1d Rest"
        try:
            diff = (today_dt - datetime.strptime(last_game_date[pid], "%Y%m%d").date()).days
            if diff <= 1:
                rest_tag = "B2B"
            elif diff == 2:
                rest_tag = "1d Rest"
            else:
                rest_tag = f"{min(diff - 1, 5)}d Rest"
        except Exception:
            pass

        z_raw = agg_shots.get(pid, {})
        shot_zones = {
            z: (int(round((z_raw[z][0] / z_raw[z][1]) * 100)) if z in z_raw and z_raw[z][1] >= 2 else -1)
            for z in ("paint", "midRange", "leftCorner3", "rightCorner3", "top3")
        }
        players.append(
            {
                "id": pid,
                "nbaId": 0,
                "headshotUrl": meta[pid]["headshotUrl"],
                "name": meta[pid]["name"],
                "team": meta[pid]["team"],
                "position": meta[pid]["position"],
                "restTag": rest_tag,
                "shotZones": shot_zones,
                "gameLogs": logs,
            }
        )

    print(f"      Loaded {len(players)} active NBA players with up-to-the-minute game logs!")
    return players, dvp_ranks


def fetch_odds_api_props(api_key: str) -> dict[str, dict[str, dict[str, float]]]:
    if not api_key:
        print("\n[4/4] Skipping The Odds API (no key set). Using 10-game averages as default lines.")
        return {}

    print("\n[4/4] Checking upcoming NBA events on The Odds API (0 credits)...")
    resp = requests.get("https://api.the-odds-api.com/v4/sports/basketball_nba/events", params={"apiKey": api_key}, timeout=20)
    if resp.status_code != 200:
        print(f"      The Odds API error {resp.status_code}: {resp.text[:160]}")
        return {}
    events = resp.json()
    if not events:
        print("      No upcoming NBA events found right now.")
        return {}

    print(f"      Found {len(events)} NBA games (~4 credits/game):")
    for i, ev in enumerate(events, 1):
        away = TEAM_NAME_TO_ABBR.get(ev.get("away_team", ""), ev.get("away_team", ""))
        home = TEAM_NAME_TO_ABBR.get(ev.get("home_team", ""), ev.get("home_team", ""))
        print(f"        {i}. {away} @ {home}")

    max_games_raw = os.environ.get("ODDS_MAX_GAMES", "4").strip().lower()
    if max_games_raw == "0":
        return {}
    selected_events = events if max_games_raw == "all" else events[: max(0, min(len(events), int(max_games_raw)))] if max_games_raw.isdigit() else events[:4]
    props_by_player: dict[str, dict[str, dict[str, float]]] = defaultdict(dict)
    remaining = "?"

    for ev in selected_events:
        r = requests.get(
            f"https://api.the-odds-api.com/v4/sports/basketball_nba/events/{ev['id']}/odds",
            params={
                "apiKey": api_key,
                "regions": "us",
                "markets": "player_points,player_rebounds,player_assists,player_threes",
                "oddsFormat": "decimal",
            },
            timeout=20,
        )
        remaining = r.headers.get("x-requests-remaining", remaining)
        if r.status_code != 200:
            continue
        books = r.json().get("bookmakers", [])
        preferred = ["fanduel", "draftkings", "betmgm", "caesars"]
        books.sort(key=lambda b: preferred.index(b.get("key", "")) if b.get("key", "") in preferred else 99)
        for book in books:
            for market in book.get("markets", []):
                m_key = ODDS_MARKET_MAP.get(market.get("key", ""))
                if not m_key:
                    continue
                grouped: dict[str, dict[str, float]] = defaultdict(dict)
                for out in market.get("outcomes", []):
                    p_name = normalize_name(out.get("description", ""))
                    if not p_name or out.get("point") is None or out.get("price") is None:
                        continue
                    grouped[p_name]["line"] = float(out["point"])
                    if out.get("name") == "Over":
                        grouped[p_name]["overOdds"] = float(out["price"])
                    elif out.get("name") == "Under":
                        grouped[p_name]["underOdds"] = float(out["price"])
                for p_name, vals in grouped.items():
                    if m_key not in props_by_player[p_name] and "line" in vals:
                        props_by_player[p_name][m_key] = {
                            "line": vals["line"],
                            "overOdds": vals.get("overOdds", 1.90),
                            "underOdds": vals.get("underOdds", 1.90),
                        }
        time.sleep(0.2)

    print(f"      Matched live lines for {len(props_by_player)} players. Remaining credits: {remaining}")
    return props_by_player


def build_slate_json(
    games: list[dict[str, Any]],
    players: list[dict[str, Any]],
    today_map: dict[str, dict[str, str]],
    tmr_map: dict[str, dict[str, str]],
    injuries: dict[str, str],
    dvp_ranks: dict[str, dict[str, dict[str, int]]],
    live_props: dict[str, dict[str, dict[str, float]]],
) -> dict[str, Any]:
    final_players: list[dict[str, Any]] = []
    for p in players:
        logs = p["gameLogs"]
        recent = logs[:10]
        team = p["team"]
        pos = p["position"]
        norm = normalize_name(p["name"])

        t_info = today_map.get(team)
        tmr_info = tmr_map.get(team)

        on_today = t_info is not None
        on_tomorrow = tmr_info is not None
        game_state = t_info["bucket"] if t_info else ("TOMORROW" if tmr_info else "OFF")

        avg_pts = sum(g["pts"] for g in recent) / len(recent)
        avg_reb = sum(g["reb"] for g in recent) / len(recent)
        avg_ast = sum(g["ast"] for g in recent) / len(recent)
        avg_3pm = sum(g["threes"] for g in recent) / len(recent)
        avg_pra = avg_pts + avg_reb + avg_ast

        p_live = live_props.get(norm, {})
        has_live = bool(p_live)

        pts_line = p_live.get("PTS", {"line": round_half(avg_pts), "overOdds": 1.90, "underOdds": 1.90})
        reb_line = p_live.get("REB", {"line": round_half(avg_reb), "overOdds": 1.90, "underOdds": 1.90})
        ast_line = p_live.get("AST", {"line": round_half(avg_ast), "overOdds": 1.90, "underOdds": 1.90})
        thr_line = p_live.get("THREES", {"line": round_half(avg_3pm), "overOdds": 1.90, "underOdds": 1.90})
        pra_val = round_half(pts_line["line"] + reb_line["line"] + ast_line["line"]) if has_live else round_half(avg_pra)
        pra_line = {"line": pra_val, "overOdds": 1.90, "underOdds": 1.90}

        today_opp = t_info["opponent"] if t_info else ""
        tmr_opp = tmr_info["opponent"] if tmr_info else ""
        norm_p = {"G": "PG", "F": "SF", "GF": "SG", "FG": "SG", "FC": "PF", "CF": "PF"}.get((pos or "").upper().strip(), (pos or "SF").upper().strip())
        if norm_p not in ("PG", "SG", "SF", "PF", "C"):
            norm_p = "SF"
        opp_dvp = dvp_ranks.get(today_opp, {}).get(norm_p, {}) if today_opp else {}
        tmr_dvp = dvp_ranks.get(tmr_opp, {}).get(norm_p, {}) if tmr_opp else {}

        final_players.append(
            {
                "id": p["id"],
                "nbaId": p["nbaId"],
                "headshotUrl": p.get("headshotUrl", ""),
                "name": p["name"],
                "team": team,
                "position": pos,
                "matchup": t_info["matchup"] if t_info else (tmr_info["matchup"] if tmr_info else f"{team} (Off)"),
                "opponent": today_opp or tmr_opp,
                "gameTime": t_info["gameTime"] if t_info else (f"Tmr · {tmr_info['gameTime']}" if tmr_info else "No Game"),
                "gameState": game_state,
                "onTodaySlate": on_today,
                "onTomorrowSlate": on_tomorrow,
                "tomorrowMatchup": tmr_info["matchup"] if tmr_info else "",
                "tomorrowOpponent": tmr_opp,
                "tomorrowGameTime": tmr_info["gameTime"] if tmr_info else "",
                "hasLiveOdds": has_live,
                "injuryStatus": injuries.get(norm),
                "restTag": p.get("restTag", "1d Rest"),
                "dvp": {m: opp_dvp.get(m, 15) for m in ("PTS", "REB", "AST", "THREES", "PRA")},
                "tomorrowDvp": {m: tmr_dvp.get(m, 15) for m in ("PTS", "REB", "AST", "THREES", "PRA")},
                "shotZones": p.get("shotZones", {}),
                "lines": {
                    "PTS": pts_line,
                    "REB": reb_line,
                    "AST": ast_line,
                    "THREES": thr_line,
                    "PRA": pra_line,
                },
                "gameLogs": logs,
            }
        )

    final_players.sort(key=lambda x: (not x["hasLiveOdds"], not x["onTodaySlate"], not x["onTomorrowSlate"], -x["lines"]["PTS"]["line"]))
    return {
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "season": CURRENT_SEASON,
        "playerCount": len(final_players),
        "games": games,
        "players": final_players,
    }


def push_slate_to_github(slate_path: Path) -> None:
    cfg = load_config()
    token = cfg.get("github_token", "").strip()
    if not token:
        print("\n[Optional] Enable 1-Click GitHub Auto-Push?")
        print("  Create a Fine-Grained Token at https://github.com/settings/tokens?type=beta")
        print(f"  -> Only select '{GITHUB_REPO}' -> Permissions: Contents (Read and write)")
        token = input("  Paste GitHub token (or press Enter to upload manually): ").strip()
        if token:
            cfg["github_token"] = token
            save_config(cfg)
            print("  Saved GitHub token locally to config.json.")
        else:
            print(f"  Manual mode: Upload slate.json to https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}")
            return

    api_url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/contents/{GITHUB_FILE_PATH}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    print(f"\nAuto-uploading slate.json to {GITHUB_OWNER}/{GITHUB_REPO}...")
    try:
        sha = None
        get_resp = requests.get(api_url, headers=headers, timeout=15)
        if get_resp.status_code == 200:
            sha = get_resp.json().get("sha")
        encoded = base64.b64encode(slate_path.read_bytes()).decode("ascii")
        payload: dict[str, Any] = {
            "message": f"Update V6 NBA slate ({datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})",
            "content": encoded,
        }
        if sha:
            payload["sha"] = sha
        put_resp = requests.put(api_url, headers=headers, json=payload, timeout=30)
        if put_resp.status_code in (200, 201):
            print("AUTO-PUSHED! Open PropEdge V6 on your phone and tap Refresh.")
        else:
            print(f"GitHub upload failed ({put_resp.status_code}): {put_resp.text[:160]}")
    except Exception as exc:
        print(f"Auto-push error: {exc}")


def main() -> None:
    api_key = load_or_prompt_api_key()
    games, today_map, tmr_map = fetch_today_and_tomorrow_schedules()
    injuries = fetch_espn_injuries()
    players, dvp_ranks = fetch_espn_analytics(DAYS_BACK_FOR_ESPN)
    live_props = fetch_odds_api_props(api_key)
    slate = build_slate_json(games, players, today_map, tmr_map, injuries, dvp_ranks, live_props)

    OUTPUT_PATH.write_text(json.dumps(slate, separators=(",", ":")), encoding="utf-8")
    size_kb = OUTPUT_PATH.stat().st_size / 1024.0
    print("\n============================================")
    print(f"SUCCESS! Saved {OUTPUT_PATH} ({size_kb:.1f} KB, {slate['playerCount']} players, {len(games)} games)")
    print("============================================")


if __name__ == "__main__":
    main()
