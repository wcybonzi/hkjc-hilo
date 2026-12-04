import asyncio
import json
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

from playwright.async_api import async_playwright

DATA_FILE = Path("data/hkjc_hilo.json")
HKT = timezone(timedelta(hours=8))
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()

ESPN_LEAGUES = (
    "eng.1", "eng.2", "esp.1", "esp.2", "ita.1", "ita.2",
    "ger.1", "ger.2", "fra.1", "fra.2", "ned.1", "por.1",
    "bel.1", "sco.1", "tur.1", "sui.1", "aut.1", "nor.1",
    "swe.1", "usa.1", "bra.1", "arg.1", "jpn.1", "kor.1",
    "aus.1", "uefa.champions", "uefa.europa", "uefa.europa.conf"
)

ODDS_API_SPORTS = (
    "soccer_epl",
    "soccer_efl_champ",
    "soccer_spain_la_liga",
    "soccer_italy_serie_a",
    "soccer_germany_bundesliga",
    "soccer_france_ligue_one",
    "soccer_netherlands_eredivisie",
    "soccer_portugal_primeira_liga",
    "soccer_japan_j_league",
    "soccer_korea_kleague1",
    "soccer_australia_aleague",
    "soccer_brazil_campeonato",
    "soccer_usa_mls",
    "soccer_uefa_champs_league",
    "soccer_uefa_europa_league",
)

HKJC_GQL_URL = "https://info.cld.hkjc.com/graphql/base/"

HKJC_MATCH_QUERY = """
query matchList($startIndex: Int, $endIndex: Int, $oddsTypes: [FBOddsType]!) {
  matches(startIndex: $startIndex, endIndex: $endIndex, fbOddsTypes: $oddsTypes) {
    id
    frontEndId
    matchDate
    kickOffTime
    status
    homeTeam { name_ch name_en }
    awayTeam { name_ch name_en }
    tournament { code name_ch name_en }
    foPools(fbOddsTypes: $oddsTypes) {
      id
      oddsType
      status
      lines {
        lineId
        status
        condition
        main
        combinations {
          combId
          str
          status
          currentOdds
        }
      }
    }
  }
}
"""


def first_item(seq, default=None):
    for item in seq:
        return item
    return default


def clean_team_token(name: str) -> str:
    s = (name or "").lower().strip()
    distinct_words = (
        "united", "utd", "city", "rovers", "wanderers", "athletic",
        "albion", "town", "county", "real", "inter", "ac", "sporting",
        "women", "u23", "u21", "u20", "b"
    )
    for w in distinct_words:
        s = re.sub(rf"\b{w}\b", f"_{w}_", s)
    s = re.sub(r"\b(fc|cf|sc|afc|club|de)\b", "", s)
    return re.sub(r"[^a-z\d_]", "", s)


def load_existing_opening_map() -> dict:
    opening = {}
    if not DATA_FILE.exists():
        return opening
    try:
        payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        items = payload if isinstance(payload, list) else payload.get("matches", [])
        for m in items:
            mid = str(m.get("id") or m.get("code") or "")
            if not mid:
                continue
            line_open_map = {}
            for ln in m.get("lines", []):
                l_key = str(ln.get("line") or "")
                if l_key:
                    line_open_map[l_key] = (
                        ln.get("openHigh") or ln.get("oddsHigh"),
                        ln.get("openLow") or ln.get("oddsLow"),
                    )
            opening[mid] = {
                "openLine": m.get("openLine") or m.get("line"),
                "openHigh": m.get("openHigh") or m.get("oddsHigh"),
                "openLow": m.get("openLow") or m.get("oddsLow"),
                "lines": line_open_map,
            }
    except Exception:
        pass
    return opening


def fetch_json_url(url: str, timeout: int = 12):
    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def fetch_espn_team_form() -> dict:
    team_stats = {}
    for lg in ESPN_LEAGUES:
        url = f"https://site.api.espn.com/apis/v2/sports/soccer/{lg}/standings"
        data = fetch_json_url(url, timeout=10)
        if not data:
            continue
        children = data.get("children") or []
        for child in children:
            standings = (child.get("standings") or {}).get("entries") or []
            for entry in standings:
                team_obj = entry.get("team") or {}
                names = (
                    team_obj.get("displayName"),
                    team_obj.get("shortDisplayName"),
                    team_obj.get("name"),
                )
                stats_map = {}
                for st in entry.get("stats") or []:
                    st_name = st.get("name")
                    st_val = st.get("value")
                    if st_name and isinstance(st_val, (int, float)):
                        stats_map[st_name] = float(st_val)
                gp = stats_map.get("gamesPlayed", 0.0)
                gf = stats_map.get("pointsFor", 0.0)
                ga = stats_map.get("pointsAgainst", 0.0)
                if gp >= 3 and (gf + ga) > 0:
                    record = {
                        "gp": int(gp),
                        "gfPg": gf / gp,
                        "gaPg": ga / gp,
                    }
                    for nm in names:
                        tok = clean_team_token(nm)
                        if tok:
                            team_stats[tok] = record
    return team_stats


