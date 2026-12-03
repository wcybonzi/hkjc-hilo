import asyncio
import copy
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from playwright.async_api import async_playwright

HKT = timezone(timedelta(hours=8))
OUT_PATH = os.path.join("data", "hkjc_hilo.json")

LIVE_OR_DONE_STATUSES = {
    "INPLAY", "LIVE", "STARTED", "FIRSTHALF", "HALFTIME", "SECONDHALF",
    "COMPLETED", "FINISHED", "ENDED", "FINAL", "RESULT", "CLOSED",
    "CANCELLED", "POSTPONED", "ABANDONED", "VOID", "SUSPENDED"
}

PREFERRED_LINES = ("2.5", "2.0/2.5", "2.5/3.0", "2.0", "3.0", "3.0/3.5", "1.5/2.0", "3.5", "1.5", "4.0")
LINE_PRIORITY = {ln: idx for idx, ln in enumerate(PREFERRED_LINES)}

DIRECT_GQL_ENDPOINT = "https://info.cld.hkjc.com/graphql/base/"

INLINE_ENUM_LIST = chr(91) + "HIL, HAD" + chr(93)
DIRECT_GQL_QUERY = f"""
query matchList($startIndex: Int, $endIndex: Int, $startDate: String, $endDate: String) {{
  matches(startIndex: $startIndex, endIndex: $endIndex, startDate: $startDate, endDate: $endDate, fbOddsTypesM: {INLINE_ENUM_LIST}) {{
    id
    frontEndId
    matchDate
    kickOffTime
    status
    homeTeam {{ name_ch name_en }}
    awayTeam {{ name_ch name_en }}
    tournament {{ name_ch name_en }}
    foPools(oddsTypes: {INLINE_ENUM_LIST}) {{
      oddsType
      status
      lines {{
        lineId
        status
        condition
        combinations {{
          str
          status
          currentOdds
        }}
      }}
    }}
  }}
}}
"""

STEALTH_INIT_JS = r"""
() => {
  try {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    window.chrome = window.chrome || { runtime: {} };
    Object.defineProperty(navigator, 'languages', { get: () => Array.of('zh-HK', 'zh-TW', 'zh', 'en-US', 'en') });
    Object.defineProperty(navigator, 'plugins', { get: () => Array.of(1, 2, 3, 4) });
  } catch (e) {}
}
"""


def line_rank(line_str):
    return LINE_PRIORITY.get(str(line_str or "").strip(), 999)


def has_cjk(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def is_ascii_english(text):
    s = str(text or "").strip()
    return bool(s) and not has_cjk(s) and any("a" <= c.lower() <= "z" for c in s)


def shin_devig_2way(odds_h, odds_l):
    pi_h = 1.0 / max(1.02, float(odds_h or 1.85))
    pi_l = 1.0 / max(1.02, float(odds_l or 1.85))
    s = pi_h + pi_l
    if s <= 1.0001:
        return pi_h / s, pi_l / s
    z_lo, z_hi = 0.0, min(0.45, (s - 1.0) * 1.95)
    for _ in range(24):
        z = 0.5 * (z_lo + z_hi)
        p1 = (math.sqrt(z * z + 4.0 * (1.0 - z) * (pi_h * pi_h / s)) - z) / (2.0 * (1.0 - z))
        p2 = (math.sqrt(z * z + 4.0 * (1.0 - z) * (pi_l * pi_l / s)) - z) / (2.0 * (1.0 - z))
        if p1 + p2 > 1.0:
            z_lo = z
        else:
            z_hi = z
    zs = 0.5 * (z_lo + z_hi)
    po = (math.sqrt(zs * zs + 4.0 * (1.0 - zs) * (pi_h * pi_h / s)) - zs) / (2.0 * (1.0 - zs))
    pu = (math.sqrt(zs * zs + 4.0 * (1.0 - zs) * (pi_l * pi_l / s)) - zs) / (2.0 * (1.0 - zs))
    norm = po + pu
    return po / norm, pu / norm


def poisson_pmf(k, lam):
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))


