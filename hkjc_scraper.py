import asyncio
import json
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import islice
from playwright.async_api import async_playwright

OUTPUT_PATH = "data/hkjc_hilo.json"
HKJC_GQL_URL = "https://info.cld.hkjc.com/graphql/base/"
HKJC_WEB_URLS = (
    "https://bet.hkjc.com/en/football/hil",
    "https://bet.hkjc.com/en/football/home",
)

HKJC_MATCHLIST_GQL = """
query matchList(
  $startIndex: Int,
  $endIndex: Int,
  $startDate: String,
  $endDate: String,
  $matchIds: [String],
  $tournIds: [String],
  $fbOddsTypes: [FBOddsType]!,
  $fbOddsTypesM: [FBOddsType]!,
  $inplayOnly: Boolean,
  $featuredMatchesOnly: Boolean,
  $frontEndIds: [String],
  $earlySettlementOnly: Boolean,
  $showAllMatch: Boolean
) {
  matches(
    startIndex: $startIndex,
    endIndex: $endIndex,
    startDate: $startDate,
    endDate: $endDate,
    matchIds: $matchIds,
    tournIds: $tournIds,
    fbOddsTypes: $fbOddsTypes,
    inplayOnly: $inplayOnly,
    featuredMatchesOnly: $featuredMatchesOnly,
    frontEndIds: $frontEndIds,
    earlySettlementOnly: $earlySettlementOnly,
    showAllMatch: $showAllMatch
  ) {
    id
    frontEndId
    matchDate
    kickOffTime
    status
    homeTeam { id name_en }
    awayTeam { id name_en }
    tournament { id code name_en }
    foPools(fbOddsTypes: $fbOddsTypesM) {
      id
      status
      oddsType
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
          selections { selId str name_en }
        }
      }
    }
  }
}
"""

ESPN_LEAGUES = (
    "eng.1", "eng.2", "eng.3", "eng.4", "eng.fa", "eng.league_cup",
    "esp.1", "esp.2", "ger.1", "ger.2", "ita.1", "ita.2", "fra.1", "fra.2",
    "ned.1", "ned.2", "por.1", "bel.1", "sco.1", "tur.1", "rus.1",
    "aut.1", "sui.1", "den.1", "nor.1", "swe.1", "gre.1", "pol.1",
    "jpn.1", "kor.1", "aus.1", "ksa.1", "qat.1", "usa.1", "mex.1", "bra.1", "arg.1",
    "uefa.champions", "uefa.europa", "uefa.europa.conf", "fifa.friendly"
)

NOISE_TOKENS = {
    "fc", "sc", "cf", "afc", "ac", "as", "fk", "sk", "bk", "ik", "cd", "ud", "sd",
    "rc", "rcd", "sv", "tsv", "vfb", "vfl", "sg", "rkc", "arminia", "borussia",
    "dynamo", "real", "club", "deportivo", "sporting", "olympique", "stade"
}


def nth(seq, idx, default=None):
    if not seq:
        return default
    return next(islice(seq, idx, idx + 1), default)


def clean_float(val):
    if val is None:
        return None
    try:
        s = re.sub(r"[^\d.]", "", str(val).strip())
        f = float(s) if s else 0.0
        return round(f, 3) if 1.01 <= f <= 35.0 else None
    except Exception:
        return None


def american_to_decimal(val):
    if val is None:
        return None
    try:
        s = str(val).strip().upper()
        if s == "EVEN":
            return 2.0
        am = float(s.replace("+", ""))
        if am == 0:
            return None
        dec = (1.0 + am / 100.0) if am > 0 else (1.0 + 100.0 / abs(am))
        return round(dec, 3) if 1.18 <= dec <= 5.50 else None
    except Exception:
        return None


def normalize_line_str(raw):
    s = str(raw or "").strip().replace("[", "").replace("]", "").replace(" ", "")
    if not s:
        return ""
    if "/" in s:
        parts = s.split("/")
        if len(parts) == 2:
            try:
                p0, p1 = float(nth(parts, 0)), float(nth(parts, 1))
                fmt = lambda x: f"{x:.1f}" if abs(x * 2 - round(x * 2)) < 0.01 else f"{x:g}"
                return f"{fmt(p0)}/{fmt(p1)}"
            except Exception:
                return s
    try:
        v = float(s)
        rem = round((v - int(v)) * 100)
        return f"{v - 0.25:.1f}/{v + 0.25:.1f}" if rem in (25, 75) else f"{v:.1f}"
    except Exception:
        return s


