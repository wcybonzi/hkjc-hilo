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
  } catch (e) {}
}
"""


def line_rank(line_str):
    return LINE_PRIORITY.get(str(line_str or "").strip(), 999)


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


def extract_pools_from_match(node):
    best_hilo = None
    had = {"H": 0.0, "D": 0.0, "A": 0.0}
    pools = node.get("foPools") or node.get("pools") or []
    hilo_candidates = {}

    for pool in pools:
        if not isinstance(pool, dict):
            continue
        ptype = str(pool.get("oddsType") or "").upper()
        lines = pool.get("lines") or [pool]

        if ptype == "HAD":
            for ln in lines:
                for comb in (ln.get("combinations") or []):
                    sel = str(comb.get("str") or "").upper()
                    odd = parse_odd_float(comb.get("currentOdds"))
                    if sel in ("H", "HOME", "1", "主") and odd > 1.0:
                        had["H"] = odd
                    elif sel in ("D", "DRAW", "X", "和") and odd > 1.0:
                        had["D"] = odd
                    elif sel in ("A", "AWAY", "2", "客") and odd > 1.0:
                        had["A"] = odd

        if ptype in ("HIL", "HILO", "MHL"):
            for ln in lines:
                cond = str(ln.get("condition") or "").replace("[", "").replace("]", "").strip()
                high_odd, low_odd = 0.0, 0.0
                for comb in (ln.get("combinations") or []):
                    sel = str(comb.get("str") or "").upper()
                    odd = parse_odd_float(comb.get("currentOdds"))
                    if sel in ("H", "HIGH", "OVER", "O", "大") and 1.04 <= odd <= 7.50:
                        high_odd = odd
                    elif sel in ("L", "LOW", "UNDER", "U", "細") and 1.04 <= odd <= 7.50:
                        low_odd = odd
                if high_odd > 1.0 and low_odd > 1.0:
                    k = cond if cond else "2.5"
                    hilo_candidates[k] = (k, high_odd, low_odd)

    for pref in PREFERRED_LINES:
        if pref in hilo_candidates:
            best_hilo = hilo_candidates[pref]
            break
    if not best_hilo and hilo_candidates:
        best_hilo = next(iter(hilo_candidates.values()))

    return best_hilo, had


def walk_graphql_matches(obj, collected, had_cache, now_ms):
    if isinstance(obj, list):
        for item in obj:
            walk_graphql_matches(item, collected, had_cache, now_ms)
        return
    if not isinstance(obj, dict):
        return

    front_id = str(obj.get("frontEndId") or "").strip().upper()
    if front_id.startswith("FB") and "homeTeam" in obj:
        status_raw = str(obj.get("status") or "").upper()
        if status_raw in LIVE_OR_DONE_STATUSES:
            return

        ko_ms = parse_kickoff_to_ms(obj.get("kickOffTime") or obj.get("matchTime"))
        if ko_ms > 0 and ko_ms <= now_ms - 60_000:
            return

        home_ch = (obj.get("homeTeam") or {}).get("name_ch") or ""
        away_ch = (obj.get("awayTeam") or {}).get("name_ch") or ""
        home_en = (obj.get("homeTeam") or {}).get("name_en") or ""
        away_en = (obj.get("awayTeam") or {}).get("name_en") or ""
        league_ch = (obj.get("tournament") or {}).get("name_ch") or "足球賽事"

        best_hilo, had = extract_pools_from_match(obj)
        if had["H"] > 1.0:
            had_cache[front_id] = had

        if best_hilo and home_ch and away_ch:
            line_str, h_odd, l_odd = best_hilo
            existing = collected.get(front_id)
            if not existing or line_rank(line_str) <= line_rank(existing["line"]):
                collected[front_id] = {
                    "id": front_id,
                    "league": league_ch,
                    "home": home_ch,
                    "away": away_ch,
                    "homeEn": home_en,
                    "awayEn": away_en,
                    "kickoffMs": ko_ms,
                    "line": line_str,
                    "oddsHigh": round(h_odd, 2),
                    "oddsLow": round(l_odd, 2),
                    "hadHome": had["H"] or had_cache.get(front_id, {}).get("H", 0.0),
                    "hadDraw": had["D"] or had_cache.get(front_id, {}).get("D", 0.0),
                    "hadAway": had["A"] or had_cache.get(front_id, {}).get("A", 0.0)
                }

    for v in obj.values():
        if isinstance(v, (dict, list)):
            walk_graphql_matches(v, collected, had_cache, now_ms)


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


async def scrape_hkjc():
    now_dt = datetime.now(HKT)
    now_ms = int(now_dt.timestamp() * 1000)
    start_d = now_dt.strftime("%Y-%m-%d")
    end_d = (now_dt + timedelta(days=8)).strftime("%Y-%m-%d")

    collected = {}
    had_cache = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"]
        )
        context = await browser.new_context(
            viewport={"width": 1440, "height": 2600},
            locale="zh-HK",
            timezone_id="Asia/Hong_Kong"
        )
        await context.add_init_script(STEALTH_INIT_JS)
        page = await context.new_page()

        async def on_response(response):
            if "graphql" in response.url.lower() and response.status == 200:
                try:
                    data = await response.json()
                    walk_graphql_matches(data, collected, had_cache, now_ms)
                except Exception:
                    pass

        page.on("response", on_response)

        try:
            await page.goto("https://bet.hkjc.com/ch/football/hil", wait_until="domcontentloaded", timeout=40000)
            await page.wait_for_timeout(3500)
            for _ in range(18):
                await page.mouse.wheel(0, 1600)
                await page.wait_for_timeout(200)
        except Exception:
            pass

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
                res_obj = await page.evaluate(INPAGE_GQL_FETCH_JS, {"url": DIRECT_GQL_ENDPOINT, "bodyStr": json.dumps(direct_payload)})
                if isinstance(res_obj, dict) and res_obj.get("ok") and res_obj.get("data"):
                    walk_graphql_matches(res_obj["data"], collected, had_cache, now_ms)
            except Exception:
                pass

        await browser.close()

    final_matches = list(collected.values())
    final_matches.sort(key=lambda x: (x["kickoffMs"] if x["kickoffMs"] > 0 else 9_999_999_999_999, x["id"]))

    now_hkt_str = now_dt.strftime("%d/%m %H:%M:%S")
    os.makedirs("data", exist_ok=True)
    out_payload = {
        "version": "v26",
        "updatedAtIso": now_dt.isoformat(),
        "updatedAtHkt": now_hkt_str,
        "count": len(final_matches),
        "matches": final_matches
    }

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out_payload, f, ensure_ascii=False, indent=2)

    print(f"HKT={now_hkt_str} | Scraped={len(final_matches)} matches saved successfully.")


if __name__ == "__main__":
    asyncio.run(scrape_hkjc())
