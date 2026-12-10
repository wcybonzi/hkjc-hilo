import asyncio
import glob
import json
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import islice
from playwright.async_api import async_playwright

OUTPUT_PATH = "data/hkjc_hilo.json"
HKJC_GQL_ENDPOINT = "https://info.cld.hkjc.com/graphql/base/"
HKJC_WEB_URL = "https://bet.hkjc.com/en/football/hil"
LB = chr(91)
RB = chr(93)

FALLBACK_QUERY = f"""
query matchList(
  $startIndex: Int,
  $endIndex: Int,
  $startDate: String,
  $endDate: String,
  $matchIds: {LB}String{RB},
  $tournIds: {LB}String{RB},
  $fbOddsTypes: {LB}FBOddsType{RB}!,
  $fbOddsTypesM: {LB}FBOddsType{RB}!,
  $inplayOnly: Boolean,
  $featuredMatchesOnly: Boolean,
  $frontEndIds: {LB}String{RB},
  $earlySettlementOnly: Boolean,
  $showAllMatch: Boolean
) {{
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
  ) {{
    id
    frontEndId
    matchDate
    kickOffTime
    status
    homeTeam {{ id name_en name_ch }}
    awayTeam {{ id name_en name_ch }}
    tournament {{ id code name_en name_ch }}
    foPools(fbOddsTypes: $fbOddsTypesM) {{
      id
      status
      oddsType
      lines {{
        lineId
        status
        condition
        combinations {{
          combId
          str
          status
          currentOdds
          selections {{ selId str name_en name_ch }}
        }}
      }}
    }}
  }}
}}
"""

ESPN_LEAGUES = (
    "eng.1", "eng.2", "esp.1", "esp.2", "ger.1", "ger.2", "ita.1", "ita.2",
    "fra.1", "fra.2", "ned.1", "por.1", "bel.1", "sco.1", "tur.1", "rus.1",
    "jpn.1", "aus.1", "usa.1", "mex.1", "bra.1", "arg.1", "ksa.1",
    "uefa.champions", "uefa.europa", "uefa.europa.conf"
)


def nth(seq, n, default=None):
    if seq is None:
        return default
    return next(islice(seq, n, None), default)


def put(d, k, v):
    d.__setitem__(k, v)
    return v


def take_str(val, count):
    return "".join(islice(str(val or ""), count))


def tail_str(val, count):
    s = str(val or "")
    start = max(0, len(s) - count)
    return "".join(islice(s, start, None))


def load_sdk_query():
    for path in glob.glob("/tmp/hkjc_sdk/**/*", recursive=True):
        if os.path.isfile(path) and path.endswith((".ts", ".js")):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    txt = f.read()
                m = re.search(r"(query\s+matchList\s*\((?:.|\n)+?foPools(?:.|\n)+?\}\s*\}\s*\})", txt)
                if m:
                    return m.group(1)
            except Exception:
                pass
    return FALLBACK_QUERY


def clean_float(val):
    try:
        f = float(str(val).strip())
        return f if 1.01 <= f <= 35.0 else None
    except Exception:
        return None


def american_to_decimal(val):
    try:
        am = float(str(val).strip().replace("+", ""))
        if am == 0:
            return None
        dec = (1.0 + am / 100.0) if am > 0 else (1.0 + 100.0 / abs(am))
        return round(dec, 2) if 1.20 <= dec <= 4.80 else None
    except Exception:
        return None


