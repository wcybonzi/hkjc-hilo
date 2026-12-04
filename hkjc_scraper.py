import asyncio
import json
import os
import re
import unicodedata
from datetime import datetime, timezone, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from urllib.request import Request, urlopen

from playwright.async_api import async_playwright

DATA_FILE = Path("data/hkjc_hilo.json")
HKT = timezone(timedelta(hours=8))
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()

ESPN_LEAGUES = (
    "eng.1", "eng.2", "eng.3", "esp.1", "esp.2", "ita.1", "ita.2",
    "ger.1", "ger.2", "fra.1", "fra.2", "ned.1", "por.1", "bel.1",
    "sco.1", "tur.1", "sui.1", "aut.1", "nor.1", "swe.1", "den.1",
    "gre.1", "ksa.1", "jpn.1", "kor.1", "aus.1", "chn.1", "tha.1",
    "usa.1", "mex.1", "bra.1", "arg.1", "chi.1", "col.1",
    "uefa.champions", "uefa.europa", "uefa.europa.conf",
    "conmebol.libertadores", "fifa.friendly", "fifa.friendly.w"
)

GLOBAL_PRIORITY_KEYS = (
    "soccer_epl", "soccer_spain_la_liga", "soccer_italy_serie_a",
    "soccer_germany_bundesliga", "soccer_france_ligue_one",
    "soccer_uefa_champs_league", "soccer_uefa_europa_league",
    "soccer_uefa_europa_conference_league", "soccer_efl_champ",
    "soccer_netherlands_eredivisie", "soccer_portugal_primeira_liga",
    "soccer_saudi_arabia_pro_league", "soccer_japan_j_league",
    "soccer_korea_kleague1", "soccer_australia_aleague",
    "soccer_turkey_super_league", "soccer_belgium_first_div",
    "soccer_spl", "soccer_spain_segunda_division", "soccer_italy_serie_b",
    "soccer_germany_bundesliga2", "soccer_france_ligue_two",
    "soccer_usa_mls", "soccer_mexico_ligamx", "soccer_brazil_campeonato",
    "soccer_argentina_primera_division", "soccer_intl_friendlies"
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
    homeTeam { name_en name_ch }
    awayTeam { name_en name_ch }
    tournament { code name_en name_ch }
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


def build_team_sig(name: str, context_hint: str = "") -> dict:
    raw = (name or "").strip()
    combined = f"{raw} {context_hint}"
    is_women = bool(re.search(r"\bwomen\b|\bwomen's\b|\(w\)|\bladies\b|女足|女子", combined, re.I))
    ym = re.search(r"\bu[\-\s]?(23|21|20|19|18|17)\b", combined, re.I)
    youth_tag = ym.group(1) if ym else ""

    norm = unicodedata.normalize("NFKD", raw.lower())
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))

    aliases = (
        (r"\bwolves\b", "wolverhampton"),
        (r"\bspurs\b", "tottenham"),
        (r"\bpsg\b", "parissaintgermain"),
        (r"\bman\s*utd\b", "manchesterunited"),
        (r"\bman\s*city\b", "manchestercity"),
        (r"\bkorea\s*republic\b", "southkorea"),
        (r"\bchina\s*pr\b", "china"),
        (r"\bal[\s\-]*suqoor\b", "neom"),
    )
    for pat, rep in aliases:
        norm = re.sub(pat, rep, norm)

    has_utd = bool(re.search(r"\b(united|utd)\b", norm))
    has_city = bool(re.search(r"\bcity\b", norm))

    norm = re.sub(r"\(w\)|\bwomen's\b|\bwomen\b|\bladies\b|\bu[\-\s]?(23|21|20|19|18|17)\b", " ", norm)
    norm = re.sub(
        r"\b(fc|sc|cf|afc|cfc|sfc|ac|as|us|ss|ssc|cd|ud|sd|rc|rcd|fk|sk|nk|bk|"
        r"if|ik|sv|vfb|vfl|tsg|fsv|bsc|club|clube|deportivo|sport|football|"
        r"calcio|al|el|the|de|da|do|la|le|1899|1904|1909|1910|04|05)\b",
        " ",
        norm,
    )
    core = re.sub(r"[^a-z\d]", "", norm)
    return {
        "core": core,
        "women": is_women,
        "youth": youth_tag,
        "utd": has_utd,
        "city": has_city,
    }