def single_line_ev(single_line, lam, odds_h, odds_l):
    L = float(single_line)
    is_int = abs(L - round(L)) < 0.01
    p_under = 0.0
    p_push = 0.0
    if is_int:
        L0 = int(round(L))
        for k in range(L0):
            p_under += poisson_pmf(k, lam)
        p_push = poisson_pmf(L0, lam)
    else:
        for k in range(int(math.floor(L)) + 1):
            p_under += poisson_pmf(k, lam)
    p_over = max(0.0, 1.0 - p_under - p_push)
    ev_over = p_over * (odds_h - 1.0) - p_under
    ev_under = p_under * (odds_l - 1.0) - p_over
    return ev_over, ev_under


def solve_market_implied_lambda(line_str, odds_h, odds_l):
    p_over, p_under = shin_devig_2way(odds_h, odds_l)
    fair_h = 1.0 / max(0.03, p_over)
    fair_l = 1.0 / max(0.03, p_under)
    clean = str(line_str or "2.5").strip()
    parts = [float(x) for x in clean.split("/") if x] if "/" in clean else [float(clean or 2.5)]

    lo, hi = 0.65, 5.85
    for _ in range(28):
        mid = 0.5 * (lo + hi)
        if len(parts) == 2:
            l1, l2 = parts
            eo1, eu1 = single_line_ev(l1, mid, fair_h, fair_l)
            eo2, eu2 = single_line_ev(l2, mid, fair_h, fair_l)
            diff = 0.5 * (eo1 + eo2) - 0.5 * (eu1 + eu2)
        else:
            l0, = parts
            eo, eu = single_line_ev(l0, mid, fair_h, fair_l)
            diff = eo - eu
        if diff < 0:
            lo = mid
        else:
            hi = mid
    return round(0.5 * (lo + hi), 4)


def load_previous_memory():
    if not os.path.exists(OUT_PATH):
        return {}
    try:
        with open(OUT_PATH, "r", encoding="utf-8") as f:
            payload = json.load(f)
        items = payload.get("matches", []) if isinstance(payload, dict) else payload
        mem = {}
        for m in items:
            mid = str(m.get("id") or m.get("code") or "").strip()
            if mid:
                mem[mid] = m
        return mem
    except Exception:
        return {}


def normalize_line(raw_line):
    s = str(raw_line or "").strip().replace(" ", "")
    return s.replace(chr(91), "").replace(chr(93), "")


def parse_odd_float(raw_val):
    if raw_val is None:
        return 0.0
    s = str(raw_val).strip().replace(",", "")
    if "@" in s:
        s = s.rsplit("@", 1).pop()
    try:
        return float(s)
    except Exception:
        return 0.0


def parse_kickoff_to_ms(val):
    if not val:
        return 0
    s = str(val).strip()
    if s.isdigit():
        num = int(s)
        return num if num > 10_000_000_000 else num * 1000
    if len(s) <= 10 or ("T" not in s and ":" not in s):
        return 0
    try:
        if s.endswith("Z"):
            s = s[:len(s) - 1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=HKT)
        return int(dt.timestamp() * 1000)
    except Exception:
        return 0


def extract_bilingual_names(node, side_key):
    t = node.get(side_key) or {}
    if isinstance(t, dict):
        ch = t.get("name_ch") or t.get("nameCh") or t.get("chName") or ""
        en = t.get("name_en") or t.get("nameEn") or t.get("enName") or ""
        generic_name = str(t.get("name") or t.get("shortName") or "").strip()
        if generic_name:
            if has_cjk(generic_name) and not ch:
                ch = generic_name
            elif is_ascii_english(generic_name) and not en:
                en = generic_name
        return str(ch).strip(), str(en).strip()
    raw_str = str(t).strip()
    if has_cjk(raw_str):
        return raw_str, ""
    if is_ascii_english(raw_str):
        return "", raw_str
    return raw_str, ""


