import asyncio
import copy
import json
import os
import re
import unicodedata
from datetime import datetime, timezone, timedelta
from difflib import SequenceMatcher
from itertools import islice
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
    "gre.1", "ksa.1", "qat.1", "uae.1", "jpn.1", "kor.1", "aus.1",
    "chn.1", "tha.1", "idn.1", "mys.1", "usa.1", "mex.1", "bra.1",
    "arg.1", "chi.1", "col.1", "uefa.champions", "uefa.europa",
    "uefa.europa.conf", "uefa.wchampions", "afc.champions",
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

HKJC_FALLBACK_QUERY = """
query matchList($startIndex: Int, $endIndex: Int, $startDate: String, $endDate: String, $oddsTypes: [FBOddsType]!) {
  matches(startIndex: $startIndex, endIndex: $endIndex, startDate: $startDate, endDate: $endDate, fbOddsTypes: $oddsTypes) {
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


def take_limit(seq, count: int) -> list:
    return list(islice(seq, count))


def line_midpoint(line_str: str) -> float:
    raw = str(line_str or "2.5").strip()
    if "/" in raw:
        parts = [float(x) for x in raw.split("/") if x.strip()]
        if len(parts) >= 2:
            p_a, p_b, *_ = parts
            return 0.5 * (p_a + p_b)
    try:
        return float(raw)
    except ValueError:
        return 2.5


def parse_fractional_odd(choice: dict):
    if not isinstance(choice, dict):
        return None
    dec_v = choice.get("decimalValue")
    if isinstance(dec_v, (int, float)) and dec_v > 1.01:
        return float(dec_v)
    fv = str(choice.get("fractionalValue") or "").strip()
    if "/" in fv:
        parts = fv.split("/")
        if len(parts) == 2:
            try:
                num_s, den_s = parts
                num, den = float(num_s), float(den_s)
                if num > 0 and den > 0:
                    return 1.0 + (num / den)
            except ValueError:
                return None
    try:
        val = float(fv)
        return val if val > 1.01 else None
    except ValueError:
        return None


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
        (r"\bal[\s\-]*shahaniya\b", "shahania"),
        (r"\bshahaniya\b", "shahania"),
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
    norm = re.sub(r"(iyah|iyya|iya)\b", "ia", norm)
    core = re.sub(r"[^a-z\d]", "", norm)
    return {
        "core": core,
        "women": is_women,
        "youth": youth_tag,
        "utd": has_utd,
        "city": has_city,
    }


def team_similarity(sig_a: dict, sig_b: dict, close_time_match: bool = False) -> float:
    if sig_a["youth"] and sig_b["youth"] and sig_a["youth"] != sig_b["youth"]:
        return 0.0
    if (sig_a["utd"] and sig_b["city"]) or (sig_a["city"] and sig_b["utd"]):
        return 0.0

    penalty = 0.0
    if sig_a["youth"] != sig_b["youth"]:
        if not close_time_match:
            return 0.0
        penalty += 0.07
    if sig_a["women"] != sig_b["women"]:
        if not close_time_match:
            return 0.0
        penalty += 0.07

    ca, cb = sig_a["core"], sig_b["core"]
    if not ca or not cb:
        return 0.0
    if ca == cb:
        raw_sim = 1.0
    elif min(len(ca), len(cb)) >= 4 and (ca in cb or cb in ca):
        raw_sim = 0.93
    else:
        raw_sim = SequenceMatcher(None, ca, cb).ratio()

    if penalty > 0 and raw_sim < 0.84:
        return 0.0
    return max(0.0, raw_sim - penalty)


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
        data = fetch_json_url(url, timeout=8)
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
                        sig = build_team_sig(nm or "", lg)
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

    for ex_k, label in (
        ("betfair_ex_eu", "Betfair Exch"),
        ("betfair_ex_uk", "Betfair UK Exch"),
        ("matchbook", "Matchbook Exch"),
    ):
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
        "book": f"Global Sharp ({len(same_ln)}b)",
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

    for k, sp in active_map.items():
        title_words = [w for w in re.split(r"\W+", str(sp.get("title", "")).lower()) if len(w) >= 4]
        if any(w in hint_blob for w in title_words):
            chosen.append(k)

    for pk in GLOBAL_PRIORITY_KEYS:
        if len(chosen) >= 20:
            break
        if pk in active_map and pk not in chosen:
            chosen.append(pk)

    sharp_events = []
    for sp_key in take_limit(chosen, 20):
        sp_meta = active_map.get(sp_key) or {}
        ctx = f"{sp_key} {sp_meta.get('title', '')}"
        url = (
            f"https://api.the-odds-api.com/v4/sports/{sp_key}/odds/"
            f"?apiKey={ODDS_API_KEY}&regions=eu,uk&markets=totals"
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


async def scrape_sofascore_global_for_unmatched(pw, matches: list):
    """Fetches SofaScore Global Over/Under odds across up to 8 full days for niche/youth matches."""
    unmatched = [m for m in matches if not m.get("pinnacle")]
    if not unmatched:
        return

    date_strs = set()
    now_utc = datetime.now(timezone.utc)
    for offset in range(0, 6):
        date_strs.add((now_utc + timedelta(days=offset)).strftime("%Y-%m-%d"))
    for m in unmatched:
        dt = parse_iso_ts(m.get("kickoff"))
        if dt:
            date_strs.add(dt.astimezone(timezone.utc).strftime("%Y-%m-%d"))

    browser = await pw.chromium.launch(
        headless=True,
        args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
    )
    context = await browser.new_context(locale="en-US", viewport={"width": 1280, "height": 800})
    page = await context.new_page()

    try:
        await page.goto("https://www.sofascore.com/", wait_until="domcontentloaded", timeout=25000)
        await page.wait_for_timeout(1500)

        scheduled_pool = []
        for d_str in take_limit(sorted(date_strs), 8):
            sched_json = await page.evaluate(
                """async (d) => {
                    try {
                        const r = await fetch(`https://www.sofascore.com/api/v1/sport/football/scheduled-events/${d}`);
                        if (!r.ok) return null;
                        return await r.json();
                    } catch (e) { return null; }
                }""",
                d_str,
            )
            if not isinstance(sched_json, dict):
                continue
            for ev in sched_json.get("events") or []:
                t_obj = ev.get("tournament") or {}
                c_obj = t_obj.get("category") or {}
                ctx = f"{c_obj.get('name', '')} {t_obj.get('name', '')}"
                h_name = (ev.get("homeTeam") or {}).get("name") or ""
                a_name = (ev.get("awayTeam") or {}).get("name") or ""
                start_ts = ev.get("startTimestamp")
                if not h_name or not a_name or not ev.get("id"):
                    continue
                scheduled_pool.append({
                    "id": ev.get("id"),
                    "ctx": ctx,
                    "homeSig": build_team_sig(h_name, ctx),
                    "awaySig": build_team_sig(a_name, ctx),
                    "dt": datetime.fromtimestamp(start_ts, tz=timezone.utc) if start_ts else None,
                })

        print(f"SofaScore Global Pool loaded: {len(scheduled_pool)} matches across {len(date_strs)} dates.")
        paired_targets = []

        for m in unmatched:
            ko_dt = parse_iso_ts(m.get("kickoff"))
            ctx_hint = f"{m.get('leagueEn', '')} {m.get('leagueCh', '')}"
            h_sig = build_team_sig(m.get("homeEn") or m.get("home") or "", ctx_hint)
            a_sig = build_team_sig(m.get("awayEn") or m.get("away") or "", ctx_hint)

            best_ev = None
            best_sc = 0.0
            for sev in scheduled_pool:
                diff_hr = 99.0
                if ko_dt and sev["dt"]:
                    diff_hr = abs((ko_dt - sev["dt"]).total_seconds()) / 3600.0
                    if diff_hr > 22.0:
                        continue
                close_t = diff_hr <= 4.5 or bool(re.search(r"international|friendly|women|u2", f"{ctx_hint} {sev['ctx']}", re.I))
                sh1 = team_similarity(h_sig, sev["homeSig"], close_t)
                sa1 = team_similarity(a_sig, sev["awaySig"], close_t)
                sh2 = team_similarity(h_sig, sev["awaySig"], close_t)
                sa2 = team_similarity(a_sig, sev["homeSig"], close_t)

                sc_dir = (sh1 + sa1) if ((sh1 >= 0.68 and sa1 >= 0.68) or (sh1 >= 0.90 and sa1 >= 0.50) or (sa1 >= 0.90 and sh1 >= 0.50)) else 0.0
                sc_swp = (sh2 + sa2 - 0.04) if (sh2 >= 0.80 and sa2 >= 0.80) else 0.0
                sc = max(sc_dir, sc_swp)
                if sc > best_sc:
                    best_sc = sc
                    best_ev = sev

            if best_ev:
                paired_targets.append((m, best_ev))

        filled_count = 0
        for m, sev in take_limit(paired_targets, 120):
            odds_json = await page.evaluate(
                """async (evId) => {
                    try {
                        const r = await fetch(`https://www.sofascore.com/api/v1/event/${evId}/odds/1/all`);
                        if (!r.ok) return null;
                        return await r.json();
                    } catch (e) { return null; }
                }""",
                sev["id"],
            )
            if not m.get("kickoff") and sev["dt"]:
                m["kickoff"] = sev["dt"].astimezone(HKT).isoformat()

            if not isinstance(odds_json, dict):
                continue
            target_mid = line_midpoint(m.get("line") or "2.5")
            best_sharp = None
            best_dist = 999.0

            for mkt in odds_json.get("markets") or []:
                if mkt.get("isLive"):
                    continue
                m_name = str(mkt.get("marketName") or "").lower()
                if not (mkt.get("marketId") == 9 or "match goals" in m_name or "asian total" in m_name or m_name == "over/under"):
                    continue
                cg = str(mkt.get("choiceGroup") or "").strip()
                if not cg:
                    continue
                over_c = None
                under_c = None
                for ch in mkt.get("choices") or []:
                    cname = str(ch.get("name") or "").lower()
                    if "over" in cname:
                        over_c = ch
                    elif "under" in cname:
                        under_c = ch
                o_dec = parse_fractional_odd(over_c)
                u_dec = parse_fractional_odd(under_c)
                if o_dec and u_dec and o_dec > 1.04 and u_dec > 1.04:
                    dist = abs(line_midpoint(cg) - target_mid) + 0.15 * abs(o_dec - u_dec)
                    if dist < best_dist:
                        best_dist = dist
                        best_sharp = {
                            "line": cg,
                            "over": round(o_dec, 3),
                            "under": round(u_dec, 3),
                            "book": "Global Sharp (B365/Sofa)",
                            "tier": 2,
                        }
            if best_sharp:
                m["pinnacle"] = best_sharp
                filled_count += 1

        print(f"SofaScore Global backfill enriched {filled_count} / {len(unmatched)} remaining HKJC matches.")
    except Exception as exc:
        print(f"SofaScore Global enrichment notice: {exc}")
    finally:
        await browser.close()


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
                diff_hr = 99.0
                if ko_dt and p_dt:
                    diff_hr = abs((ko_dt - p_dt).total_seconds()) / 3600.0
                    if diff_hr > 22.0:
                        continue
                close_t = diff_hr <= 4.5 or bool(re.search(r"international|friendly|women|u2", f"{ctx_hint} {pev.get('ctx', '')}", re.I))
                sh1 = team_similarity(h_sig, pev["homeSig"], close_t)
                sa1 = team_similarity(a_sig, pev["awaySig"], close_t)
                sh2 = team_similarity(h_sig, pev["awaySig"], close_t)
                sa2 = team_similarity(a_sig, pev["homeSig"], close_t)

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


async def deep_scroll_all_containers(page, rounds: int = 15):
    """Scrolls both outer window and HKJC's inner virtualized scroll containers."""
    for _ in range(rounds):
        try:
            await page.evaluate(
                """() => {
                    window.scrollBy(0, 950);
                    const allEls = document.querySelectorAll('div, main, section');
                    for (const el of allEls) {
                        if (el.scrollHeight > el.clientHeight + 120) {
                            const st = window.getComputedStyle(el);
                            if (st.overflowY === 'auto' || st.overflowY === 'scroll' || st.overflow === 'auto') {
                                el.scrollTop = el.scrollTop + 950;
                            }
                        }
                    }
                    const moreBtns = Array.from(document.querySelectorAll('button, div[role="button"], span'));
                    for (const b of moreBtns) {
                        const txt = (b.textContent || '').trim().toLowerCase();
                        if (txt === 'more' || txt === 'show more' || txt === 'load more' || txt === '顯示更多') {
                            b.click();
                        }
                    }
                }"""
            )
            await page.wait_for_timeout(750)
        except Exception:
            break


