import asyncio
import json
import os
import re
from datetime import datetime, timedelta, timezone
from playwright.async_api import async_playwright

OUTPUT_PATH = "data/hkjc_hilo.json"
HKJC_EN_HILO_URL = "https://bet.hkjc.com/en/football/hil"


def clean_float(val):
    try:
        f = float(str(val).strip())
        return f if f > 1.005 else None
    except Exception:
        return None


def normalize_line(line_str):
    s = str(line_str or "").strip().replace(" ", "")
    if not s:
        return "2.5"
    if "/" in s:
        parts = s.split("/")
        if len(parts) == 2:
            try:
                return f"{float(parts.at(0) if hasattr(parts, 'at') else parts[0]):g}/{float(parts.at(1) if hasattr(parts, 'at') else parts[1]):g}"
            except Exception:
                return s
    return s


def parse_hkjc_graphql_matches(payload):
    """Extract matches with valid HiLo lines and HAD odds from HKJC GraphQL JSON."""
    matches = []

    def walk(node):
        if isinstance(node, dict):
            if "matchList" in node and isinstance(node["matchList"], list):
                matches.extend(node["matchList"])
            elif "matches" in node and isinstance(node["matches"], list):
                matches.extend(node["matches"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    parsed = {}

    for m in matches:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("frontEndId") or m.get("matchId") or "").strip()
        if not mid:
            continue

        home_obj = m.get("homeTeam") or {}
        away_obj = m.get("awayTeam") or {}
        tourn_obj = m.get("tournament") or {}

        home = (home_obj.get("name_en") or home_obj.get("name") or "").strip()
        away = (away_obj.get("name_en") or away_obj.get("name") or "").strip()
        league = (tourn_obj.get("name_en") or tourn_obj.get("name") or "International").strip()

        if not home or not away:
            continue

        kickoff = m.get("kickOffTime") or m.get("matchTime") or m.get("startTime") or ""
        status = str(m.get("status") or "").upper()
        if status in ("CLOSED", "COMPLETED", "CANCELLED", "ABANDONED", "POSTPONED"):
            continue

        pools = m.get("foPools") or m.get("pools") or []
        hilo_lines = []
        had_odds = {}

        for pool in pools:
            if not isinstance(pool, dict):
                continue
            ptype = str(pool.get("oddsType") or pool.get("poolType") or "").upper()
            lines = pool.get("lines") or []

            if ptype in ("HIL", "HILO", "FHL"):
                if ptype == "FHL":
                    continue  # Full-time HiLo only
                for ln in lines:
                    if not isinstance(ln, dict):
                        continue
                    cond = str(ln.get("condition") or ln.get("mainLine") or "2.5").strip()
                    combos = ln.get("combinations") or []
                    o_high, o_low = None, None
                    for c in combos:
                        if not isinstance(c, dict):
                            continue
                        sel = str(c.get("str") or c.get("combinationId") or "").upper()
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        if not odd:
                            continue
                        if sel in ("H", "HIGH", "OVER", "O"):
                            o_high = odd
                        elif sel in ("L", "LOW", "UNDER", "U"):
                            o_low = odd
                    if o_high and o_low:
                        hilo_lines.append({
                            "line": cond,
                            "over": o_high,
                            "under": o_low,
                            "isMain": bool(ln.get("main"))
                        })

            elif ptype == "HAD":
                for ln in lines:
                    for c in (ln.get("combinations") or []):
                        sel = str(c.get("str") or "").upper()
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        if odd:
                            if sel == "H":
                                had_odds["home"] = odd
                            elif sel == "D":
                                had_odds["draw"] = odd
                            elif sel == "A":
                                had_odds["away"] = odd

        if not hilo_lines:
            continue  # Skip matches without active HiLo odds

        # Sort main line first, then by proximity to 2.5
        hilo_lines.sort(key=lambda x: (not x["isMain"], abs(float(x["line"].split("/")[0]) - 2.5) if "/" in x["line"] or x["line"].replace(".", "").isdigit() else 9))
        main_line = hilo_lines[0]

        parsed[mid] = {
            "id": mid,
            "code": m.get("frontEndId") or mid,
            "league": league,
            "home": home,
            "away": away,
            "kickoff": kickoff,
            "line": main_line["line"],
            "oddsHigh": main_line["over"],
            "oddsLow": main_line["under"],
            "lines": hilo_lines,
            "hadHome": had_odds.get("home"),
            "hadDraw": had_odds.get("draw"),
            "hadAway": had_odds.get("away"),
        }

    return parsed


async def scrape_hkjc_english():
    all_matches = {}
    captured_gql = None

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-blink-features=AutomationControlled"])
        context = await browser.new_context(
            locale="en-US",
            timezone_id="Asia/Hong_Kong",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
        page = await context.new_page()

        # Disable cache via CDP
        try:
            cdp = await context.new_cdp_session(page)
            await cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
        except Exception:
            pass

        async def on_response(res):
            nonlocal captured_gql
            url = res.url
            if "graphql" in url.lower() and res.request.method == "POST":
                try:
                    data = await res.json()
                    found = parse_hkjc_graphql_matches(data)
                    if found:
                        all_matches.update(found)
                        if not captured_gql:
                            captured_gql = {
                                "url": url,
                                "headers": await res.request.all_headers(),
                                "post_data": res.request.post_data
                            }
                except Exception:
                    pass

        page.on("response", on_response)
        print(f"Navigating to {HKJC_EN_HILO_URL} ...")
        await page.goto(HKJC_EN_HILO_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)

        # Scroll outer & inner containers to trigger lazy-loaded matches beyond Sat 20:00
        for step in range(15):
            await page.evaluate("""() => {
                window.scrollBy(0, 1200);
                document.querySelectorAll('div, main, section').forEach(el => {
                    if (el.scrollHeight > el.clientHeight + 50) {
                        el.scrollTop = el.scrollHeight;
                    }
                });
            }""")
            await page.wait_for_timeout(600)

        # Replay captured GraphQL query with extended pagination (up to 500 matches, +7 days)
        if captured_gql and captured_gql.get("post_data"):
            try:
                body = json.loads(captured_gql["post_data"])
                now_hkt = datetime.now(timezone(timedelta(hours=8)))
                end_hkt = now_hkt + timedelta(days=7)

                for start_idx in (1, 101, 201, 301, 401):
                    vars_obj = body.get("variables")
                    if isinstance(vars_obj, dict):
                        if "startIndex" in vars_obj:
                            vars_obj["startIndex"] = start_idx
                        if "endIndex" in vars_obj:
                            vars_obj["endIndex"] = start_idx + 99
                        if "startDate" in vars_obj:
                            vars_obj["startDate"] = now_hkt.strftime("%Y-%m-%d")
                        if "endDate" in vars_obj:
                            vars_obj["endDate"] = end_hkt.strftime("%Y-%m-%d")

                    resp = await page.evaluate("""async ({url, payload}) => {
                        const r = await fetch(url, {
                            method: 'POST',
                            headers: {'content-type': 'application/json'},
                            body: JSON.stringify(payload)
                        });
                        return await r.json();
                    }""", {"url": captured_gql["url"], "payload": body})

                    extra = parse_hkjc_graphql_matches(resp)
                    if not extra:
                        break
                    all_matches.update(extra)
                    await page.wait_for_timeout(400)
            except Exception as e:
                print(f"Pagination replay note: {e}")

        await browser.close()

    return list(all_matches.values())


def merge_opening_odds(new_matches):
    """Preserve first-seen opening odds from previous hkjc_hilo.json."""
    old_map = {}
    if os.path.exists(OUTPUT_PATH):
        try:
            with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
                old_data = json.load(f)
                for m in old_data.get("matches", []):
                    old_map[str(m.get("id"))] = m
        except Exception:
            pass

    now_iso = datetime.now(timezone.utc).isoformat()
    final_list = []

    for m in new_matches:
        prev = old_map.get(str(m["id"]))
        m["openLine"] = prev.get("openLine", m["line"]) if prev else m["line"]
        m["openHigh"] = prev.get("openHigh", m["oddsHigh"]) if prev else m["oddsHigh"]
        m["openLow"] = prev.get("openLow", m["oddsLow"]) if prev else m["oddsLow"]
        m["updatedAt"] = now_iso
        final_list.append(m)

    final_list.sort(key=lambda x: str(x.get("kickoff") or "9999"))
    return final_list


async def main():
    os.makedirs("data", exist_ok=True)
    raw_matches = await scrape_hkjc_english()
    if not raw_matches:
        print("Warning: 0 matches scraped. Keeping existing data if present.")
        if os.path.exists(OUTPUT_PATH):
            return

    final_matches = merge_opening_odds(raw_matches)
    payload = {
        "version": "28.0-en",
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "count": len(final_matches),
        "matches": final_matches,
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(final_matches)} English HKJC HiLo matches to {OUTPUT_PATH}")


if __name__ == "__main__":
    asyncio.run(main())