def extract_bilingual_league(tourn):
    if isinstance(tourn, dict):
        ch = tourn.get("name_ch") or tourn.get("nameCh") or tourn.get("shortName_ch") or ""
        en = tourn.get("name_en") or tourn.get("nameEn") or tourn.get("shortName_en") or ""
        generic_name = str(tourn.get("name") or tourn.get("shortName") or "").strip()
        if generic_name:
            if has_cjk(generic_name) and not ch:
                ch = generic_name
            elif is_ascii_english(generic_name) and not en:
                en = generic_name
        return str(ch).strip(), str(en).strip()
    s = str(tourn or "").strip()
    return (s, "") if has_cjk(s) else ("", s)


def extract_pools_from_match(node):
    best_hilo = None
    had = {"H": 0.0, "D": 0.0, "A": 0.0}

    pools = node.get("foPools") or node.get("pools") or node.get("oddsPools") or []
    hilo_candidates = {}

    for pool in pools:
        if not isinstance(pool, dict):
            continue
        ptype = str(pool.get("oddsType") or pool.get("poolType") or pool.get("type") or "").upper()
        lines = pool.get("lines") or [pool]

        if ptype == "HAD":
            for ln in lines:
                for comb in (ln.get("combinations") or ln.get("selections") or []):
                    sel = str(comb.get("str") or comb.get("selection") or comb.get("code") or "").upper()
                    odd = parse_odd_float(comb.get("currentOdds") or comb.get("odds"))
                    if sel in ("H", "HOME", "1", "主") and odd > 1.0:
                        had["H"] = odd
                    elif sel in ("D", "DRAW", "X", "和") and odd > 1.0:
                        had["D"] = odd
                    elif sel in ("A", "AWAY", "2", "客") and odd > 1.0:
                        had["A"] = odd

        if ptype in ("HIL", "HILO", "MHL"):
            for ln in lines:
                status_str = str(ln.get("status") or pool.get("status") or "AVAILABLE").upper()
                if status_str in ("UNAVAILABLE", "SUSPENDED", "CLOSED", "REFUND"):
                    continue
                cond = normalize_line(ln.get("condition") or ln.get("line") or pool.get("condition") or "")
                high_odd, low_odd = 0.0, 0.0
                for comb in (ln.get("combinations") or ln.get("selections") or []):
                    sel = str(comb.get("str") or comb.get("selection") or comb.get("code") or "").upper()
                    odd = parse_odd_float(comb.get("currentOdds") or comb.get("odds"))
                    if sel in ("H", "HIGH", "OVER", "O", "大") and 1.04 <= odd <= 7.50:
                        high_odd = odd
                    elif sel in ("L", "LOW", "UNDER", "U", "細") and 1.04 <= odd <= 7.50:
                        low_odd = odd
                if high_odd > 1.0 and low_odd > 1.0:
                    key = cond if cond else "2.5"
                    hilo_candidates[key] = (key, high_odd, low_odd)

    for pref in PREFERRED_LINES:
        if pref in hilo_candidates:
            best_hilo = hilo_candidates[pref]
            break
    if not best_hilo and hilo_candidates:
        best_hilo = next(iter(hilo_candidates.values()))

    return best_hilo, had