def team_similarity(sig_a: dict, sig_b: dict, agnostic_women: bool = False) -> float:
    if not agnostic_women and sig_a["women"] != sig_b["women"]:
        return 0.0
    if sig_a["youth"] != sig_b["youth"]:
        return 0.0
    if (sig_a["utd"] and sig_b["city"]) or (sig_a["city"] and sig_b["utd"]):
        return 0.0
    ca, cb = sig_a["core"], sig_b["core"]
    if not ca or not cb:
        return 0.0
    if ca == cb:
        return 1.0
    if min(len(ca), len(cb)) >= 4 and (ca in cb or cb in ca):
        return 0.93
    return SequenceMatcher(None, ca, cb).ratio()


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
        data = fetch_json_url(url, timeout=9)
        if not data:
            continue
        for child in data.get("children") or []:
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
                    record = {"gp": int(gp), "gfPg": gf / gp, "gaPg": ga / gp}
                    for nm in names:
                        sig = build_team_sig(nm)
                        if sig["core"]:
                            team_stats[sig["core"]] = record
    return team_stats


def extract_sharp_book_from_event(ev: dict):
    books = ev.get("bookmakers") or []
    if not books:
        return None

    def read_totals(bk):
        for mkt in bk.get("markets") or []:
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
                po = float(over_o.get("price"))
                pu = float(under_o.get("price"))
                if po > 1.02 and pu > 1.02:
                    return {
                        "line": str(over_o.get("point", "2.5")),
                        "over": po,
                        "under": pu,
                    }
        return None

    for bk in books:
        if bk.get("key") == "pinnacle":
            res = read_totals(bk)
            if res:
                return {**res, "book": "Pinnacle", "tier": 1}

    for ex_k, label in (("betfair_ex_eu", "Betfair Exch"), ("matchbook", "Matchbook Exch")):
        for bk in books:
            if bk.get("key") == ex_k:
                res = read_totals(bk)
                if res:
                    return {**res, "book": label, "tier": 1}

    cands = []
    for bk in books:
        res = read_totals(bk)
        if res:
            cands.append(res)
    if not cands:
        return None

    line_counts = {}
    for c in cands:
        line_counts[c["line"]] = line_counts.get(c["line"], 0) + 1
    modal_line = max(line_counts, key=lambda k: line_counts[k])
    same_ln = [c for c in cands if c["line"] == modal_line]
    avg_o = round(sum(x["over"] for x in same_ln) / len(same_ln), 3)
    avg_u = round(sum(x["under"] for x in same_ln) / len(same_ln), 3)
    return {
        "line": modal_line,
        "over": avg_o,
        "under": avg_u,
        "book": f"EU Sharp ({len(same_ln)}b)",
        "tier": 2,
    }


def fetch_dynamic_sharp_lines(active_league_en_hints: set) -> list:
    if not ODDS_API_KEY:
        return []
    sports_url = f"https://api.the-odds-api.com/v4/sports/?apiKey={ODDS_API_KEY}"
    all_sports = fetch_json_url(sports_url, timeout=12)
    if not isinstance(all_sports, list):
        return []

    active_map = {}
    for sp in all_sports:
        if isinstance(sp, dict) and sp.get("group") == "Soccer" and sp.get("active") and not sp.get("has_outrights"):
            active_map[sp.get("key", "")] = sp

    chosen = []
    hint_blob = " ".join(active_league_en_hints).lower()

    # 1. Match active HKJC board hints across all A-Z keys
    for k, sp in active_map.items():
        title_words = [w for w in re.split(r"\W+", str(sp.get("title", "")).lower()) if len(w) >= 4]
        if any(w in hint_blob for w in title_words):
            chosen.append(k)

    # 2. Fill prioritized cross-continent leagues (no alphabetical cutoff!)
    for pk in GLOBAL_PRIORITY_KEYS:
        if pk in active_map and pk not in chosen:
            chosen.append(pk)

    for k in active_map:
        if len(chosen) >= 28:
            break
        if re.search(r"saudi|friendl|world_cup|women|libertadores", k) and k not in chosen:
            chosen.append(k)

    sharp_events = []
    for sp_key in chosen[:28]:
        sp_meta = active_map.get(sp_key) or {}
        ctx = f"{sp_key} {sp_meta.get('title', '')}"
        url = (
            f"https://api.the-odds-api.com/v4/sports/{sp_key}/odds/"
            f"?apiKey={ODDS_API_KEY}&regions=eu&markets=totals"
        )
        events = fetch_json_url(url, timeout=12)
        if not isinstance(events, list):
            continue
        for ev in events:
            sharp = extract_sharp_book_from_event(ev)
            if not sharp:
                continue
            sharp_events.append({
                "ctx": ctx,
                "homeSig": build_team_sig(ev.get("home_team") or "", ctx),
                "awaySig": build_team_sig(ev.get("away_team") or "", ctx),
                "commence": ev.get("commence_time"),
                "sharp": sharp,
            })
    return sharp_events


