import asyncio
import json
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from playwright.async_api import async_playwright

OUTPUT_PATH = "data/hkjc_hilo.json"
HKJC_URLS = [
    "https://bet.hkjc.com/en/football/hil",
    "https://bet.hkjc.com/en/football/home",
]

ESPN_LEAGUES = [
    "eng.1", "eng.2", "esp.1", "esp.2", "ger.1", "ger.2", "ita.1", "ita.2",
    "fra.1", "fra.2", "ned.1", "por.1", "bel.1", "sco.1", "tur.1", "jpn.1",
    "kor.1", "aus.1", "usa.1", "mex.1", "bra.1", "arg.1", "ksa.1", "qat.1",
    "uefa.champions", "uefa.europa", "uefa.europa.conf", "fifa.friendly"
]


def clean_float(val):
    try:
        f = float(str(val).strip())
        return f if 1.01 <= f <= 25.0 else None
    except Exception:
        return None


def american_to_decimal(val):
    try:
        am = float(str(val).strip().replace("+", ""))
        if am == 0:
            return None
        dec = (1.0 + am / 100.0) if am > 0 else (1.0 + 100.0 / abs(am))
        return round(dec, 3) if 1.22 <= dec <= 4.60 else None
    except Exception:
        return None


def norm_team(name):
    s = str(name or "").lower()
    s = re.sub(r"\b(fc|sc|cf|afc|fk|sk|bk|ik|cd|ud|sd)\b", " ", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def has_tag(name, pattern):
    return bool(re.search(pattern, str(name or "").lower()))


def team_sim(a, b):
    if has_tag(a, r"\bwomen\b|\(w\)") != has_tag(b, r"\bwomen\b|\(w\)"):
        return 0.0
    if has_tag(a, r"\bu(19|20|21|23)\b") != has_tag(b, r"\bu(19|20|21|23)\b"):
        return 0.0
    na, nb = norm_team(a), norm_team(b)
    if not na or !nb if False else (not na or not nb):
        return 0.0
    if na == nb:
        return 1.0
    sa, sb = set(na.split()), set(nb.split())
    overlap = len(sa & sb) / max(len(sa), len(sb))
    if (na in nb or nb in na) and overlap >= 0.5:
        return 0.88
    return overlap


def fetch_json_url(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_single_espn_league(args):
    lg, date_range = args
    ratings_local = {}
    fixtures_local = []

    try:
        st_data = fetch_json_url(f"https://site.api.espn.com/apis/v2/sports/soccer/{lg}/standings", timeout=7)
        entries = []
        for child in (st_data.get("children") or [st_data]):
            entries.extend(((child.get("standings") or {}).get("entries")) or [])
        lg_gf, lg_gp, temp = 0.0, 0.0, []
        for ent in entries:
            t_name = ((ent.get("team") or {}).get("displayName") or "").strip()
            stats = {s.get("name"): s.get("value") for s in (ent.get("stats") or []) if s.get("name")}
            gp = float(stats.get("gamesPlayed") or 0)
            gf = float(stats.get("pointsFor") or 0)
            ga = float(stats.get("pointsAgainst") or 0)
            if t_name and gp >= 3:
                lg_gf += gf
                lg_gp += gp
                temp.append((t_name, gp, gf, ga))
        lg_avg = (lg_gf / lg_gp) if lg_gp > 0 else 1.35
        for t_name, gp, gf, ga in temp:
            ratings_local[norm_team(t_name)] = {
                "raw": t_name,
                "gf": (gp * (gf / gp) + 6.0 * lg_avg) / (gp + 6.0),
                "ga": (gp * (ga / gp) + 6.0 * lg_avg) / (gp + 6.0),
                "lgAvg": lg_avg,
            }
    except Exception:
        pass

    try:
        sb = fetch_json_url(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg}/scoreboard?dates={date_range}", timeout=8)
        for ev in (sb.get("events") or []):
            comp = (ev.get("competitions") or [None])[0] or {}
            comps = comp.get("competitors") or []
            if len(comps) < 2:
                continue
            hc = next((c for c in comps if c.get("homeAway") == "home"), comps[0])
            ac = next((c for c in comps if c.get("homeAway") == "away"), comps[1])
            h_name = ((hc.get("team") or {}).get("displayName") or "").strip()
            a_name = ((ac.get("team") or {}).get("displayName") or "").strip()
            if not h_name or not a_name:
                continue

            odds_obj = (comp.get("odds") or [None])[0] or {}
            ou_line = odds_obj.get("overUnder")
            tot_obj = odds_obj.get("total") or {}
            o_am = ((tot_obj.get("over") or {}).get("close") or {}).get("odds") or odds_obj.get("overOdds")
            u_am = ((tot_obj.get("under") or {}).get("close") or {}).get("odds") or odds_obj.get("underOdds")
            o_dec, u_dec = american_to_decimal(o_am), american_to_decimal(u_am)

            fixtures_local.append({
                "home": h_name,
                "away": a_name,
                "kickoff": ev.get("date") or "",
                "espnQuote": {
                    "book": "ESPN Consensus",
                    "line": float(ou_line),
                    "over": o_dec,
                    "under": u_dec,
                    "tier": 2,
                    "weight": 0.35
                } if (ou_line and o_dec and u_dec) else None
            })
    except Exception:
        pass

    return ratings_local, fixtures_local


def fetch_espn_parallel():
    now_utc = datetime.now(timezone.utc)
    d_start = now_utc.strftime("%Y%m%d")
    d_end = (now_utc + timedelta(days=6)).strftime("%Y%m%d")
    date_range = f"{d_start}-{d_end}"

    team_ratings, free_fixtures = {}, []
    with ThreadPoolExecutor(max_workers=12) as pool:
        for r_loc, f_loc in pool.map(fetch_single_espn_league, [(lg, date_range) for lg in ESPN_LEAGUES]):
            team_ratings.update(r_loc)
            free_fixtures.extend(f_loc)
    return team_ratings, free_fixtures


def parse_iso_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def fetch_sharp_consensus_pool(prev_cache, hkjc_matches):
    api_key = os.environ.get("ODDS_API_KEY", "").strip()
    now_ts = datetime.now(timezone.utc).timestamp()
    if prev_cache and (now_ts - prev_cache.get("ts", 0) < 1800) and prev_cache.get("games"):
        return prev_cache
    if not api_key:
        return prev_cache or {"ts": 0, "games": []}

    board_blob = " ".join(f"{m['league']} {m['home']} {m['away']}" for m in hkjc_matches).lower()
    book_weights = {"pinnacle": 1.0, "betfair_ex_eu": 0.65, "matchbook": 0.60, "marathonbet": 0.45, "williamhill": 0.35}
    games_out = []

    try:
        sports = fetch_json_url(f"https://api.the-odds-api.com/v4/sports/?apiKey={api_key}")
        active = [s for s in sports if s.get("group") == "Soccer" and s.get("active") and not s.get("has_outrights")]
        active.sort(key=lambda s: (
            not any(w in board_blob for w in re.split(r"\W+", s.get("title", "").lower()) if len(w) > 3),
            s["key"]
        ))

        for sp in active[:16]:
            try:
                url = (
                    f"https://api.the-odds-api.com/v4/sports/{sp['key']}/odds/"
                    f"?apiKey={api_key}&regions=eu,uk&markets=totals"
                    f"&bookmakers=pinnacle,betfair_ex_eu,matchbook,marathonbet,williamhill"
                )
                for g in fetch_json_url(url):
                    ko_ts = parse_iso_ts(g.get("commence_time"))
                    quotes = []
                    for bk in (g.get("bookmakers") or []):
                        bkey = bk.get("key", "")
                        upd_ts = parse_iso_ts(bk.get("last_update"))
                        # Drop stale pre-kickoff quotes (>4h old within 75m of kickoff)
                        if ko_ts and upd_ts and (ko_ts - now_ts < 4500) and (now_ts - upd_ts > 14400):
                            continue
                        mkt = next((m for m in (bk.get("markets") or []) if m.get("key") == "totals"), None)
                        if not mkt:
                            continue
                        o_out = next((o for o in (mkt.get("outcomes") or []) if o.get("name") == "Over"), None)
                        u_out = next((o for o in (mkt.get("outcomes") or []) if o.get("name") == "Under"), None)
                        if o_out and u_out and clean_float(o_out.get("price")) and clean_float(u_out.get("price")):
                            quotes.append({
                                "book": bk.get("title", bkey),
                                "line": float(o_out["point"]),
                                "over": float(o_out["price"]),
                                "under": float(u_out["price"]),
                                "tier": 1 if bkey in ("pinnacle", "betfair_ex_eu", "matchbook") else 2,
                                "weight": book_weights.get(bkey, 0.35)
                            })
                    if quotes:
                        quotes.sort(key=lambda q: -q["weight"])
                        games_out.append({
                            "home": g.get("home_team"),
                            "away": g.get("away_team"),
                            "kickoff": g.get("commence_time"),
                            "quotes": quotes
                        })
            except Exception:
                continue
        return {"ts": now_ts, "games": games_out}
    except Exception as e:
        print(f"Sharp API note: {e}")
        return prev_cache or {"ts": 0, "games": []}


def is_open_status(obj):
    st = str((obj or {}).get("status") or "").upper()
    return st not in ("SUSPENDED", "CLOSED", "UNAVAILABLE", "STOPPED", "INACTIVE", "REFUND")


def extract_en_name(obj):
    if not isinstance(obj, dict):
        return ""
    return str(obj.get("name_en") or obj.get("nameEn") or obj.get("shortName_en") or obj.get("name") or "").strip()


def parse_hkjc_graphql(payload, store):
    matches = []

    def walk(node):
        if isinstance(node, dict):
            for k in ("matchList", "matches"):
                if isinstance(node.get(k), list):
                    matches.extend(node[k])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)

    for m in matches:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("frontEndId") or m.get("matchId") or "").strip()
        if not mid:
            continue
        status = str(m.get("status") or "").upper()
        if status in ("CLOSED", "COMPLETED", "CANCELLED", "ABANDONED", "POSTPONED", "INPLAY"):
            continue

        home = extract_en_name(m.get("homeTeam"))
        away = extract_en_name(m.get("awayTeam"))
        league = extract_en_name(m.get("tournament")) or "Football"
        if not home or not away:
            continue

        code = str(m.get("frontEndId") or m.get("matchDay") or mid).strip()
        kickoff = m.get("kickOffTime") or m.get("matchTime") or m.get("startTime") or ""
        rec = store.get(mid, {
            "id": mid, "code": code, "league": league, "home": home, "away": away,
            "kickoff": kickoff, "lines": [], "hadHome": None, "hadDraw": None, "hadAway": None
        })
        if kickoff and not rec.get("kickoff"):
            rec["kickoff"] = kickoff

        line_map = {ln["line"]: ln for ln in rec["lines"]}
        for pool in (m.get("foPools") or m.get("pools") or []):
            if not isinstance(pool, dict) or not is_open_status(pool):
                continue
            ptype = str(pool.get("oddsType") or pool.get("poolType") or "").upper()
            if ptype in ("HIL", "HILO"):
                for ln in (pool.get("lines") or []):
                    if not isinstance(ln, dict) or not is_open_status(ln):
                        continue
                    cond = str(ln.get("condition") or ln.get("mainLine") or "").strip()
                    if not cond:
                        continue
                    o_hi, o_lo = None, None
                    for c in (ln.get("combinations") or ln.get("selections") or []):
                        if not isinstance(c, dict) or not is_open_status(c):
                            continue
                        sel = str(c.get("str") or c.get("sel") or c.get("name_en") or c.get("combinationId") or "").upper()
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        if odd and sel in ("H", "HIGH", "OVER", "O"):
                            o_hi = odd
                        elif odd and sel in ("L", "LOW", "UNDER", "U"):
                            o_lo = odd
                    if o_hi and o_lo:
                        line_map[cond] = {"line": cond, "over": o_hi, "under": o_lo, "isMain": bool(ln.get("main"))}
            elif ptype == "HAD":
                for ln in (pool.get("lines") or []):
                    if not is_open_status(ln):
                        continue
                    for c in (ln.get("combinations") or ln.get("selections") or []):
                        sel = str(c.get("str") or c.get("sel") or "").upper()
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        if odd:
                            if sel in ("H", "HOME"):
                                rec["hadHome"] = odd
                            elif sel in ("D", "DRAW"):
                                rec["hadDraw"] = odd
                            elif sel in ("A", "AWAY"):
                                rec["hadAway"] = odd

        rec["lines"] = list(line_map.values())
        store[mid] = rec