def walk_graphql_matches(obj, collected, had_cache, en_cache, now_ms):
    if isinstance(obj, list):
        for item in obj:
            walk_graphql_matches(item, collected, had_cache, en_cache, now_ms)
        return
    if not isinstance(obj, dict):
        return

    front_id = str(obj.get("frontEndId") or obj.get("matchCode") or "").strip().upper()
    has_teams = ("homeTeam" in obj and "awayTeam" in obj)

    if front_id.startswith("FB") and has_teams:
        status_raw = str(obj.get("status") or obj.get("matchStatus") or "DEFINED").upper()
        if status_raw in LIVE_OR_DONE_STATUSES:
            return

        ko_raw = obj.get("kickOffTime") or obj.get("matchTime") or obj.get("startTime") or ""
        ko_ms = parse_kickoff_to_ms(ko_raw)
        if ko_ms > 0 and ko_ms <= now_ms - 60_000:
            return

        home_ch, home_en = extract_bilingual_names(obj, "homeTeam")
        away_ch, away_en = extract_bilingual_names(obj, "awayTeam")
        league_ch, league_en = extract_bilingual_league(obj.get("tournament"))

        if home_en or away_en or league_en:
            prev_en = en_cache.get(front_id, {})
            en_cache[front_id] = {
                "homeEn": home_en or prev_en.get("homeEn", ""),
                "awayEn": away_en or prev_en.get("awayEn", ""),
                "leagueEn": league_en or prev_en.get("leagueEn", "")
            }

        best_hilo, had = extract_pools_from_match(obj)
        if had["H"] > 1.0 and had["A"] > 1.0:
            had_cache[front_id] = had
            if front_id in collected:
                collected[front_id]["hadHome"] = had["H"]
                collected[front_id]["hadDraw"] = had["D"]
                collected[front_id]["hadAway"] = had["A"]

        cached_en = en_cache.get(front_id, {})
        final_home_en = home_en or cached_en.get("homeEn", "")
        final_away_en = away_en or cached_en.get("awayEn", "")
        final_league_en = league_en or cached_en.get("leagueEn", "")

        if front_id in collected:
            if home_ch:
                collected[front_id]["home"] = home_ch
            if away_ch:
                collected[front_id]["away"] = away_ch
            if league_ch:
                collected[front_id]["league"] = league_ch
            if final_home_en:
                collected[front_id]["homeEn"] = final_home_en
            if final_away_en:
                collected[front_id]["awayEn"] = final_away_en
            if final_league_en:
                collected[front_id]["leagueEn"] = final_league_en

        if best_hilo and (home_ch or final_home_en) and (away_ch or final_away_en):
            line_str, h_odd, l_odd = best_hilo
            merged_had = had if had["H"] > 1.0 else had_cache.get(front_id, {"H": 0.0, "D": 0.0, "A": 0.0})
            existing = collected.get(front_id)

            should_take = False
            if not existing:
                should_take = True
            else:
                new_rank = line_rank(line_str)
                old_rank = line_rank(existing["line"])
                if new_rank <= old_rank:
                    should_take = True

            if should_take:
                prev_home_ch = existing.get("home", "") if existing else ""
                prev_away_ch = existing.get("away", "") if existing else ""
                prev_league_ch = existing.get("league", "") if existing else ""
                collected[front_id] = {
                    "id": front_id,
                    "league": league_ch or prev_league_ch or final_league_en or "足球賽事",
                    "leagueEn": final_league_en,
                    "home": home_ch or prev_home_ch or final_home_en,
                    "away": away_ch or prev_away_ch or final_away_en,
                    "homeEn": final_home_en,
                    "awayEn": final_away_en,
                    "kickoffMs": ko_ms or (existing.get("kickoffMs", 0) if existing else 0),
                    "line": line_str,
                    "oddsHigh": round(h_odd, 2),
                    "oddsLow": round(l_odd, 2),
                    "hadHome": merged_had["H"],
                    "hadDraw": merged_had["D"],
                    "hadAway": merged_had["A"]
                }

    for v in obj.values():
        if isinstance(v, (dict, list)):
            walk_graphql_matches(v, collected, had_cache, en_cache, now_ms)