def fetch_pinnacle_sharp_lines() -> list:
    if not ODDS_API_KEY:
        return []
    sharp_events = []
    for sp in ODDS_API_SPORTS:
        url = (
            f"https://api.the-odds-api.com/v4/sports/{sp}/odds/"
            f"?apiKey={ODDS_API_KEY}&regions=eu&markets=totals"
            f"&bookmakers=pinnacle,onexbet,betfair_ex_eu"
        )
        events = fetch_json_url(url, timeout=12)
        if not isinstance(events, list):
            continue
        for ev in events:
            books = ev.get("bookmakers") or []
            chosen_book = None
            for pref in ("pinnacle", "betfair_ex_eu", "onexbet"):
                for b in books:
                    if b.get("key") == pref:
                        chosen_book = b
                        break
                if chosen_book:
                    break
            if not chosen_book:
                continue
            for mkt in chosen_book.get("markets") or []:
                if mkt.get("key") != "totals":
                    continue
                over_o = None
                under_o = None
                for out in mkt.get("outcomes") or []:
                    if out.get("name") == "Over":
                        over_o = out
                    elif out.get("name") == "Under":
                        under_o = out
                if over_o and under_o and over_o.get("price") and under_o.get("price"):
                    sharp_events.append({
                        "homeTok": clean_team_token(ev.get("home_team")),
                        "awayTok": clean_team_token(ev.get("away_team")),
                        "commence": ev.get("commence_time"),
                        "line": str(over_o.get("point")),
                        "over": float(over_o.get("price")),
                        "under": float(under_o.get("price")),
                        "book": chosen_book.get("title", "Pinnacle"),
                    })
                    break
    return sharp_events


def parse_iso_ts(ts_str: str):
    if not ts_str:
        return None
    try:
        cleaned = str(ts_str).replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=HKT)
        return dt
    except Exception:
        return None