async def run_browser_pass(pw, engine_name="chromium"):
    store, gql_templates = {}, []
    launcher = getattr(pw, engine_name)
    args = ["--no-sandbox", "--disable-blink-features=AutomationControlled"] if engine_name == "chromium" else []
    browser = await launcher.launch(headless=True, args=args)
    context = await browser.new_context(
        locale="en-US",
        timezone_id="Asia/Hong_Kong",
        viewport={"width": 1440, "height": 2400},
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    )
    page = await context.new_page()

    async def on_response(res):
        if "graphql" in res.url.lower() and res.request.method == "POST":
            try:
                data = await res.json()
                parse_hkjc_graphql(data, store)
                if res.request.post_data:
                    raw_h = await res.request.all_headers()
                    safe_h = {k: v for k, v in raw_h.items() if k.lower() not in ("content-length", "host", "connection", "cookie")}
                    gql_templates.append({"url": res.url, "headers": safe_h, "post_data": res.request.post_data})
            except Exception:
                pass

    page.on("response", on_response)

    for url in HKJC_URLS:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=55000)
            await page.wait_for_timeout(4000)
            for _ in range(16):
                await page.evaluate("""() => {
                    window.scrollBy(0, 1600);
                    document.querySelectorAll('div, main, section').forEach(el => {
                        if (el.scrollHeight > el.clientHeight + 80) el.scrollTop += 1400;
                    });
                }""")
                await page.wait_for_timeout(350)
        except Exception as e:
            print(f"[{engine_name}] nav warning: {e}")

    now_hkt = datetime.now(timezone(timedelta(hours=8)))
    end_hkt = now_hkt + timedelta(days=7)
    for tmpl in gql_templates[:4]:
        try:
            body = json.loads(tmpl["post_data"])
            vars_obj = body.get("variables")
            if not isinstance(vars_obj, dict):
                continue
            if "startDate" in vars_obj:
                vars_obj["startDate"] = now_hkt.strftime("%Y-%m-%d")
            if "endDate" in vars_obj:
                vars_obj["endDate"] = end_hkt.strftime("%Y-%m-%d")

            for idx in (1, 101, 201, 301, 401):
                if "startIndex" in vars_obj and "endIndex" in vars_obj:
                    vars_obj["startIndex"] = idx
                    vars_obj["endIndex"] = idx + 99
                elif "offset" in vars_obj and "limit" in vars_obj:
                    vars_obj["offset"] = idx - 1
                    vars_obj["limit"] = 100
                elif idx > 1:
                    break

                resp = await page.evaluate("""async ({url, headers, payload}) => {
                    const r = await fetch(url, {
                        method: 'POST',
                        headers: Object.assign({'content-type': 'application/json'}, headers),
                        body: JSON.stringify(payload)
                    });
                    return await r.json();
                }""", {"url": tmpl["url"], "headers": tmpl["headers"], "payload": body})
                parse_hkjc_graphql(resp, store)
                await page.wait_for_timeout(200)
        except Exception:
            continue

    await browser.close()
    return store