async def scrape_with_browser(pw, use_firefox: bool = False) -> list:
    captured_nodes = []
    captured_gql_templates = []
    engine_label = "firefox" if use_firefox else "chromium"
    browser_type = pw.firefox if use_firefox else pw.chromium
    launch_args = [] if use_firefox else ["--disable-blink-features=AutomationControlled", "--no-sandbox"]

    browser = await browser_type.launch(headless=True, args=launch_args)
    context = await browser.new_context(
        locale="en-US",
        timezone_id="Asia/Hong_Kong",
        viewport={"width": 1440, "height": 1080},
    )
    page = await context.new_page()

    if not use_firefox:
        try:
            cdp = await context.new_cdp_session(page)
            await cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
        except Exception:
            pass

    def handle_request(request):
        if "graphql" in request.url.lower() and request.method.upper() == "POST":
            try:
                raw_post = request.post_data
                if not raw_post:
                    return
                parsed = json.loads(raw_post)
                candidates = parsed if isinstance(parsed, list) else [parsed]
                clean_hdrs = {
                    k: v for k, v in request.headers.items()
                    if not k.startswith(":") and k.lower() not in ("content-length", "host")
                }
                for item in candidates:
                    if not isinstance(item, dict):
                        continue
                    q_str = str(item.get("query") or "")
                    v_obj = item.get("variables")
                    if "foPools" in q_str and isinstance(v_obj, dict):
                        captured_gql_templates.append({
                            "url": request.url,
                            "headers": clean_hdrs,
                            "body": item,
                        })
            except Exception:
                pass

    async def handle_response(response):
        if "graphql" in response.url.lower() and response.status == 200:
            try:
                body = await response.json()
                extract_matches_recursive(body, captured_nodes)
            except Exception:
                pass

    page.on("request", handle_request)
    page.on("response", handle_response)

    target_urls = (
        "https://bet.hkjc.com/en/football/hil",
        "https://bet.hkjc.com/en/football/home",
        "https://bet.hkjc.com/ch/football/hil",
    )

    try:
        for t_url in target_urls:
            try:
                await page.goto(t_url, wait_until="domcontentloaded", timeout=40000)
                await page.wait_for_timeout(3500)
                await deep_scroll_all_containers(page, rounds=15 if "en/football/hil" in t_url else 8)
            except Exception as nav_err:
                print(f"Navigation notice on {t_url}: {nav_err}")

        today_str = datetime.now(HKT).strftime("%Y-%m-%d")
        future_str = (datetime.now(HKT) + timedelta(days=10)).strftime("%Y-%m-%d")

        # Stage A: Replay HKJC's exact live captured GraphQL queries across indices 1..600 (+10 days)
        seen_ops = set()
        for tmpl in captured_gql_templates:
            op_sig = str(tmpl["body"].get("operationName") or "") + "_" + str(len(str(tmpl["body"].get("query") or "")))
            if op_sig in seen_ops:
                continue
            seen_ops.add(op_sig)

            for page_idx in range(0, 6):
                s_idx = page_idx * 100 + 1
                e_idx = (page_idx + 1) * 100
                cloned = copy.deepcopy(tmpl["body"])
                vars_dict = cloned.get("variables") or {}

                if "startIndex" in vars_dict:
                    vars_dict["startIndex"] = s_idx
                if "endIndex" in vars_dict:
                    vars_dict["endIndex"] = e_idx
                if "startDate" in vars_dict and vars_dict["startDate"] is not None:
                    vars_dict["startDate"] = today_str
                if "endDate" in vars_dict and vars_dict["endDate"] is not None:
                    vars_dict["endDate"] = future_str
                cloned["variables"] = vars_dict

                batch_nodes = []
                res_json = await page.evaluate(
                    """async ({ url, headers, payload }) => {
                        try {
                            const r = await fetch(url, {
                                method: "POST",
                                headers: headers,
                                body: JSON.stringify(payload)
                            });
                            if (!r.ok) return null;
                            return await r.json();
                        } catch (e) { return null; }
                    }""",
                    {"url": tmpl["url"], "headers": tmpl["headers"], "payload": cloned},
                )
                if res_json:
                    extract_matches_recursive(res_json, batch_nodes)
                    captured_nodes.extend(batch_nodes)
                if not batch_nodes and page_idx >= 1:
                    break

        # Stage B: Fallback paginated GraphQL query across 1..500 (+10 days)
        for page_idx in range(0, 5):
            s_idx = page_idx * 100 + 1
            e_idx = (page_idx + 1) * 100
            gql_payload = {
                "operationName": "matchList",
                "query": HKJC_FALLBACK_QUERY,
                "variables": {
                    "startIndex": s_idx,
                    "endIndex": e_idx,
                    "startDate": today_str,
                    "endDate": future_str,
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
                    } catch (e) { return null; }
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
        print(f"Total unique HKJC GraphQL match nodes merged: {len(merged_nodes)}")

        league_hints = {
            str((n.get("tournament") or {}).get("name_en") or "")
            for n in merged_nodes
            if isinstance(n, dict)
        }
        pin_events = fetch_dynamic_sharp_lines(league_hints)
        print(f"Loaded ESPN teams: {len(espn_form)} | OddsAPI EU+UK events: {len(pin_events)}")

        matches = parse_hkjc_matches(merged_nodes, opening_map, espn_form, pin_events)
        await scrape_sofascore_global_for_unmatched(pw, matches)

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
                "version": "27.2",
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
        "version": "27.2",
        "updatedAt": datetime.now(HKT).isoformat(),
        "matchCount": len(matches),
        "matches": matches,
    }
    DATA_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Successfully wrote v27.2 full-schedule data/hkjc_hilo.json")


if __name__ == "__main__":
    asyncio.run(main())