def parse_iso_ts(ts_str: str):
    if not ts_str:
        return None
    try:
        cleaned = str(ts_str).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=HKT)
        return dt
    except Exception:
        return None


def merge_raw_hkjc_nodes(raw_nodes: list) -> list:
    merged = {}
    for node in raw_nodes:
        if not isinstance(node, dict):
            continue
        code = str(node.get("frontEndId") or node.get("id") or "").strip()
        if not code:
            continue
        if code not in merged:
            merged[code] = {
                "id": node.get("id"),
                "frontEndId": code,
                "matchDate": node.get("matchDate"),
                "kickOffTime": node.get("kickOffTime"),
                "status": node.get("status"),
                "homeTeam": dict(node.get("homeTeam") or {}),
                "awayTeam": dict(node.get("awayTeam") or {}),
                "tournament": dict(node.get("tournament") or {}),
                "foPools": list(node.get("foPools") or []),
            }
        else:
            cur = merged[code]
            cur["kickOffTime"] = cur["kickOffTime"] or node.get("kickOffTime")
            cur["matchDate"] = cur["matchDate"] or node.get("matchDate")
            for k in ("name_en", "name_ch"):
                if (node.get("homeTeam") or {}).get(k):
                    cur["homeTeam"][k] = node["homeTeam"][k]
                if (node.get("awayTeam") or {}).get(k):
                    cur["awayTeam"][k] = node["awayTeam"][k]
                if (node.get("tournament") or {}).get(k):
                    cur["tournament"][k] = node["tournament"][k]
            cur["foPools"].extend(node.get("foPools") or [])
    return list(merged.values())