async def scrape_hkjc_resilient():
    async with async_playwright() as pw:
        store = await run_browser_pass(pw, "chromium")
        if sum(1 for r in store.values() if r["lines"]) < 5:
            print("Chromium <5 HiLo matches; switching to Firefox failover...")
            store.update(await run_browser_pass(pw, "firefox"))

    valid = []
    now_utc = datetime.now(timezone.utc)
    for rec in store.values():
        if not rec["lines"]:
            continue
        if rec.get("kickoff"):
            try:
                ko_dt = datetime.fromisoformat(str(rec["kickoff"]).replace("Z", "+00:00"))
                if ko_dt < now_utc - timedelta(minutes=2):
                    continue
            except Exception:
                pass
        rec["lines"].sort(key=lambda x: (not x.get("isMain"), abs(float(str(x["line"]).split("/")[0]) - 2.5) if re.match(r"^\d", str(x["line"])) else 9))
        main = rec["lines"][0]
        rec["line"], rec["oddsHigh"], rec["oddsLow"] = main["line"], main["over"], main["under"]
        valid.append(rec)
    return valid


def lookup_team_rating(name, ratings):
    key = norm_team(name)
    if key in ratings:
        return ratings[key]
    best, best_sc = None, 0.0
    for r in ratings.values():
        sc = team_sim(name, r["raw"])
        if sc >= 0.78 and sc > best_sc:
            best, best_sc = r, sc
    return best