DOM_EXTRACT_JS = r"""
() => {
  const rows = Array.of();
  const allNodes = Array.from(document.querySelectorAll('tr, div[class*="match"], div[class*="row"], div[class*="item"]'));
  const seen = new Set();
  const openBr = String.fromCharCode(91);
  const closeBr = String.fromCharCode(93);

  for (const el of allNodes) {
    const txt = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (!txt || txt.length > 380) continue;
    const allCodes = txt.match(/\bFB\d{4}\b/g) || Array.of();
    if (allCodes.length !== 1) continue;
    const code = allCodes.at(0);
    if (seen.has(code)) continue;

    let line = '2.5';
    const bIdx = txt.indexOf(openBr);
    const eIdx = bIdx >= 0 ? txt.indexOf(closeBr, bIdx + 1) : -1;
    if (bIdx >= 0 && eIdx > bIdx && (eIdx - bIdx) <= 10) {
      const cand = txt.slice(bIdx + 1, eIdx).trim();
      if (/^\d+(\.\d+)?(\/\d+(\.\d+)?)?$/.test(cand)) line = cand;
    }

    const vsMatch = txt.match(/([^\d\s]{2,28}(?:\s+[A-Za-z0-9.&'-]{2,20}){0,3})\s+(?:對|vs|VS|v)\s+([^\d\s]{2,28}(?:\s+[A-Za-z0-9.&'-]{2,20}){0,3})/);
    const oddsMatches = txt.match(/\b[1-6]\.\d{2}\b/g) || Array.of();
    if (vsMatch && oddsMatches.length >= 2) {
      seen.add(code);
      const dtMatch = txt.match(/(\d{2})\/(\d{2})\s+(\d{2}):(\d{2})/);
      rows.push({
        id: code,
        home: vsMatch.at(1).trim(),
        away: vsMatch.at(2).trim(),
        line: line,
        oddsHigh: parseFloat(oddsMatches.at(-2)),
        oddsLow: parseFloat(oddsMatches.at(-1)),
        dmStr: dtMatch ? dtMatch.at(0) : ''
      });
    }
  }
  return rows;
}
"""

INPAGE_GQL_FETCH_JS = r"""
async ({ url, bodyStr }) => {
  try {
    const r = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: bodyStr,
      credentials: 'omit',
      cache: 'no-store'
    });
    if (!r.ok) return { ok: false, status: r.status };
    const data = await r.json();
    return { ok: true, data };
  } catch (err) {
    return { ok: false, err: String(err) };
  }
}
"""


def parse_ddmm_hhmm_hkt(dm_str, now_hkt):
    if not dm_str:
        return 0
    m = re.match(r"(\d{2})/(\d{2})\s+(\d{2}):(\d{2})", dm_str.strip())
    if not m:
        return 0
    dd, mm, hh, mi = (int(x) for x in m.groups())
    yr = now_hkt.year
    if mm == 1 and now_hkt.month == 12:
        yr += 1
    try:
        dt = datetime(yr, mm, dd, hh, mi, tzinfo=HKT)
        return int(dt.timestamp() * 1000)
    except Exception:
        return 0


async def wait_until_hkjc_populated(page, collected, before_cnt, max_wait_ms=16000):
    waited = 0
    step = 800
    while waited < max_wait_ms:
        if len(collected) > before_cnt:
            await page.wait_for_timeout(900)
            return True
        try:
            has_fb = await page.evaluate("() => /FB\\d{4}/.test(document.body ? document.body.innerText : '')")
            if has_fb:
                await page.wait_for_timeout(800)
                return True
        except Exception:
            pass
        await page.wait_for_timeout(step)
        waited += step
    return False