def parse_hkjc_matches(raw_nodes: list, opening_map: dict, espn_form: dict, pin_events: list) -> list:
    now_utc = datetime.now(timezone.utc)
    parsed_by_id = {}

    for node in raw_nodes:
        if not isinstance(node, dict):
            continue
        status_str = str(node.get("status") or "").upper()
        if status_str in ("COMPLETED", "CLOSED", "CANCELLED", "REFUNDED", "INPLAY", "STARTED"):
            continue

        ko_raw = node.get("kickOffTime") or node.get("matchDate")
        ko_dt = parse_iso_ts(ko_raw)
        if ko_dt and ko_dt.astimezone(timezone.utc) <= now_utc:
            continue

        code = str(node.get("frontEndId") or node.get("id") or "").strip()
        if not code:
            continue

        home_obj = node.get("homeTeam") or {}
        away_obj = node.get("awayTeam") or {}
        tourn_obj = node.get("tournament") or {}

        home_ch = home_obj.get("name_ch") or home_obj.get("name_en") or "主隊"
        away_ch = away_obj.get("name_ch") or away_obj.get("name_en") or "客隊"
        home_en = home_obj.get("name_en") or ""
        away_en = away_obj.get("name_en") or ""
        league_ch = tourn_obj.get("name_ch") or tourn_obj.get("code") or "足球賽事"
        league_en = tourn_obj.get("name_en") or ""

        prev_entry = parsed_by_id.get(code, {})
        hil_lines = list(prev_entry.get("lines") or [])
        had_home = prev_entry.get("hadHome")
        had_draw = prev_entry.get("hadDraw")
        had_away = prev_entry.get("hadAway")

        prev_open = opening_map.get(code, {})
        prev_line_map = prev_open.get("lines", {})

        for pool in node.get("foPools") or []:
            otype = str(pool.get("oddsType") or "").upper()
            p_status = str(pool.get("status") or "").upper()
            if p_status in ("CLOSED", "SUSPENDED", "REFUNDED"):
                continue

            if otype == "HIL":
                for ln in pool.get("lines") or []:
                    l_status = str(ln.get("status") or "").upper()
                    if l_status in ("CLOSED", "SUSPENDED"):
                        continue
                    cond = str(ln.get("condition") or "").strip()
                    if not cond:
                        continue
                    over_odd = None
                    under_odd = None
                    for comb in ln.get("combinations") or []:
                        c_str = str(comb.get("str") or comb.get("combId") or "").upper()
                        val = comb.get("currentOdds")
                        try:
                            fval = float(val)
                        except (TypeError, ValueError):
                            continue
                        if fval <= 1.01:
                            continue
                        if c_str in ("H", "HIGH", "OVER", "大"):
                            over_odd = fval
                        elif c_str in ("L", "LOW", "UNDER", "細"):
                            under_odd = fval
                    if over_odd and under_odd:
                        old_pair = prev_line_map.get(cond)
                        if old_pair:
                            old_h, old_l = old_pair
                            o_high = float(old_h) if old_h else over_odd
                            o_low = float(old_l) if old_l else under_odd
                        else:
                            o_high = over_odd
                            o_low = under_odd
                        hil_lines.append({
                            "line": cond,
                            "oddsHigh": over_odd,
                            "oddsLow": under_odd,
                            "openHigh": o_high,
                            "openLow": o_low,
                            "isMain": bool(ln.get("main")),
                        })

            elif otype == "HAD":
                for ln in pool.get("lines") or []:
                    for comb in ln.get("combinations") or []:
                        c_str = str(comb.get("str") or comb.get("combId") or "").upper()
                        try:
                            fval = float(comb.get("currentOdds"))
                        except (TypeError, ValueError):
                            continue
                        if fval <= 1.01:
                            continue
                        if c_str in ("H", "HOME"):
                            had_home = fval
                        elif c_str in ("D", "DRAW"):
                            had_draw = fval
                        elif c_str in ("A", "AWAY"):
                            had_away = fval

        if not hil_lines:
            continue

        dedup = {}
        for item in hil_lines:
            dedup[item["line"]] = item
        clean_lines = list(dedup.values())
        main_ln = first_item([x for x in clean_lines if x.get("isMain")], first_item(clean_lines))
        main_ln["isMain"] = True

        xg_total = None
        games_played = None
        h_tok = clean_team_token(home_en)
        a_tok = clean_team_token(away_en)
        if h_tok in espn_form and a_tok in espn_form:
            hf = espn_form[h_tok]
            af = espn_form[a_tok]
            est_home_goals = 0.5 * (hf["gfPg"] + af["gaPg"]) * 1.06
            est_away_goals = 0.5 * (af["gfPg"] + hf["gaPg"]) * 0.94
            xg_total = round(est_home_goals + est_away_goals, 3)
            games_played = min(hf["gp"], af["gp"])

        pin_match = None
        if pin_events and h_tok and a_tok:
            for pev in pin_events:
                p_dt = parse_iso_ts(pev["commence"])
                time_ok = True
                if ko_dt and p_dt:
                    diff_hr = abs((ko_dt - p_dt).total_seconds()) / 3600.0
                    time_ok = diff_hr <= 8.0
                if time_ok and pev["homeTok"] == h_tok and pev["awayTok"] == a_tok:
                    pin_match = {
                        "line": pev["line"],
                        "over": pev["over"],
                        "under": pev["under"],
                        "book": pev["book"],
                    }
                    break

        parsed_by_id[code] = {
            "id": code,
            "code": code,
            "league": league_ch,
            "leagueEn": league_en,
            "home": home_ch,
            "away": away_ch,
            "homeEn": home_en,
            "awayEn": away_en,
            "kickoff": ko_dt.astimezone(HKT).isoformat() if ko_dt else ko_raw,
            "line": main_ln["line"],
            "oddsHigh": main_ln["oddsHigh"],
            "oddsLow": main_ln["oddsLow"],
            "openLine": prev_open.get("openLine") or main_ln["line"],
            "openHigh": prev_open.get("openHigh") or main_ln["openHigh"],
            "openLow": prev_open.get("openLow") or main_ln["openLow"],
            "lines": clean_lines,
            "hadHome": had_home,
            "hadDraw": had_draw,
            "hadAway": had_away,
            "xgTotal": xg_total,
            "gamesPlayed": games_played,
            "pinnacle": pin_match,
        }

    result = list(parsed_by_id.values())
    result.sort(key=lambda x: x.get("kickoff") or "9999")
    return result