def parse_hkjc_matches(merged_nodes: list, opening_map: dict, espn_form: dict, pin_events: list) -> list:
    now_utc = datetime.now(timezone.utc)
    results = []

    for node in merged_nodes:
        status_str = str(node.get("status") or "").upper()
        if status_str in ("COMPLETED", "CLOSED", "CANCELLED", "REFUNDED", "INPLAY", "STARTED"):
            continue

        ko_raw = node.get("kickOffTime") or node.get("matchDate")
        ko_dt = parse_iso_ts(ko_raw)
        if ko_dt and ko_dt.astimezone(timezone.utc) <= now_utc:
            continue

        code = str(node.get("frontEndId") or node.get("id") or "").strip()
        home_obj = node.get("homeTeam") or {}
        away_obj = node.get("awayTeam") or {}
        tourn_obj = node.get("tournament") or {}

        # English-First Primary Fields!
        home_en = (home_obj.get("name_en") or "").strip()
        away_en = (away_obj.get("name_en") or "").strip()
        league_en = (tourn_obj.get("name_en") or tourn_obj.get("code") or "").strip()

        home_ch = (home_obj.get("name_ch") or home_en or "Home").strip()
        away_ch = (away_obj.get("name_ch") or away_en or "Away").strip()
        league_ch = (tourn_obj.get("name_ch") or league_en or "Football").strip()

        prev_open = opening_map.get(code, {})
        prev_line_map = prev_open.get("lines", {})

        hil_lines = []
        had_home = None
        had_draw = None
        had_away = None

        for pool in node.get("foPools") or []:
            otype = str(pool.get("oddsType") or "").upper()
            p_status = str(pool.get("status") or "").upper()
            if p_status in ("CLOSED", "SUSPENDED", "REFUNDED"):
                continue

            if otype == "HIL":
                for ln in pool.get("lines") or []:
                    if str(ln.get("status") or "").upper() in ("CLOSED", "SUSPENDED"):
                        continue
                    cond = str(ln.get("condition") or "").strip()
                    if not cond:
                        continue
                    over_odd = None
                    under_odd = None
                    for comb in ln.get("combinations") or []:
                        c_str = str(comb.get("str") or comb.get("combId") or "").upper()
                        try:
                            fval = float(comb.get("currentOdds"))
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
                            oh_prev, ol_prev = old_pair
                            o_high = float(oh_prev) if oh_prev else over_odd
                            o_low = float(ol_prev) if ol_prev else under_odd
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

        ctx_hint = f"{league_en} {league_ch}"
        h_sig = build_team_sig(home_en or home_ch, ctx_hint)
        a_sig = build_team_sig(away_en or away_ch, ctx_hint)

        xg_total = None
        games_played = None
        if h_sig["core"] in espn_form and a_sig["core"] in espn_form:
            hf = espn_form[h_sig["core"]]
            af = espn_form[a_sig["core"]]
            est_home = 0.5 * (hf["gfPg"] + af["gaPg"]) * 1.06
            est_away = 0.5 * (af["gfPg"] + hf["gaPg"]) * 0.94
            xg_total = round(est_home + est_away, 3)
            games_played = min(hf["gp"], af["gp"])

        pin_match = None
        best_score = 0.0
        if pin_events and (h_sig["core"] or a_sig["core"]):
            for pev in pin_events:
                p_dt = parse_iso_ts(pev["commence"])
                if ko_dt and p_dt:
                    diff_hr = abs((ko_dt - p_dt).total_seconds()) / 3600.0
                    if diff_hr > 22.0:
                        continue
                agnostic_w = bool(re.search(r"international|friendly|women|女足|國際賽", f"{ctx_hint} {pev.get('ctx', '')}", re.I))
                sh1 = team_similarity(h_sig, pev["homeSig"], agnostic_w)
                sa1 = team_similarity(a_sig, pev["awaySig"], agnostic_w)
                sh2 = team_similarity(h_sig, pev["awaySig"], agnostic_w)
                sa2 = team_similarity(a_sig, pev["homeSig"], agnostic_w)

                sc_direct = (sh1 + sa1) if ((sh1 >= 0.68 and sa1 >= 0.68) or (sh1 >= 0.90 and sa1 >= 0.48) or (sa1 >= 0.90 and sh1 >= 0.48)) else 0.0
                sc_swap = (sh2 + sa2 - 0.04) if (sh2 >= 0.80 and sa2 >= 0.80) else 0.0
                sc = max(sc_direct, sc_swap)

                if sc > best_score:
                    best_score = sc
                    pin_match = pev["sharp"]
                    if not ko_dt and p_dt:
                        ko_dt = p_dt

        results.append({
            "id": code,
            "code": code,
            "league": league_en or league_ch,
            "leagueCh": league_ch,
            "leagueEn": league_en or league_ch,
            "home": home_en or home_ch,
            "away": away_en or away_ch,
            "homeCh": home_ch,
            "awayCh": away_ch,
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
        })

    results.sort(key=lambda x: x.get("kickoff") or "9999")
    return results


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
    # Run browser in en-US first so HKJC natively serves official English team & league names!
    context = await browser.new_context(
        locale="en-US",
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

    # English HKJC portals FIRST, followed by Chinese for optional bilingual subtitle pairing
    target_urls = (
        "https://bet.hkjc.com/en/football/hil",
        "https://bet.hkjc.com/en/football/home",
        "https://bet.hkjc.com/ch/football/hil",
    )

    try:
        for t_url in target_urls:
            try:
                await page.goto(t_url, wait_until="domcontentloaded", timeout=40000)
                await page.wait_for_timeout(4200)
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await page.wait_for_timeout(1800)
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

    async with async_playwright() as pw:
        raw_nodes = await scrape_with_browser(pw, use_firefox=False)
        if not raw_nodes:
            print("Chromium returned 0 nodes; failing over to Firefox...")
            raw_nodes = await scrape_with_browser(pw, use_firefox=True)

    merged_nodes = merge_raw_hkjc_nodes(raw_nodes)
    league_hints = {
        str((n.get("tournament") or {}).get("name_en") or "")
        for n in merged_nodes
        if isinstance(n, dict)
    }
    pin_events = fetch_dynamic_sharp_lines(league_hints)
    print(f"Loaded ESPN teams: {len(espn_form)} | Sharp events: {len(pin_events)}")

    matches = parse_hkjc_matches(merged_nodes, opening_map, espn_form, pin_events)
    print(f"Parsed valid upcoming English-first HKJC HiLo matches: {len(matches)}")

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
                "version": "27.0",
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
        "version": "27.0",
        "updatedAt": datetime.now(HKT).isoformat(),
        "matchCount": len(matches),
        "matches": matches,
    }
    DATA_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Successfully wrote English-first data/hkjc_hilo.json")


if __name__ == "__main__":
    asyncio.run(main())