async def run_engine_scrape(p, engine_name, now_dt, now_ms, start_d, end_d, collected, had_cache, en_cache):
    gql_templates = {}
    if engine_name == "chromium":
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--window-size=1440,2600"
            ]
        )
        ver = browser.version
        native_ua = (
            f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{ver} Safari/537.36"
        )
        context = await browser.new_context(
            viewport={"width": 1440, "height": 2600},
            locale="zh-HK",
            timezone_id="Asia/Hong_Kong",
            user_agent=native_ua
        )
    else:
        browser = await p.firefox.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": 1440, "height": 2600},
            locale="zh-HK",
            timezone_id="Asia/Hong_Kong"
        )

    await context.add_init_script(STEALTH_INIT_JS)
    page = await context.new_page()

    if engine_name == "chromium":
        try:
            cdp = await context.new_cdp_session(page)
            await cdp.send("Network.enable")
            await cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
        except Exception:
            pass

    async def on_response(response):
        url = response.url
        if "graphql" not in url.lower() or response.status != 200:
            return
        try:
            req = response.request
            if req.method == "POST" and req.post_data:
                body_json = json.loads(req.post_data)
                if isinstance(body_json, dict) and "variables" in body_json:
                    p_str = json.dumps(body_json)
                    lang_key = "en" if ('"en"' in p_str.lower() or "/en/" in page.url.lower()) else "ch"
                    if ("HIL" in p_str.upper() or "MATCH" in p_str.upper()) and lang_key not in gql_templates:
                        gql_templates[lang_key] = (url, body_json)
            data = await response.json()
            walk_graphql_matches(data, collected, had_cache, en_cache, now_ms)
        except Exception:
            pass

    page.on("response", on_response)

    pages_to_visit = (
        ("https://bet.hkjc.com/ch/football/home", "ch", 6),
        ("https://bet.hkjc.com/ch/football/hil", "ch", 22),
        ("https://bet.hkjc.com/en/football/hil", "en", 18),
    )

    for target_url, lang_tag, scroll_steps in pages_to_visit:
        try:
            before_cnt = len(collected)
            resp = await page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
            status_code = resp.status if resp else 0
            await wait_until_hkjc_populated(page, collected, before_cnt, max_wait_ms=16000)
            title_txt = await page.title()
            print(f"Engine={engine_name} | URL={target_url} | HTTP={status_code} | title='{title_txt[:36]}' | collected={len(collected)}")

            for _ in range(scroll_steps):
                await page.mouse.wheel(0, 1700)
                await page.wait_for_timeout(260)

            if "hil" in target_url:
                dom_rows = await page.evaluate(DOM_EXTRACT_JS)
                for r in (dom_rows or []):
                    fid = r["id"]
                    ko_dom = parse_ddmm_hhmm_hkt(r.get("dmStr", ""), now_dt)
                    if ko_dom > 0 and ko_dom <= now_ms - 60_000:
                        continue
                    if lang_tag == "en":
                        en_cache[fid] = {
                            "homeEn": r["home"],
                            "awayEn": r["away"],
                            "leagueEn": en_cache.get(fid, {}).get("leagueEn", "")
                        }
                        if fid in collected:
                            collected[fid]["homeEn"] = r["home"]
                            collected[fid]["awayEn"] = r["away"]
                    elif fid not in collected:
                        had_m = had_cache.get(fid, {"H": 0.0, "D": 0.0, "A": 0.0})
                        en_m = en_cache.get(fid, {})
                        collected[fid] = {
                            "id": fid,
                            "league": "足智彩賽事",
                            "leagueEn": en_m.get("leagueEn", ""),
                            "home": r["home"],
                            "away": r["away"],
                            "homeEn": en_m.get("homeEn", ""),
                            "awayEn": en_m.get("awayEn", ""),
                            "kickoffMs": ko_dom,
                            "line": r["line"],
                            "oddsHigh": round(float(r["oddsHigh"]), 2),
                            "oddsLow": round(float(r["oddsLow"]), 2),
                            "hadHome": had_m["H"],
                            "hadDraw": had_m["D"],
                            "hadAway": had_m["A"]
                        }
        except Exception as e:
            print(f"Engine={engine_name} navigation note ({target_url}): {e}")

    for lang_key, (gql_url, base_payload) in list(gql_templates.items()):
        for s_idx, e_idx in ((1, 100), (101, 200), (201, 300), (301, 400)):
            mod_body = copy.deepcopy(base_payload)
            vars_dict = mod_body.get("variables")
            if isinstance(vars_dict, dict):
                if "startIndex" in vars_dict:
                    vars_dict["startIndex"] = s_idx
                if "endIndex" in vars_dict:
                    vars_dict["endIndex"] = e_idx
                if "startDate" in vars_dict and vars_dict["startDate"]:
                    vars_dict["startDate"] = start_d
                if "endDate" in vars_dict and vars_dict["endDate"]:
                    vars_dict["endDate"] = end_d
            try:
                res_obj = await page.evaluate(
                    INPAGE_GQL_FETCH_JS,
                    {"url": gql_url, "bodyStr": json.dumps(mod_body)}
                )
                if isinstance(res_obj, dict) and res_obj.get("ok") and res_obj.get("data"):
                    walk_graphql_matches(res_obj["data"], collected, had_cache, en_cache, now_ms)
            except Exception:
                pass

    if len(collected) < 25:
        for s_idx, e_idx in ((1, 100), (101, 200), (201, 300)):
            direct_payload = {
                "operationName": "matchList",
                "query": DIRECT_GQL_QUERY,
                "variables": {
                    "startIndex": s_idx,
                    "endIndex": e_idx,
                    "startDate": start_d,
                    "endDate": end_d
                }
            }
            try:
                res_obj = await page.evaluate(
                    INPAGE_GQL_FETCH_JS,
                    {"url": DIRECT_GQL_ENDPOINT, "bodyStr": json.dumps(direct_payload)}
                )
                if isinstance(res_obj, dict) and res_obj.get("ok") and res_obj.get("data"):
                    walk_graphql_matches(res_obj["data"], collected, had_cache, en_cache, now_ms)
            except Exception:
                pass

    await browser.close()