def extract_matches_recursive(obj, bucket: list):
    if isinstance(obj, dict):
        if ("frontEndId" in obj or "homeTeam" in obj) and "foPools" in obj:
            bucket.append(obj)
            return
        for val in obj.values():
            extract_matches_recursive(val, bucket)
    elif isinstance(obj, list):
        for elem in obj:
            extract_matches_recursive(elem, bucket)


async def scrape_with_browser(pw, use_firefox: bool = False) -> list:
    captured_nodes = []
    engine_label = "firefox" if use_firefox else "chromium"
    browser_type = pw.firefox if use_firefox else pw.chromium
    launch_args = [] if use_firefox else ["--disable-blink-features=AutomationControlled", "--no-sandbox"]

    browser = await browser_type.launch(headless=True, args=launch_args)
    context = await browser.new_context(
        locale="zh-HK",
        timezone_id="Asia/Hong_Kong",
        viewport={"width": 1366, "height": 900},
    )
    page = await context.new_page()

    if not use_firefox:
        try:
            cdp = await context.new_cdp_session(page)
            await cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
        except Exception:
            pass

    async def handle_response(response):
        if "graphql" in response.url.lower() and response.status == 200:
            try:
                body = await response.json()
                extract_matches_recursive(body, captured_nodes)
            except Exception:
                pass

    page.on("response", handle_response)

    target_urls = (
        "https://bet.hkjc.com/ch/football/hil",
        "https://bet.hkjc.com/ch/football/home",
    )

    try:
        for t_url in target_urls:
            try:
                await page.goto(t_url, wait_until="domcontentloaded", timeout=40000)
                await page.wait_for_timeout(4500)
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await page.wait_for_timeout(2000)
            except Exception as nav_err:
                print(f"Navigation notice on {t_url}: {nav_err}")

        for start_idx in (1, 101):
            end_idx = start_idx + 99
            gql_payload = {
                "operationName": "matchList",
                "query": HKJC_MATCH_QUERY,
                "variables": {
                    "startIndex": start_idx,
                    "endIndex": end_idx,
                    "oddsTypes": ["HIL", "HAD"],
                },
            }
            res_json = await page.evaluate(
                """async ({ url, payload }) => {
                    try {
                        const r = await fetch(url, {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify(payload)
                        });
                        if (!r.ok) return null;
                        return await r.json();
                    } catch (e) {
                        return null;
                    }
                }""",
                {"url": HKJC_GQL_URL, "payload": gql_payload},
            )
            if res_json:
                extract_matches_recursive(res_json, captured_nodes)
    except Exception as exc:
        print(f"Browser scrape warning ({engine_label}): {exc}")
    finally:
        await browser.close()

    return captured_nodes


async def main():
    opening_map = load_existing_opening_map()
    espn_form = fetch_espn_team_form()
    pin_events = fetch_pinnacle_sharp_lines()
    print(f"Loaded ESPN teams: {len(espn_form)} | Pinnacle events: {len(pin_events)}")

    async with async_playwright() as pw:
        raw_nodes = await scrape_with_browser(pw, use_firefox=False)
        if not raw_nodes:
            print("Chromium returned 0 nodes; failing over to Firefox...")
            raw_nodes = await scrape_with_browser(pw, use_firefox=True)

    matches = parse_hkjc_matches(raw_nodes, opening_map, espn_form, pin_events)
    print(f"Parsed valid upcoming HKJC HiLo matches: {len(matches)}")

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)

    if not matches and DATA_FILE.exists():
        try:
            existing = json.loads(DATA_FILE.read_text(encoding="utf-8"))
            old_list = existing.get("matches", []) if isinstance(existing, dict) else existing
            now_utc = datetime.now(timezone.utc)
            kept = []
            for m in old_list:
                dt = parse_iso_ts(m.get("kickoff"))
                if not dt or dt.astimezone(timezone.utc) > now_utc:
                    kept.append(m)
            payload = {
                "version": "26.2",
                "updatedAt": datetime.now(HKT).isoformat(),
                "maintenanceHold": True,
                "matches": kept,
            }
            DATA_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"HKJC maintenance hold: retained {len(kept)} upcoming matches.")
            return
        except Exception:
            pass

    payload = {
        "version": "26.2",
        "updatedAt": datetime.now(HKT).isoformat(),
        "matchCount": len(matches),
        "matches": matches,
    }
    DATA_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Successfully wrote data/hkjc_hilo.json")


if __name__ == "__main__":
    asyncio.run(main())