def norm_team(name):
    s = str(name or "").lower()
    s = re.sub(r"\b(?:fc|sc|cf|afc|fk|sk|bk|ik|cd|ud|sd|sv|vfb|tsv)\b", " ", s)
    s = re.sub(r"\W+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def team_sim(a, b):
    na, nb = norm_team(a), norm_team(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sa, sb = set(na.split()), set(nb.split())
    overlap = len(sa & sb) / max(len(sa), len(sb))
    if (na in nb or nb in na) and overlap >= 0.5:
        return 0.88
    return overlap


def is_open_status(obj):
    st = str((obj or {}).get("status") or "").upper()
    return st not in ("SUSPENDED", "CLOSED", "UNAVAILABLE", "STOPPED", "INACTIVE", "REFUND")


def extract_en_name(obj):
    if not isinstance(obj, dict):
        return ""
    return str(obj.get("name_en") or obj.get("nameEn") or obj.get("shortName_en") or obj.get("name") or "").strip()


def decode_side(comb):
    parts = list((str(comb.get("str") or ""), str(comb.get("sel") or ""), str(comb.get("name_en") or "")))
    for s in (comb.get("selections") or ()):
        if isinstance(s, dict):
            parts.extend((str(s.get("str") or ""), str(s.get("name_en") or ""), str(s.get("selId") or "")))
    blob = " ".join(parts).upper()
    if re.search(r"\b(?:H|HIGH|OVER|O|00)\b", blob):
        return "OVER"
    if re.search(r"\b(?:L|LOW|UNDER|U|01)\b", blob):
        return "UNDER"
    return ""


def parse_hkjc_nodes(payload, store):
    found = list()

    def walk(node):
        if isinstance(node, dict):
            if node.get("homeTeam") and node.get("awayTeam"):
                found.append(node)
                return
            for k in ("matches", "matchList"):
                if isinstance(node.get(k), list):
                    found.extend(node.get(k))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    for m in found:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("frontEndId") or "").strip()
        if not mid:
            continue
        st = str(m.get("status") or "").upper()
        if st in ("CLOSED", "COMPLETED", "CANCELLED", "ABANDONED", "POSTPONED", "INPLAY"):
            continue
        home = extract_en_name(m.get("homeTeam"))
        away = extract_en_name(m.get("awayTeam"))
        league = extract_en_name(m.get("tournament")) or "Football"
        if not home or not away:
            continue

        code = str(m.get("frontEndId") or mid).strip()
        kickoff = m.get("kickOffTime") or m.get("matchTime") or m.get("matchDate") or ""
        rec = store.get(mid) or dict(
            id=mid, code=code,
            league=league, leagueEn=league,
            home=home, homeEn=home,
            away=away, awayEn=away,
            kickoff=kickoff, lines=list(),
            hadHome=None, hadDraw=None, hadAway=None
        )
        if kickoff and not rec.get("kickoff"):
            put(rec, "kickoff", kickoff)

        line_map = dict((ln.get("line"), ln) for ln in rec.get("lines", ()) if ln.get("line"))
        for pool in (m.get("foPools") or m.get("pools") or ()):
            if not isinstance(pool, dict) or not is_open_status(pool):
                continue
            ptype = str(pool.get("oddsType") or pool.get("poolType") or "").upper()
            if ptype in ("HIL", "HILO"):
                for idx_ln, ln in enumerate(pool.get("lines") or ()):
                    if not isinstance(ln, dict) or not is_open_status(ln):
                        continue
                    cond = str(ln.get("condition") or ln.get("mainLine") or "").strip()
                    if not cond:
                        continue
                    combos = list(c for c in (ln.get("combinations") or ()) if isinstance(c, dict) and is_open_status(c))
                    o_hi, o_lo = None, None
                    for c in combos:
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        side = decode_side(c)
                        if odd and side == "OVER":
                            o_hi = odd
                        elif odd and side == "UNDER":
                            o_lo = odd
                    if (not o_hi or not o_lo) and len(combos) == 2:
                        c0, c1 = nth(combos, 0, dict()), nth(combos, 1, dict())
                        v0 = clean_float(c0.get("currentOdds") or c0.get("odds"))
                        v1 = clean_float(c1.get("currentOdds") or c1.get("odds"))
                        if v0 and v1:
                            o_hi, o_lo = v0, v1
                    if o_hi and o_lo:
                        is_main = bool(ln.get("main") or ln.get("isMain") or idx_ln == 0)
                        put(line_map, cond, dict(
                            line=cond, over=o_hi, under=o_lo,
                            high=o_hi, low=o_lo, isMain=is_main
                        ))
            elif ptype == "HAD":
                for ln in (pool.get("lines") or ()):
                    if not is_open_status(ln):
                        continue
                    for c in (ln.get("combinations") or ()):
                        sel = str(c.get("str") or "").upper()
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        if odd:
                            if sel in ("H", "HOME", "1"):
                                put(rec, "hadHome", odd)
                            elif sel in ("D", "DRAW", "X"):
                                put(rec, "hadDraw", odd)
                            elif sel in ("A", "AWAY", "2"):
                                put(rec, "hadAway", odd)
        put(rec, "lines", list(line_map.values()))
        put(store, mid, rec)


def post_gql(query_str, variables):
    payload = json.dumps(dict(operationName="matchList", query=query_str, variables=variables)).encode("utf-8")
    req = urllib.request.Request(
        HKJC_GQL_ENDPOINT,
        data=payload,
        method="POST",
        headers=dict({
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://bet.hkjc.com",
            "Referer": "https://bet.hkjc.com/",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        }),
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_direct_hkjc(store):
    if os.path.exists("/tmp/sdk_matches.json"):
        try:
            with open("/tmp/sdk_matches.json", "r", encoding="utf-8") as f:
                parse_hkjc_nodes(json.load(f), store)
            print(f"Loaded {len(store)} matches from SDK output.")
        except Exception as e:
            print(f"SDK file note: {e}")

    q_str = load_sdk_query()
    types_list = list(("HAD", "HIL"))
    base = dict(
        fbOddsTypes=types_list,
        fbOddsTypesM=types_list,
        featuredMatchesOnly=False,
        earlySettlementOnly=False,
        inplayOnly=False,
        showAllMatch=True,
        startDate=None,
        endDate=None,
        tournIds=None,
        matchIds=None,
        frontEndIds=None,
        startIndex=None,
        endIndex=None,
    )
    now_hkt = datetime.now(timezone(timedelta(hours=8)))
    for q_cand in (q_str, FALLBACK_QUERY):
        if len(store) >= 75:
            break
        for flag in (True, False):
            try:
                res = post_gql(q_cand, dict(base, showAllMatch=flag))
                if not res.get("errors"):
                    parse_hkjc_nodes(res, store)
            except Exception:
                pass
        for day_i in range(8):
            d_s = (now_hkt + timedelta(days=day_i)).strftime("%Y-%m-%d")
            for si, ei in ((None, None), (1, 100), (51, 180)):
                try:
                    res = post_gql(q_cand, dict(base, startDate=d_s, endDate=d_s, startIndex=si, endIndex=ei))
                    if not res.get("errors"):
                        parse_hkjc_nodes(res, store)
                except Exception:
                    pass


async def fetch_playwright_hkjc(store):
    now_hkt = datetime.now(timezone(timedelta(hours=8)))
    date_list = list((now_hkt + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7))
    async with async_playwright() as pw:
        for eng in ("firefox", "chromium"):
            if len(store) >= 70:
                break
            templates = list()
            launcher = getattr(pw, eng)
            args = list(("--no-sandbox",)) if eng == "chromium" else list()
            browser = await launcher.launch(headless=True, args=args)
            ctx = await browser.new_context(locale="en-US", timezone_id="Asia/Hong_Kong", viewport=dict(width=1440, height=2400))
            page = await ctx.new_page()

            async def on_resp(res):
                if "graphql" in res.url.lower() and res.request.method == "POST":
                    try:
                        data = await res.json()
                        before = len(store)
                        parse_hkjc_nodes(data, store)
                        if len(store) > before and res.request.post_data:
                            raw_h = await res.request.all_headers()
                            safe_h = dict((k, v) for k, v in raw_h.items() if k.lower() not in ("content-length", "host", "connection", "cookie"))
                            templates.append(dict(url=res.url, headers=safe_h, post_data=res.request.post_data))
                    except Exception:
                        pass

            page.on("response", on_resp)
            try:
                await page.goto(HKJC_WEB_URL, wait_until="domcontentloaded", timeout=50000)
                await page.wait_for_timeout(4500)
                for tmpl in list(islice(templates, 2)):
                    body = json.loads(tmpl.get("post_data"))
                    v = body.setdefault("variables", dict())
                    for k_clr in ("matchIds", "frontEndIds", "tournIds"):
                        put(v, k_clr, None)
                    put(v, "featuredMatchesOnly", False)
                    put(v, "inplayOnly", False)
                    windows = list(((None, None, None, None), (None, None, 1, 150), (None, None, 101, 280)))
                    for d_s in date_list:
                        windows.append((d_s, d_s, None, None))
                        windows.append((d_s, d_s, 1, 120))
                    for sd, ed, si, ei in windows:
                        put(v, "startDate", sd)
                        put(v, "endDate", ed)
                        put(v, "startIndex", si)
                        put(v, "endIndex", ei)
                        resp = await page.evaluate("""async ({url, headers, payload}) => {
                            const r = await fetch(url, {
                                method: 'POST',
                                headers: Object.assign({'content-type': 'application/json'}, headers),
                                body: JSON.stringify(payload)
                            });
                            return await r.json();
                        }""", dict(url=tmpl.get("url"), headers=tmpl.get("headers"), payload=body))
                        parse_hkjc_nodes(resp, store)
            except Exception as e:
                print(f"Playwright {eng} note: {e}")
            await browser.close()


def fetch_json_url(url, timeout=8):
    req = urllib.request.Request(url, headers=dict({"User-Agent": "ScoreboardApp/1.0"}))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_espn_standings(lg):
    out = dict()
    try:
        st_data = fetch_json_url(f"https://site.web.api.espn.com/apis/v2/sports/soccer/{lg}/standings", timeout=7)
        entries = list()
        for child in (st_data.get("children") or (st_data,)):
            entries.extend(((child.get("standings") or dict()).get("entries")) or ())
        lg_gf, lg_gp, temp = 0.0, 0.0, list()
        for ent in entries:
            t_name = ((ent.get("team") or dict()).get("displayName") or "").strip()
            stats = dict((s.get("name"), s.get("value")) for s in (ent.get("stats") or ()) if s.get("name"))
            gp = float(stats.get("gamesPlayed") or 0)
            gf = float(stats.get("pointsFor") or 0)
            ga = float(stats.get("pointsAgainst") or 0)
            if t_name and gp >= 3:
                lg_gf += gf
                lg_gp += gp
                temp.append((t_name, gp, gf, ga))
        lg_avg = (lg_gf / lg_gp) if lg_gp > 0 else 1.35
        for t_name, gp, gf, ga in temp:
            put(out, norm_team(t_name), dict(
                raw=t_name, gp=int(gp),
                gf=(gp * (gf / gp) + 6.0 * lg_avg) / (gp + 6.0),
                ga=(gp * (ga / gp) + 6.0 * lg_avg) / (gp + 6.0),
                lgAvg=lg_avg
            ))
    except Exception:
        pass
    return out


def fetch_espn_single_day(args):
    lg, ymd = args
    fx = list()
    try:
        sb = fetch_json_url(f"https://site.web.api.espn.com/apis/site/v2/sports/soccer/{lg}/scoreboard?dates={ymd}", timeout=8)
        lg_obj = nth(sb.get("leagues") or (), 0, dict())
        lg_title = lg_obj.get("name") or lg.upper()
        for ev in (sb.get("events") or ()):
            comp = nth(ev.get("competitions") or (), 0, dict())
            st_state = str(((comp.get("status") or dict()).get("type") or dict()).get("state") or "").lower()
            if st_state in ("post", "in"):
                continue
            comps = comp.get("competitors") or ()
            if len(comps) < 2:
                continue
            hc = next((c for c in comps if c.get("homeAway") == "home"), nth(comps, 0, dict()))
            ac = next((c for c in comps if c.get("homeAway") == "away"), nth(comps, 1, dict()))
            h_name = ((hc.get("team") or dict()).get("displayName") or "").strip()
            a_name = ((ac.get("team") or dict()).get("displayName") or "").strip()
            if not h_name or not a_name:
                continue
            odds_obj = nth(comp.get("odds") or (), 0, dict())
            ou_line = float(odds_obj.get("overUnder") or 2.5)
            tot_obj = odds_obj.get("total") or dict()
            o_am = ((tot_obj.get("over") or dict()).get("close") or dict()).get("odds") or odds_obj.get("overOdds")
            u_am = ((tot_obj.get("under") or dict()).get("close") or dict()).get("odds") or odds_obj.get("underOdds")
            o_dec = american_to_decimal(o_am) or 1.88
            u_dec = american_to_decimal(u_am) or 1.88
            ml = odds_obj.get("moneyline") or dict()
            h_had = american_to_decimal(((ml.get("home") or dict()).get("close") or dict()).get("odds") or (odds_obj.get("homeTeamOdds") or dict()).get("moneyLine"))
            a_had = american_to_decimal(((ml.get("away") or dict()).get("close") or dict()).get("odds") or (odds_obj.get("awayTeamOdds") or dict()).get("moneyLine"))
            d_had = american_to_decimal(((ml.get("draw") or dict()).get("close") or dict()).get("odds") or odds_obj.get("drawOdds"))
            ev_id = str(ev.get("id") or "")
            fx.append(dict(
                id=f"GLB-{ev_id}",
                code=f"GLB-{tail_str(ev_id, 4)}",
                isGlobalBackfill=True,
                league=lg_title, leagueEn=lg_title,
                home=h_name, homeEn=h_name,
                away=a_name, awayEn=a_name,
                kickoff=ev.get("date") or "",
                hadHome=h_had, hadDraw=d_had, hadAway=a_had,
                lines=list((dict(line=str(ou_line), over=o_dec, under=u_dec, high=o_dec, low=u_dec, isMain=True),)),
                espnQuote=dict(book="Global Market", line=ou_line, over=o_dec, under=u_dec)
            ))
    except Exception:
        pass
    return fx


def line_sort_key(ln_obj):
    raw = str(ln_obj.get("line") or "2.5")
    first_part = nth(raw.split("/"), 0, "2.5")
    try:
        dist = abs(float(first_part) - 2.5)
    except Exception:
        dist = 9.0
    return (not ln_obj.get("isMain"), dist)


def lookup_rating(name, ratings):
    k = norm_team(name)
    if k in ratings:
        return ratings.get(k)
    best, best_sc = None, 0.0
    for r in ratings.values():
        sc = team_sim(name, r.get("raw"))
        if sc >= 0.72 and sc > best_sc:
            best, best_sc = r, sc
    return best


def parse_iso_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


async def main():
    os.makedirs("data", exist_ok=True)
    old_map = dict()
    if os.path.exists(OUTPUT_PATH):
        try:
            with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
                for m in json.load(f).get("matches", ()):
                    put(old_map, str(m.get("id")), m)
        except Exception:
            pass

    store = dict()
    fetch_direct_hkjc(store)
    print(f"Direct + SDK HKJC count: {len(store)}")
    if len(store) < 65:
        await fetch_playwright_hkjc(store)
        print(f"After Playwright HKJC count: {len(store)}")

    now_utc = datetime.now(timezone.utc)
    single_dates = list((now_utc + timedelta(days=d)).strftime("%Y%m%d") for d in (-1, 0, 1, 2, 3))

    ratings = dict()
    espn_fx = list()
    with ThreadPoolExecutor(max_workers=12) as pool:
        for r_l in pool.map(fetch_espn_standings, ESPN_LEAGUES):
            ratings.update(r_l)
        tasks = list((lg, ymd) for lg in ESPN_LEAGUES for ymd in single_dates)
        for fx_l in pool.map(fetch_espn_single_day, tasks):
            espn_fx.extend(fx_l)

    matches = list()
    for rec in store.values():
        if not rec.get("lines") and not rec.get("hadHome"):
            continue
        if rec.get("kickoff"):
            try:
                ko = datetime.fromisoformat(str(rec.get("kickoff")).replace("Z", "+00:00"))
                if ko < now_utc - timedelta(minutes=5):
                    continue
            except Exception:
                pass
        if rec.get("lines"):
            rec.get("lines").sort(key=line_sort_key)
            main_ln = nth(rec.get("lines"), 0)
            put(rec, "line", main_ln.get("line"))
            put(rec, "oddsHigh", main_ln.get("over"))
            put(rec, "oddsLow", main_ln.get("under"))
        else:
            put(rec, "line", "2.5")
            put(rec, "oddsHigh", None)
            put(rec, "oddsLow", None)
        matches.append(rec)

    seen_espn = set()
    for ef in espn_fx:
        ef_id = ef.get("id")
        if ef_id in seen_espn:
            continue
        seen_espn.add(ef_id)
        e_ts = parse_iso_ts(ef.get("kickoff"))
        if not e_ts or e_ts < now_utc.timestamp():
            continue
        matched_hkjc = None
        for hm in matches:
            m_ts = parse_iso_ts(hm.get("kickoff"))
            if m_ts and abs(m_ts - e_ts) <= 43200:
                if team_sim(hm.get("home"), ef.get("home")) >= 0.68 and team_sim(hm.get("away"), ef.get("away")) >= 0.68:
                    matched_hkjc = hm
                    break
        if matched_hkjc:
            put(matched_hkjc, "sharpQuotes", list((ef.get("espnQuote"),)))
            if not matched_hkjc.get("hadHome") and ef.get("hadHome"):
                put(matched_hkjc, "hadHome", ef.get("hadHome"))
                put(matched_hkjc, "hadDraw", ef.get("hadDraw"))
                put(matched_hkjc, "hadAway", ef.get("hadAway"))
        elif len(matches) < 75:
            main_l = nth(ef.get("lines"), 0)
            put(ef, "line", main_l.get("line"))
            put(ef, "oddsHigh", main_l.get("over"))
            put(ef, "oddsLow", main_l.get("under"))
            put(ef, "sharpQuotes", list((ef.get("espnQuote"),)))
            matches.append(ef)

    if not matches:
        print("0 matches available; keeping existing JSON.")
        return

    now_iso = now_utc.isoformat()
    day_counts = dict()
    for m in matches:
        prev = old_map.get(str(m.get("id")))
        put(m, "openLine", prev.get("openLine", m.get("line")) if (prev and prev.get("openHigh")) else m.get("line"))
        put(m, "openHigh", prev.get("openHigh", m.get("oddsHigh")) if (prev and prev.get("openHigh")) else m.get("oddsHigh"))
        put(m, "openLow", prev.get("openLow", m.get("oddsLow")) if (prev and prev.get("openLow")) else m.get("oddsLow"))
        put(m, "updatedAt", now_iso)
        d_key = take_str(m.get("kickoff") or "TBD", 10)
        put(day_counts, d_key, day_counts.get(d_key, 0) + 1)

        rh, ra = lookup_rating(m.get("home"), ratings), lookup_rating(m.get("away"), ratings)
        if rh and ra:
            lg_avg = 0.5 * (rh.get("lgAvg") + ra.get("lgAvg"))
            lam = 1.07 * (rh.get("gf") * ra.get("ga")) / max(0.6, lg_avg) + 0.93 * (ra.get("gf") * rh.get("ga")) / max(0.6, lg_avg)
            val = round(max(1.15, min(4.75, lam)), 3)
            put(m, "formGoals", val)
            put(m, "xgTotal", val)
            put(m, "gamesPlayed", min(rh.get("gp"), ra.get("gp")))

    matches.sort(key=lambda x: str(x.get("kickoff") or "9999"))
    out_doc = dict(version="38.0-en", updatedAt=now_iso, count=len(matches), matches=matches)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out_doc, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(matches)} matches across dates: {day_counts}")


if __name__ == "__main__":
    asyncio.run(main())