def update_clv_ledger(old_matches, current_ids, prior_ledger):
    """Archive Closing Line Value (CLV%) for matches that have kicked off."""
    ledger = list(prior_ledger or [])
    recorded_ids = {str(x.get("id")) for x in ledger}
    now_ts = datetime.now(timezone.utc).timestamp()

    for mid, pm in old_matches.items():
        if mid in current_ids or mid in recorded_ids:
            continue
        ko_ts = parse_iso_ts(pm.get("kickoff"))
        if not ko_ts or ko_ts > now_ts:
            continue
        open_h, close_h = clean_float(pm.get("openHigh")), clean_float(pm.get("oddsHigh"))
        open_l, close_l = clean_float(pm.get("openLow")), clean_float(pm.get("oddsLow"))
        if open_h and close_h and open_l and close_l and pm.get("openLine") == pm.get("line"):
            clv_over = round(((open_h / close_h) - 1.0) * 100, 2)
            clv_under = round(((open_l / close_l) - 1.0) * 100, 2)
            ledger.insert(0, {
                "id": mid,
                "match": f"{pm.get('home')} vs {pm.get('away')}",
                "line": pm.get("line"),
                "clvMaxPct": max(clv_over, clv_under),
                "kickoff": pm.get("kickoff")
            })
    return ledger[:50]