def normalize_kickoff(raw):
    s = str(raw or "").strip()
    if not s:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", s):
        s = s.replace(" ", "T", 1)
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$", s):
        s += "+08:00"
    m_dmy = re.match(r"^(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2})", s)
    if m_dmy:
        dd, mm, yyyy, hh, mi = m_dmy.groups()
        return f"{yyyy}-{mm}-{dd}T{hh}:{mi}:00+08:00"
    return s


def parse_iso_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(normalize_kickoff(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def norm_team_tokens(name):
    s = str(name or "").lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\b(qadisiyah|qadsiah|qadisiya)\b", "qadisiya", s)
    s = re.sub(r"\b(krylya|krylia)\b", "krylia", s)
    s = re.sub(r"\bman utd\b", "manchester united", s)
    s = re.sub(r"\bman city\b", "manchester city", s)
    words = [w for w in s.split() if w not in ("women", "w", "u19", "u20", "u21", "u23")]
    core = [w for w in words if w not in NOISE_TOKENS and len(w) >= 2]
    return core if core else words


def team_sim(a, b):
    la, lb = str(a or "").lower(), str(b or "").lower()
    if bool(re.search(r"\bwomen\b|\(w\)", la)) != bool(re.search(r"\bwomen\b|\(w\)", lb)):
        return 0.0
    if bool(re.search(r"\bu(19|20|21|23)\b", la)) != bool(re.search(r"\bu(19|20|21|23)\b", lb)):
        return 0.0
    ta, tb = norm_team_tokens(a), norm_team_tokens(b)
    if not ta or not tb:
        return 0.0
    sa, sb = " ".join(ta), " ".join(tb)
    if sa == sb:
        return 1.0
    set_a, set_b = set(ta), set(tb)
    inter = len(set_a & set_b)
    if inter > 0:
        min_cov = inter / min(len(set_a), len(set_b))
        max_cov = inter / max(len(set_a), len(set_b))
        if min_cov >= 1.0 and len(nth(ta if len(ta) <= len(tb) else tb, 0, "")) >= 4:
            return 0.90
        return 0.55 * min_cov + 0.45 * max_cov
    return 0.85 if (sa in sb or sb in sa) and min(len(sa), len(sb)) >= 5 else 0.0


def is_open_status(obj):
    if not isinstance(obj, dict):
        return True
    st = str(obj.get("status") or obj.get("poolStatus") or obj.get("lineStatus") or "").upper()
    return st not in ("SUSPENDED", "CLOSED", "UNAVAILABLE", "STOPPED", "INACTIVE", "REFUND", "CANCELLED")


def extract_en_name(obj):
    if isinstance(obj, str):
        return obj.strip()
    if not isinstance(obj, dict):
        return ""
    for k in ("name_en", "nameEn", "shortName_en", "enName", "displayName", "name"):
        v = obj.get(k)
        if v and str(v).strip():
            return str(v).strip()
    return ""


def collect_comb_tokens(c):
    toks = set()
    if not isinstance(c, dict):
        return toks
    for k in ("str", "sel", "combId", "combinationId", "code", "name_en", "nameEn"):
        v = c.get(k)
        if v is not None and str(v).strip():
            toks.add(str(v).strip().upper())
    for s in (c.get("selections") or ()):
        if isinstance(s, dict):
            for k in ("str", "sel", "selId", "name_en", "nameEn"):
                v = s.get(k)
                if v is not None and str(v).strip():
                    toks.add(str(v).strip().upper())
    return toks


def parse_hkjc_graphql(payload, store):
    candidates = []

    def walk(node):
        if isinstance(node, dict):
            if ("homeTeam" in node and "awayTeam" in node) or ("homeTeamName" in node and "awayTeamName" in node):
                candidates.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    added = 0
    over_toks = {"H", "HIGH", "OVER", "O", "00", "HI", "101"}
    under_toks = {"L", "LOW", "UNDER", "U", "01", "LO", "102"}

    for m in candidates:
        mid = str(m.get("id") or m.get("frontEndId") or "").strip()
        if not mid:
            continue
        st = str(m.get("status") or "").upper()
        if st in ("CLOSED", "COMPLETED", "CANCELLED", "ABANDONED", "POSTPONED", "INPLAY", "STARTED"):
            continue
        home = extract_en_name(m.get("homeTeam") or m.get("homeTeamName"))
        away = extract_en_name(m.get("awayTeam") or m.get("awayTeamName"))
        league = extract_en_name(m.get("tournament") or m.get("league")) or "Football"
        if not home or not away:
            continue

        code = str(m.get("frontEndId") or mid).strip()
        ko = normalize_kickoff(m.get("kickOffTime") or m.get("matchTime") or m.get("matchDate") or "")
        if mid not in store:
            added += 1

        rec = store.get(mid, {
            "id": mid, "code": code, "league": league, "home": home, "away": away,
            "kickoff": ko, "lines": [], "hadHome": None, "hadDraw": None, "hadAway": None
        })
        if ko and (not rec.get("kickoff") or "T" in ko):
            rec["kickoff"] = ko

        line_map = {ln["line"]: ln for ln in rec["lines"]}
        for pool in (m.get("foPools") or m.get("pools") or ()):
            if not isinstance(pool, dict) or not is_open_status(pool):
                continue
            ptype = str(pool.get("oddsType") or pool.get("poolType") or "").upper()

            if ptype in ("HIL", "HILO"):
                for ln in (pool.get("lines") or ()):
                    if not isinstance(ln, dict) or not is_open_status(ln):
                        continue
                    cond = normalize_line_str(ln.get("condition") or ln.get("line") or ln.get("mainLine"))
                    if not cond:
                        continue
                    combos = [c for c in (ln.get("combinations") or ln.get("selections") or ()) if isinstance(c, dict) and is_open_status(c)]
                    o_hi, o_lo = None, None
                    for c in combos:
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        if not odd:
                            continue
                        t = collect_comb_tokens(c)
                        if t & over_toks:
                            o_hi = odd
                        elif t & under_toks:
                            o_lo = odd
                    if not (o_hi and o_lo) and len(combos) == 2:
                        c0, c1 = nth(combos, 0, {}), nth(combos, 1, {})
                        odd0 = clean_float(c0.get("currentOdds") or c0.get("odds"))
                        odd1 = clean_float(c1.get("currentOdds") or c1.get("odds"))
                        if odd0 and odd1:
                            o_hi, o_lo = odd0, odd1
                    if o_hi and o_lo:
                        line_map[cond] = {
                            "line": cond, "over": o_hi, "under": o_lo,
                            "high": o_hi, "low": o_lo, "isMain": bool(ln.get("main"))
                        }
            elif ptype == "HAD":
                for ln in (pool.get("lines") or ()):
                    if not isinstance(ln, dict) or not is_open_status(ln):
                        continue
                    combos = [c for c in (ln.get("combinations") or ln.get("selections") or ()) if isinstance(c, dict) and is_open_status(c)]
                    for c in combos:
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        if not odd:
                            continue
                        t = collect_comb_tokens(c)
                        if t & {"H", "HOME", "00", "1"}:
                            rec["hadHome"] = odd
                        elif t & {"D", "DRAW", "01", "X"}:
                            rec["hadDraw"] = odd
                        elif t & {"A", "AWAY", "02", "2"}:
                            rec["hadAway"] = odd
                    if not (rec["hadHome"] and rec["hadDraw"] and rec["hadAway"]) and len(combos) == 3:
                        c0, c1, c2 = nth(combos, 0, {}), nth(combos, 1, {}), nth(combos, 2, {})
                        o0 = clean_float(c0.get("currentOdds") or c0.get("odds"))
                        o1 = clean_float(c1.get("currentOdds") or c1.get("odds"))
                        o2 = clean_float(c2.get("currentOdds") or c2.get("odds"))
                        if o0 and o1 and o2:
                            rec["hadHome"], rec["hadDraw"], rec["hadAway"] = o0, o1, o2

        rec["lines"] = list(line_map.values())
        store[mid] = rec
    return added


def fetch_direct_hkjc_coupon(store):
    base_vars = {
        "fbOddsTypes": ["HAD", "HIL"],
        "fbOddsTypesM": ["HAD", "HIL"],
        "featuredMatchesOnly": False,
        "earlySettlementOnly": False,
        "inplayOnly": False,
        "showAllMatch": True,
        "startDate": None,
        "endDate": None,
        "tournIds": None,
        "matchIds": None,
        "frontEndIds": None,
        "startIndex": None,
        "endIndex": None,
    }
    slices = [(None, None, True), (None, None, False)] + [(i, i + 99, False) for i in range(1, 601, 100)]
    for s_idx, e_idx, show_all in slices:
        v = dict(base_vars, startIndex=s_idx, endIndex=e_idx, showAllMatch=show_all)
        body = json.dumps({"operationName": "matchList", "query": HKJC_MATCHLIST_GQL, "variables": v}).encode("utf-8")
        req = urllib.request.Request(
            HKJC_GQL_URL,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Origin": "https://bet.hkjc.com",
                "Referer": "https://bet.hkjc.com/",
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=18) as resp:
                added = parse_hkjc_graphql(json.loads(resp.read().decode("utf-8")), store)
                if s_idx and s_idx > 101 and added == 0:
                    break
        except Exception as e:
            if s_idx is None and show_all:
                print(f"Direct GraphQL note: {e}")


def unlock_template_variables(body, s_idx, e_idx):
    v = body.setdefault("variables", {})
    if not isinstance(v, dict):
        return

    def clean_dict(d):
        for lock_key in ("matchIds", "frontEndIds", "tournIds", "startDate", "endDate"):
            if lock_key in d:
                d[lock_key] = None
        for false_key in ("featuredMatchesOnly", "inplayOnly", "earlySettlementOnly"):
            if false_key in d:
                d[false_key] = False
        if "showAllMatch" in d:
            d["showAllMatch"] = s_idx is None
        d["startIndex"] = s_idx
        d["endIndex"] = e_idx

    clean_dict(v)
    for sub in v.values():
        if isinstance(sub, dict):
            clean_dict(sub)


async def fetch_playwright_coupon(store):
    async with async_playwright() as pw:
        for eng in ("chromium", "firefox"):
            if sum(1 for r in store.values() if r["lines"]) >= 75:
                break
            templates = []
            launcher = getattr(pw, eng)
            browser = await launcher.launch(headless=True, args=["--no-sandbox"] if eng == "chromium" else [])
            ctx_opts = {"locale": "en-US", "timezone_id": "Asia/Hong_Kong", "viewport": {"width": 1440, "height": 2400}}
            if eng == "chromium" and browser.version:
                ctx_opts["user_agent"] = f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{browser.version} Safari/537.36"
            context = await browser.new_context(**ctx_opts)
            page = await context.new_page()

            async def on_res(res):
                if "graphql" in res.url.lower() and res.request.method == "POST":
                    try:
                        data = await res.json()
                        before = len(store)
                        parse_hkjc_graphql(data, store)
                        pdata = res.request.post_data or ""
                        if (len(store) > before or "matches" in pdata) and pdata:
                            raw_h = await res.request.all_headers()
                            safe_h = {k: val for k, val in raw_h.items() if k.lower() not in ("content-length", "host", "connection", "cookie")}
                            templates.append({"url": res.url, "headers": safe_h, "post_data": pdata})
                    except Exception:
                        pass

            page.on("response", on_res)
            for u in HKJC_WEB_URLS:
                try:
                    await page.goto(u, wait_until="domcontentloaded", timeout=50000)
                    await page.wait_for_timeout(4000)
                    # Execute unbounded direct GraphQL inside HKJC's own browser session too
                    direct_resp = await page.evaluate("""async ({gqlUrl, queryStr}) => {
                        try {
                            const r = await fetch(gqlUrl, {
                                method: 'POST',
                                headers: {'content-type': 'application/json'},
                                body: JSON.stringify({
                                    operationName: 'matchList',
                                    query: queryStr,
                                    variables: {
                                        fbOddsTypes: ['HAD', 'HIL'], fbOddsTypesM: ['HAD', 'HIL'],
                                        featuredMatchesOnly: false, earlySettlementOnly: false,
                                        inplayOnly: false, showAllMatch: true,
                                        startDate: null, endDate: null, tournIds: null,
                                        matchIds: null, frontEndIds: null, startIndex: null, endIndex: null
                                    }
                                })
                            });
                            return await r.json();
                        } catch (e) { return null; }
                    }""", {"gqlUrl": HKJC_GQL_URL, "queryStr": HKJC_MATCHLIST_GQL})
                    if direct_resp:
                        parse_hkjc_graphql(direct_resp, store)
                except Exception as e:
                    print(f"[{eng}] nav note: {e}")

            for tmpl in templates[:3]:
                for s_i, e_i in [(None, None), (1, 100), (101, 200), (201, 300), (301, 400), (401, 500)]:
                    try:
                        body = json.loads(tmpl["post_data"])
                        unlock_template_variables(body, s_i, e_i)
                        resp = await page.evaluate("""async ({url, headers, payload}) => {
                            try {
                                const r = await fetch(url, {
                                    method: 'POST', credentials: 'include',
                                    headers: Object.assign({'content-type': 'application/json'}, headers),
                                    body: JSON.stringify(payload)
                                });
                                return await r.json();
                            } catch (e) { return null; }
                        }""", {"url": tmpl["url"], "headers": tmpl["headers"], "payload": body})
                        if resp:
                            parse_hkjc_graphql(resp, store)
                    except Exception:
                        break
            await browser.close()


def fetch_json_url(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_single_espn(args):
    lg, d_range = args
    ratings, fixtures = {}, []
    try:
        st = fetch_json_url(f"https://site.api.espn.com/apis/v2/sports/soccer/{lg}/standings", timeout=7)
        entries = []
        for ch in (st.get("children") or [st]):
            entries.extend(((ch.get("standings") or {}).get("entries")) or ())
        lg_gf, lg_gp, rows = 0.0, 0.0, []
        for ent in entries:
            t_name = ((ent.get("team") or {}).get("displayName") or "").strip()
            smap = {s.get("name"): s.get("value") for s in (ent.get("stats") or ()) if s.get("name")}
            gp = float(smap.get("gamesPlayed") or 0)
            gf = float(smap.get("pointsFor") or 0)
            ga = float(smap.get("pointsAgainst") or 0)
            if t_name and gp >= 3:
                lg_gf += gf
                lg_gp += gp
                rows.append((t_name, gp, gf, ga))
        lg_avg = (lg_gf / lg_gp) if lg_gp > 0 else 1.35
        for t_name, gp, gf, ga in rows:
            k = " ".join(norm_team_tokens(t_name))
            if k:
                ratings[k] = {
                    "raw": t_name,
                    "gf": round((gp * (gf / gp) + 6.0 * lg_avg) / (gp + 6.0), 4),
                    "ga": round((gp * (ga / gp) + 6.0 * lg_avg) / (gp + 6.0), 4),
                    "lgAvg": round(lg_avg, 4),
                }
    except Exception:
        pass

    try:
        sb = fetch_json_url(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg}/scoreboard?dates={d_range}", timeout=8)
        for ev in (sb.get("events") or ()):
            comp = nth(ev.get("competitions") or (), 0) or {}
            comps = comp.get("competitors") or ()
            if len(comps) < 2:
                continue
            hc = next((c for c in comps if c.get("homeAway") == "home"), nth(comps, 0, {}))
            ac = next((c for c in comps if c.get("homeAway") == "away"), nth(comps, 1, {}))
            h_name = ((hc.get("team") or {}).get("displayName") or "").strip()
            a_name = ((ac.get("team") or {}).get("displayName") or "").strip()
            odds_obj = nth(comp.get("odds") or (), 0) or {}
            ou = odds_obj.get("overUnder")
            tot = odds_obj.get("total") or {}
            o_dec = american_to_decimal(((tot.get("over") or {}).get("close") or {}).get("odds") or odds_obj.get("overOdds"))
            u_dec = american_to_decimal(((tot.get("under") or {}).get("close") or {}).get("odds") or odds_obj.get("underOdds"))
            if h_name and a_name:
                fixtures.append({
                    "home": h_name, "away": a_name, "kickoff": ev.get("date") or "",
                    "espnQuote": {"book": "ESPN Global Mkt", "line": float(ou), "over": o_dec, "under": u_dec, "tier": 2, "weight": 0.55} if (ou and o_dec and u_dec) else None
                })
    except Exception:
        pass
    return ratings, fixtures


def lookup_rating(name, ratings):
    k = " ".join(norm_team_tokens(name))
    if k in ratings:
        return ratings[k]
    best, b_sc = None, 0.0
    for r in ratings.values():
        sc = team_sim(name, r["raw"])
        if sc >= 0.74 and sc > b_sc:
            best, b_sc = r, sc
    return best


async def main():
    os.makedirs("data", exist_ok=True)
    old_matches = {}
    if os.path.exists(OUTPUT_PATH):
        try:
            with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
                for pm in (json.load(f).get("matches") or ()):
                    old_matches[str(pm.get("id"))] = pm
        except Exception:
            pass

    store = {}
    fetch_direct_hkjc_coupon(store)
    print(f"Direct HKJC GraphQL captured {len(store)} matches.")
    if sum(1 for r in store.values() if r["lines"]) < 75:
        await fetch_playwright_coupon(store)
        print(f"After Playwright coupon pass: {len(store)} matches.")

    now_utc = datetime.now(timezone.utc)
    now_ts = now_utc.timestamp()
    valid = []

    for rec in store.values():
        ko_ts = parse_iso_ts(rec.get("kickoff"))
        if ko_ts and ko_ts < now_ts - 120:
            continue
        if not rec["lines"] and not (rec.get("hadHome") and rec.get("hadAway")):
            continue
        if rec["lines"]:
            rec["lines"].sort(key=lambda x: (not x.get("isMain"), abs(float(nth(str(x["line"]).split("/"), 0, "2.5")) - 2.5) if re.match(r"^\d", str(x["line"])) else 9))
            m0 = nth(rec["lines"], 0)
            rec["line"], rec["oddsHigh"], rec["oddsLow"], rec["hasHilo"] = m0["line"], m0["over"], m0["under"], True
        else:
            rec["line"], rec["oddsHigh"], rec["oddsLow"], rec["hasHilo"] = "Pending", None, None, False
        valid.append(rec)

    if not valid and old_matches:
        for pm in old_matches.values():
            ko_ts = parse_iso_ts(pm.get("kickoff"))
            if not ko_ts or ko_ts > now_ts - 120:
                valid.append(dict(pm))

    d_range = f"{now_utc.strftime('%Y%m%d')}-{(now_utc + timedelta(days=7)).strftime('%Y%m%d')}"
    ratings, espn_fx = {}, []
    with ThreadPoolExecutor(max_workers=12) as pool:
        for r_loc, f_loc in pool.map(fetch_single_espn, [(lg, d_range) for lg in ESPN_LEAGUES]):
            ratings.update(r_loc)
            espn_fx.extend(f_loc)

    now_iso = now_utc.isoformat()
    by_day = {}
    for m in valid:
        prev = old_matches.get(str(m["id"]))
        if m.get("hasHilo"):
            m["openLine"] = (prev.get("openLine") if prev and prev.get("openHigh") else None) or m["line"]
            m["openHigh"] = (prev.get("openHigh") if prev and prev.get("openHigh") else None) or m["oddsHigh"]
            m["openLow"] = (prev.get("openLow") if prev and prev.get("openLow") else None) or m["oddsLow"]
        m["updatedAt"] = now_iso
        day_k = str(m.get("kickoff") or "TBD")[:10]
        by_day[day_k] = by_day.get(day_k, 0) + 1

        rh, ra = lookup_rating(m["home"], ratings), lookup_rating(m["away"], ratings)
        if rh and ra:
            lg_avg = 0.5 * (rh["lgAvg"] + ra["lgAvg"])
            lam = 1.06 * (rh["gf"] * ra["ga"]) / max(0.6, lg_avg) + 0.94 * (ra["gf"] * rh["ga"]) / max(0.6, lg_avg)
            m["formGoals"] = round(max(1.20, min(4.80, lam)), 3)

        m_ts = parse_iso_ts(m.get("kickoff"))
        quotes = []
        for ef in espn_fx:
            e_ts = parse_iso_ts(ef.get("kickoff"))
            if m_ts and e_ts and abs(m_ts - e_ts) > 36000:
                continue
            if team_sim(m["home"], ef["home"]) >= 0.72 and team_sim(m["away"], ef["away"]) >= 0.72:
                if ef.get("espnQuote"):
                    quotes.append(ef["espnQuote"])
                break
        m["sharpQuotes"] = quotes
        m["pinnacle"] = nth(quotes, 0)

    valid.sort(key=lambda x: (parse_iso_ts(x.get("kickoff")) or 9999999999, str(x.get("code") or "")))
    last_item = nth(valid, len(valid) - 1, {}) if valid else {}
    payload = {
        "version": "35.2-math",
        "updatedAt": now_iso,
        "count": len(valid),
        "latestKickoff": last_item.get("kickoff", "N/A"),
        "matches": valid,
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"v35.2 saved {len(valid)} matches across dates: {by_day}")


if __name__ == "__main__":
    asyncio.run(main())