async def scrape_hkjc():
    prev_mem = load_previous_memory()
    now_dt = datetime.now(HKT)
    now_ms = int(now_dt.timestamp() * 1000)
    start_d = now_dt.strftime("%Y-%m-%d")
    end_d = (now_dt + timedelta(days=8)).strftime("%Y-%m-%d")

    collected = {}
    had_cache = {}
    en_cache = {}
    engine_used = "chromium-stealth"

    async with async_playwright() as p:
        await run_engine_scrape(p, "chromium", now_dt, now_ms, start_d, end_d, collected, had_cache, en_cache)
        if len(collected) < 8:
            print(f"Chromium collected {len(collected)} matches; installing & launching Firefox on-demand failover...")
            subprocess.run([sys.executable, "-m", "playwright", "install", "--with-deps", "firefox"], check=False)
            engine_used = "firefox-gecko"
            await run_engine_scrape(p, "firefox", now_dt, now_ms, start_d, end_d, collected, had_cache, en_cache)

    scraped_fresh_count = len(collected)
    if scraped_fresh_count == 0:
        print("ERROR: 0 live matches scraped from HKJC! Check if HKJC is in scheduled maintenance.")
        sys.exit(1)

    now_hkt_str = now_dt.strftime("%d/%m %H:%M:%S")
    final_matches = []
    changed_count = 0
    new_added_count = 0
    english_names_count = 0

    for fid, cur in collected.items():
        if cur["kickoffMs"] and cur["kickoffMs"] <= now_ms - 60_000:
            continue

        en_info = en_cache.get(fid, {})
        if not cur.get("homeEn") and en_info.get("homeEn"):
            cur["homeEn"] = en_info["homeEn"]
        if not cur.get("awayEn") and en_info.get("awayEn"):
            cur["awayEn"] = en_info["awayEn"]
        if not cur.get("leagueEn") and en_info.get("leagueEn"):
            cur["leagueEn"] = en_info["leagueEn"]

        prev = prev_mem.get(fid, {})
        is_brand_new = not bool(prev)
        if is_brand_new and len(prev_mem) > 0:
            new_added_count += 1

        if not cur.get("homeEn") and prev.get("homeEn"):
            cur["homeEn"] = prev["homeEn"]
        if not cur.get("awayEn") and prev.get("awayEn"):
            cur["awayEn"] = prev["awayEn"]
        if not cur.get("leagueEn") and prev.get("leagueEn"):
            cur["leagueEn"] = prev["leagueEn"]

        if cur.get("homeEn") and cur.get("awayEn"):
            english_names_count += 1

        open_line = str(prev.get("openLine") or prev.get("line") or cur["line"]).strip()
        open_h = float(prev.get("openHigh") or cur["oddsHigh"])
        open_l = float(prev.get("openLow") or cur["oddsLow"])
        open_mkt_lam = float(prev.get("openMarketLambda") or 0.0)
        if open_mkt_lam < 0.5:
            open_mkt_lam = solve_market_implied_lambda(open_line, open_h, open_l)

        last_line = str(prev.get("line") or open_line).strip()
        last_h = float(prev.get("oddsHigh") or open_h)
        last_l = float(prev.get("oddsLow") or open_l)

        moved = (cur["line"] != last_line) or abs(cur["oddsHigh"] - last_h) >= 0.01 or abs(cur["oddsLow"] - last_l) >= 0.01
        if moved:
            changed_count += 1
            prev_h, prev_l = last_h, last_l
        else:
            prev_h = float(prev.get("prevHigh") or open_h)
            prev_l = float(prev.get("prevLow") or open_l)

        hist = list(prev.get("oddsHistory") or [])
        if not hist:
            hist.append({"t": now_hkt_str + " (初盤)", "line": open_line, "h": open_h, "l": open_l})
        else:
            last_pt = hist[len(hist) - 1]
            last_pt_line = str(last_pt.get("line") or cur["line"])
            if last_pt_line != cur["line"] or abs(float(last_pt.get("h", 0)) - cur["oddsHigh"]) >= 0.01 or abs(float(last_pt.get("l", 0)) - cur["oddsLow"]) >= 0.01:
                hist.append({"t": now_hkt_str, "line": cur["line"], "h": cur["oddsHigh"], "l": cur["oddsLow"]})
                if len(hist) > 16:
                    hist = hist[len(hist) - 16:]

        cur["openLine"] = open_line
        cur["openHigh"] = round(open_h, 2)
        cur["openLow"] = round(open_l, 2)
        cur["openMarketLambda"] = round(open_mkt_lam, 4)
        cur["prevHigh"] = round(prev_h, 2)
        cur["prevLow"] = round(prev_l, 2)
        cur["isNewMatch"] = is_brand_new and len(prev_mem) > 0
        cur["oddsHistory"] = hist
        final_matches.append(cur)

    final_matches.sort(key=lambda x: (x["kickoffMs"] if x["kickoffMs"] > 0 else 9_999_999_999_999, x["id"]))

    os.makedirs("data", exist_ok=True)
    out_payload = {
        "version": "v25",
        "engineUsed": engine_used,
        "updatedAtIso": now_dt.isoformat(),
        "updatedAtHkt": now_hkt_str,
        "count": len(final_matches),
        "scrapedFreshCount": scraped_fresh_count,
        "englishNamesCount": english_names_count,
        "newMatchesAddedCount": new_added_count,
        "oddsChangedCount": changed_count,
        "matches": final_matches
    }

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out_payload, f, ensure_ascii=False, indent=2)

    print(
        f"HKT={now_hkt_str} | Engine={engine_used} | Saved={len(final_matches)} "
        f"| English={english_names_count} | New=+{new_added_count} | Moved={changed_count}"
    )


if __name__ == "__main__":
    asyncio.run(scrape_hkjc())