async def main():
    os.makedirs("data", exist_ok=True)
    old_matches, prev_sharp_cache, clv_ledger = {}, None, []
    if os.path.exists(OUTPUT_PATH):
        try:
            with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
                old_doc = json.load(f)
                prev_sharp_cache = old_doc.get("_sharpCache")
                clv_ledger = old_doc.get("clvLedger") or []
                for m in old_doc.get("matches", []):
                    old_matches[str(m.get("id"))] = m
        except Exception:
            pass

    matches = await scrape_hkjc_resilient()
    if not matches:
        print("Warning: 0 matches scraped; keeping prior JSON.")
        return

    ratings, espn_fixtures = fetch_espn_parallel()
    sharp_cache = fetch_sharp_consensus_pool(prev_sharp_cache, matches)
    sharp_games = sharp_cache.get("games") or []
    now_iso = datetime.now(timezone.utc).isoformat()

    for m in matches:
        prev = old_matches.get(str(m["id"]))
        m["openLine"] = prev.get("openLine", m["line"]) if prev else m["line"]
        m["openHigh"] = prev.get("openHigh", m["oddsHigh"]) if prev else m["oddsHigh"]
        m["openLow"] = prev.get("openLow", m["oddsLow"]) if prev else m["oddsLow"]
        m["updatedAt"] = now_iso
        m_ts = parse_iso_ts(m.get("kickoff"))

        rh = lookup_team_rating(m["home"], ratings)
        ra = lookup_team_rating(m["away"], ratings)
        if rh and ra:
            lg_avg = 0.5 * (rh["lgAvg"] + ra["lgAvg"])
            lam_h = 1.07 * (rh["gf"] * ra["ga"]) / max(0.6, lg_avg)
            lam_a = 0.93 * (ra["gf"] * rh["ga"]) / max(0.6, lg_avg)
            m["formGoals"] = round(max(1.15, min(4.75, lam_h + lam_a)), 3)

        quotes = []
        for ef in espn_fixtures:
            e_ts = parse_iso_ts(ef.get("kickoff"))
            if m_ts and e_ts and abs(m_ts - e_ts) > 43200:
                continue
            if team_sim(m["home"], ef["home"]) >= 0.75 and team_sim(m["away"], ef["away"]) >= 0.75:
                if not m.get("kickoff") and ef.get("kickoff"):
                    m["kickoff"] = ef["kickoff"]
                    m_ts = e_ts
                if ef.get("espnQuote"):
                    quotes.append(ef["espnQuote"])
                break

        for sg in sharp_games:
            s_ts = parse_iso_ts(sg.get("kickoff"))
            if m_ts and s_ts and abs(m_ts - s_ts) > 43200:
                continue
            direct = team_sim(m["home"], sg["home"]) >= 0.75 and team_sim(m["away"], sg["away"]) >= 0.75
            swapped = team_sim(m["home"], sg["away"]) >= 0.75 and team_sim(m["away"], sg["home"]) >= 0.75
            if direct or swapped:
                quotes = sg["quotes"] + quotes
                break

        m["sharpQuotes"] = quotes
        m["pinnacle"] = quotes[0] if quotes else None

    clv_ledger = update_clv_ledger(old_matches, {str(m["id"]) for m in matches}, clv_ledger)
    matches.sort(key=lambda x: str(x.get("kickoff") or "9999"))

    payload = {
        "version": "31.0-en",
        "updatedAt": now_iso,
        "count": len(matches),
        "clvLedger": clv_ledger,
        "_sharpCache": sharp_cache,
        "matches": matches
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"v31.0 synced {len(matches)} matches | Standings clubs: {len(ratings)} | Sharp games: {len(sharp_games)}")


if __name__ == "__main__":
    asyncio.run(main())
