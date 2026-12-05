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
HKJC_URLS = (
    "https://bet.hkjc.com/en/football/hil",
    "https://bet.hkjc.com/en/football/had",
    "https://bet.hkjc.com/en/football/home",
)
HKT = timezone(timedelta(hours=8))

ESPN_LEAGUES = (
    "eng.1", "eng.2", "eng.3", "esp.1", "esp.2", "ger.1", "ger.2",
    "ita.1", "ita.2", "fra.1", "fra.2", "ned.1", "ned.2", "por.1",
    "bel.1", "sco.1", "tur.1", "rus.1", "aut.1", "sui.1", "nor.1", "swe.1",
    "jpn.1", "kor.1", "aus.1", "ksa.1", "qat.1", "usa.1", "mex.1", "bra.1", "arg.1",
    "uefa.champions", "uefa.europa", "uefa.europa.conf"
)

NOISE_WORDS = {
    "fc", "sc", "cf", "afc", "ac", "as", "fk", "sk", "bk", "ik", "cd", "ud", "sd",
    "sv", "tsv", "vfb", "vfl", "sg", "rkc", "borussia", "dynamo", "real", "club", "sporting"
}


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
    return "".join(islice(s, max(0, len(s) - count), None))


def clean_float(val):
    if val is None:
        return None
    try:
        s = "".join(ch for ch in str(val).strip() if ch.isdigit() or ch == ".")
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
        return round(dec, 2) if 1.18 <= dec <= 5.20 else None
    except Exception:
        return None


def normalize_line_str(raw):
    s = "".join(ch for ch in str(raw or "").strip() if ch.isdigit() or ch in (".", "/"))
    if not s:
        return ""
    if "/" in s:
        parts = s.split("/")
        if len(parts) == 2:
            try:
                p0, p1 = float(nth(parts, 0)), float(nth(parts, 1))
                return f"{p0:g}/{p1:g}" if p0 != int(p0) or p1 != int(p1) else f"{p0:.1f}/{p1:.1f}"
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
    return s


def parse_iso_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(normalize_kickoff(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def norm_tokens(name):
    s = str(name or "").lower()
    s = re.sub(r"\W+", " ", s)
    s = re.sub(r"\b(?:qadisiyah|qadsiah|qadisiya)\b", "qadisiya", s)
    s = re.sub(r"\b(?:krylya|krylia)\b", "krylia", s)
    s = re.sub(r"\bman utd\b", "manchester united", s)
    s = re.sub(r"\bman city\b", "manchester city", s)
    words = list(w for w in s.split() if w not in ("women", "w", "u19", "u20", "u21", "u23"))
    core = list(w for w in words if w not in NOISE_WORDS and len(w) >= 2)
    return core if core else words


def team_sim(a, b):
    la, lb = str(a or "").lower(), str(b or "").lower()
    if bool(re.search(r"\bwomen\b|\(w\)", la)) != bool(re.search(r"\bwomen\b|\(w\)", lb)):
        return 0.0
    if bool(re.search(r"\bu(?:19|20|21|23)\b", la)) != bool(re.search(r"\bu(?:19|20|21|23)\b", lb)):
        return 0.0
    ta, tb = norm_tokens(a), norm_tokens(b)
    if not ta or not tb:
        return 0.0
    sa, sb = " ".join(ta), " ".join(tb)
    if sa == sb:
        return 1.0
    set_a, set_b = set(ta), set(tb)
    inter = len(set_a & set_b)
    if inter > 0:
        min_c = inter / min(len(set_a), len(set_b))
        max_c = inter / max(len(set_a), len(set_b))
        short_first = nth(ta if len(ta) <= len(tb) else tb, 0, "")
        if min_c >= 1.0 and len(short_first) >= 4:
            return 0.90
        return 0.55 * min_c + 0.45 * max_c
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


def decode_side(comb):
    toks = set()
    for k in ("str", "sel", "combId", "code", "name_en", "nameEn"):
        v = comb.get(k)
        if v is not None and str(v).strip():
            toks.add(str(v).strip().upper())
    for s in (comb.get("selections") or ()):
        if isinstance(s, dict):
            for k in ("str", "sel", "selId", "name_en", "nameEn"):
                v = s.get(k)
                if v is not None and str(v).strip():
                    toks.add(str(v).strip().upper())
    if toks & {"H", "HIGH", "OVER", "O", "00", "HI", "101"}:
        return "OVER"
    if toks & {"L", "LOW", "UNDER", "U", "01", "LO", "102"}:
        return "UNDER"
    return ""


def parse_hkjc_nodes(payload, store):
    found = list()

    def walk(node):
        if isinstance(node, dict):
            if node.get("homeTeam") and node.get("awayTeam"):
                found.append(node)
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    for m in found:
        mid = str(m.get("id") or m.get("frontEndId") or "").strip()
        if not mid:
            continue
        st = str(m.get("status") or "").upper()
        if st in ("CLOSED", "COMPLETED", "CANCELLED", "ABANDONED", "POSTPONED", "INPLAY", "STARTED"):
            continue
        home = extract_en_name(m.get("homeTeam"))
        away = extract_en_name(m.get("awayTeam"))
        league = extract_en_name(m.get("tournament")) or "Football"
        if not home or not away:
            continue
        code = str(m.get("frontEndId") or mid).strip()
        ko = normalize_kickoff(m.get("kickOffTime") or m.get("matchTime") or m.get("matchDate") or "")
        rec = store.get(mid) or dict(
            id=mid, code=code, league=league, leagueEn=league,
            home=home, homeEn=home, away=away, awayEn=away,
            kickoff=ko, lines=list(), hadHome=None, hadDraw=None, hadAway=None
        )
        if ko and (not rec.get("kickoff") or "T" in ko):
            put(rec, "kickoff", ko)

        line_map = dict((ln.get("line"), ln) for ln in rec.get("lines", ()) if ln.get("line"))
        for pool in (m.get("foPools") or m.get("pools") or ()):
            if not isinstance(pool, dict) or not is_open_status(pool):
                continue
            ptype = str(pool.get("oddsType") or pool.get("poolType") or "").upper()
            if ptype in ("HIL", "HILO"):
                for idx_l, ln in enumerate(pool.get("lines") or ()):
                    if not isinstance(ln, dict) or not is_open_status(ln):
                        continue
                    cond = normalize_line_str(ln.get("condition") or ln.get("line") or ln.get("mainLine"))
                    if not cond:
                        continue
                    combos = list(c for c in (ln.get("combinations") or ln.get("selections") or ()) if isinstance(c, dict) and is_open_status(c))
                    o_hi, o_lo = None, None
                    for c in combos:
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        side = decode_side(c)
                        if odd and side == "OVER":
                            o_hi = odd
                        elif odd and side == "UNDER":
                            o_lo = odd
                    if not (o_hi and o_lo) and len(combos) == 2:
                        c0, c1 = nth(combos, 0, dict()), nth(combos, 1, dict())
                        v0 = clean_float(c0.get("currentOdds") or c0.get("odds"))
                        v1 = clean_float(c1.get("currentOdds") or c1.get("odds"))
                        if v0 and v1:
                            o_hi, o_lo = v0, v1
                    if o_hi and o_lo:
                        put(line_map, cond, dict(
                            line=cond, over=o_hi, under=o_lo,
                            high=o_hi, low=o_lo, isMain=bool(ln.get("main") or idx_l == 0)
                        ))
            elif ptype == "HAD":
                for ln in (pool.get("lines") or ()):
                    if not isinstance(ln, dict) or not is_open_status(ln):
                        continue
                    combos = list(c for c in (ln.get("combinations") or ()) if isinstance(c, dict) and is_open_status(c))
                    for c in combos:
                        odd = clean_float(c.get("currentOdds") or c.get("odds"))
                        sel = str(c.get("str") or "").upper()
                        if odd:
                            if sel in ("H", "HOME", "00", "1"):
                                put(rec, "hadHome", odd)
                            elif sel in ("D", "DRAW", "01", "X"):
                                put(rec, "hadDraw", odd)
                            elif sel in ("A", "AWAY", "02", "2"):
                                put(rec, "hadAway", odd)
        put(rec, "lines", list(line_map.values()))
        put(store, mid, rec)


def count_after_20hkt(store):
    now_hkt = datetime.now(HKT)
    cutoff = now_hkt.replace(hour=20, minute=1, second=0, microsecond=0)
    if now_hkt >= cutoff:
        cutoff = now_hkt + timedelta(minutes=15)
    cnt = 0
    for rec in store.values():
        ts = parse_iso_ts(rec.get("kickoff"))
        if ts and ts >= cutoff.timestamp():
            cnt += 1
    return cnt


def load_sdk_and_direct(store):
    if os.path.exists("/tmp/sdk_matches.json"):
        try:
            with open("/tmp/sdk_matches.json", "r", encoding="utf-8") as f:
                parse_hkjc_nodes(json.load(f), store)
            print(f"SDK matches loaded: {len(store)} | Post-cutoff: {count_after_20hkt(store)}")
        except Exception as e:
            print(f"SDK file note: {e}")

    if count_after_20hkt(store) >= 25 or not os.path.exists("/tmp/query.graphql"):
        return

    with open("/tmp/query.graphql", "r", encoding="utf-8") as f:
        q_str = f.read()
    types_pair = list(("HAD", "HIL"))
    base = dict(
        fbOddsTypes=types_pair, fbOddsTypesM=types_pair,
        featuredMatchesOnly=False, earlySettlementOnly=False,
        inplayOnly=False, showAllMatch=False,
        startDate=None, endDate=None, tournIds=None,
        matchIds=None, frontEndIds=None, startIndex=None, endIndex=None
    )
    now_hkt = datetime.now(HKT)
    slices = list((None, None, i, i + 49) for i in (1, 51, 101, 151, 201, 251))
    for d in range(7):
        ymd = (now_hkt + timedelta(days=d)).strftime("%Y-%m-%d")
        slices.append((ymd, ymd, None, None))
        slices.append((ymd, ymd, 1, 50))
        slices.append((ymd, ymd, 51, 100))

    for sd, ed, si, ei in slices:
        v = dict(base, startDate=sd, endDate=ed, startIndex=si, endIndex=ei)
        body = json.dumps(dict(query=q_str, variables=v)).encode("utf-8")
        req = urllib.request.Request(
            HKJC_GQL_URL, data=body, method="POST",
            headers=dict({
                "Content-Type": "application/json", "Accept": "application/json",
                "Origin": "https://bet.hkjc.com", "Referer": "https://bet.hkjc.com/",
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            })
        )
        try:
            with urllib.request.urlopen(req, timeout=16) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                if not res.get("errors"):
                    parse_hkjc_nodes(res, store)
        except Exception:
            pass


async def fetch_playwright_full(store):
    now_hkt = datetime.now(HKT)
    dates = list((now_hkt + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7))
    async with async_playwright() as pw:
        for eng in ("firefox", "chromium"):
            if count_after_20hkt(store) >= 25:
                break
            templates = list()
            launcher = getattr(pw, eng)
            args = list(("--no-sandbox",)) if eng == "chromium" else list()
            browser = await launcher.launch(headless=True, args=args)
            ctx_opts = dict(locale="en-US", timezone_id="Asia/Hong_Kong", viewport=dict(width=1440, height=2600))
            if eng == "chromium" and browser.version:
                put(ctx_opts, "user_agent", f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{browser.version} Safari/537.36")
            ctx = await browser.new_context(**ctx_opts)
            page = await ctx.new_page()

            async def on_resp(res):
                if "graphql" in res.url.lower() and res.request.method == "POST":
                    try:
                        data = await res.json()
                        before = len(store)
                        parse_hkjc_nodes(data, store)
                        pdata = res.request.post_data or ""
                        if (len(store) > before or "matches" in pdata) and pdata:
                            raw_h = await res.request.all_headers()
                            safe_h = dict((k, v) for k, v in raw_h.items() if k.lower() not in ("content-length", "host", "connection", "cookie"))
                            templates.append(dict(url=res.url, headers=safe_h, post_data=pdata))
                    except Exception:
                        pass

            page.on("response", on_resp)
            for u in HKJC_URLS:
                if count_after_20hkt(store) >= 25:
                    break
                try:
                    await page.goto(u, wait_until="domcontentloaded", timeout=50000)
                    await page.wait_for_timeout(4000)
                    for _ in range(14):
                        await page.evaluate("""() => {
                            window.scrollBy(0, 1100);
                            for (const el of document.querySelectorAll('div, main, section')) {
                                if (el.scrollHeight > el.clientHeight + 120) el.scrollTop += 1100;
                            }
                            for (const b of document.querySelectorAll('button, a, div, span')) {
                                const t = (b.textContent || '').trim();
                                if (/^(show more|load more|more matches)$/i.test(t)) b.click();
                            }
                        }""")
                        await page.wait_for_timeout(900)
                except Exception as e:
                    print(f"Playwright {eng} nav note: {e}")

            for tmpl in list(islice(templates, 3)):
                try:
                    body = json.loads(tmpl.get("post_data"))
                    v = body.setdefault("variables", dict())
                    for clr in ("matchIds", "frontEndIds", "tournIds"):
                        put(v, clr, None)
                    put(v, "featuredMatchesOnly", False)
                    put(v, "inplayOnly", False)
                    runs = list((None, None, s, s + 49) for s in (1, 51, 101, 151, 201, 251))
                    for d_s in dates:
                        runs.append((d_s, d_s, None, None))
                        runs.append((d_s, d_s, 1, 50))
                        runs.append((d_s, d_s, 51, 100))
                    for sd, ed, si, ei in runs:
                        put(v, "startDate", sd)
                        put(v, "endDate", ed)
                        put(v, "startIndex", si)
                        put(v, "endIndex", ei)
                        resp = await page.evaluate("""async ({url, headers, payload}) => {
                            try {
                                const r = await fetch(url, {
                                    method: 'POST', credentials: 'include',
                                    headers: Object.assign({'content-type': 'application/json'}, headers),
                                    body: JSON.stringify(payload)
                                });
                                return await r.json();
                            } catch (e) { return null; }
                        }""", dict(url=tmpl.get("url"), headers=tmpl.get("headers"), payload=body))
                        if resp:
                            parse_hkjc_nodes(resp, store)
                except Exception:
                    pass
            await browser.close()


def fetch_json_url(url, timeout=9):
    req = urllib.request.Request(url, headers=dict({"User-Agent": "Mozilla/5.0"}))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_espn_standings(lg):
    out = dict()
    try:
        st = fetch_json_url(f"https://site.api.espn.com/apis/v2/sports/soccer/{lg}/standings", timeout=8)
        entries = list()
        for ch in (st.get("children") or (st,)):
            entries.extend(((ch.get("standings") or dict()).get("entries")) or ())
        gf_s, gp_s, rows = 0.0, 0.0, list()
        for ent in entries:
            nm = ((ent.get("team") or dict()).get("displayName") or "").strip()
            smap = dict((s.get("name"), s.get("value")) for s in (ent.get("stats") or ()) if s.get("name"))
            gp = float(smap.get("gamesPlayed") or 0)
            gf = float(smap.get("pointsFor") or 0)
            ga = float(smap.get("pointsAgainst") or 0)
            if nm and gp >= 3:
                gf_s += gf
                gp_s += gp
                rows.append((nm, gp, gf, ga))
        avg = (gf_s / gp_s) if gp_s > 0 else 1.35
        for nm, gp, gf, ga in rows:
            k = " ".join(norm_tokens(nm))
            if k:
                put(out, k, dict(
                    raw=nm, gp=int(gp),
                    gf=round((gp * (gf / gp) + 6.0 * avg) / (gp + 6.0), 4),
                    ga=round((gp * (ga / gp) + 6.0 * avg) / (gp + 6.0), 4),
                    lgAvg=round(avg, 4)
                ))
    except Exception:
        pass
    return out


def fetch_espn_scoreboard_task(args):
    lg, ymd = args
    fx = list()
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg}/scoreboard"
    if ymd:
        url = f"{url}?dates={ymd}"
    try:
        sb = fetch_json_url(url, timeout=8)
        lg_obj = nth(sb.get("leagues") or (), 0, dict())
        lg_title = lg_obj.get("name") or lg.upper()
        for ev in (sb.get("events") or ()):
            comp = nth(ev.get("competitions") or (), 0, dict())
            state = str(((comp.get("status") or dict()).get("type") or dict()).get("state") or "").lower()
            if state in ("post", "in"):
                continue
            comps = comp.get("competitors") or ()
            if len(comps) < 2:
                continue
            hc = next((c for c in comps if c.get("homeAway") == "home"), nth(comps, 0, dict()))
            ac = next((c for c in comps if c.get("homeAway") == "away"), nth(comps, 1, dict()))
            h_nm = ((hc.get("team") or dict()).get("displayName") or "").strip()
            a_nm = ((ac.get("team") or dict()).get("displayName") or "").strip()
            if not h_nm or not a_nm:
                continue
            od = nth(comp.get("odds") or (), 0, dict())
            ou = float(od.get("overUnder") or 2.5)
            tot = od.get("total") or dict()
            o_dec = american_to_decimal(((tot.get("over") or dict()).get("close") or dict()).get("odds") or od.get("overOdds"))
            u_dec = american_to_decimal(((tot.get("under") or dict()).get("close") or dict()).get("odds") or od.get("underOdds"))
            ml = od.get("moneyline") or dict()
            h_had = american_to_decimal(((ml.get("home") or dict()).get("close") or dict()).get("odds") or (od.get("homeTeamOdds") or dict()).get("moneyLine"))
            a_had = american_to_decimal(((ml.get("away") or dict()).get("close") or dict()).get("odds") or (od.get("awayTeamOdds") or dict()).get("moneyLine"))
            d_had = american_to_decimal(((ml.get("draw") or dict()).get("close") or dict()).get("odds") or od.get("drawOdds"))
            ev_id = str(ev.get("id") or "")
            o_use, u_use = o_dec or 1.88, u_dec or 1.88
            fx.append(dict(
                id=f"GLB-{ev_id}",
                code=f"GLB-{tail_str(ev_id, 4)}",
                isGlobalBackfill=True,
                league=lg_title, leagueEn=lg_title,
                home=h_nm, homeEn=h_nm, away=a_nm, awayEn=a_nm,
                kickoff=ev.get("date") or "",
                hadHome=h_had, hadDraw=d_had, hadAway=a_had,
                lines=list((dict(line=f"{ou:g}" if ou % 1 else f"{ou:.1f}", over=o_use, under=u_use, high=o_use, low=u_use, isMain=True),)),
                espnQuote=dict(book="Global Market", line=ou, over=o_dec, under=u_dec) if (o_dec and u_dec) else None
            ))
    except Exception:
        pass
    return fx


def lookup_rating(name, ratings):
    k = " ".join(norm_tokens(name))
    if k in ratings:
        return ratings.get(k)
    best, b_sc = None, 0.0
    for r in ratings.values():
        sc = team_sim(name, r.get("raw"))
        if sc >= 0.72 and sc > b_sc:
            best, b_sc = r, sc
    return best


def line_sort_key(ln):
    first = nth(str(ln.get("line") or "2.5").split("/"), 0, "2.5")
    try:
        dist = abs(float(first) - 2.5)
    except Exception:
        dist = 9.0
    return (not ln.get("isMain"), dist)


async def main():
    os.makedirs("data", exist_ok=True)
    old_map = dict()
    if os.path.exists(OUTPUT_PATH):
        try:
            with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
                for pm in (json.load(f).get("matches") or ()):
                    put(old_map, str(pm.get("id")), pm)
        except Exception:
            pass

    store = dict()
    load_sdk_and_direct(store)
    if count_after_20hkt(store) < 25:
        await fetch_playwright_full(store)
    print(f"HKJC store count: {len(store)} | Post-cutoff count: {count_after_20hkt(store)}")

    now_utc = datetime.now(timezone.utc)
    now_ts = now_utc.timestamp()
    single_dates = list((None,)) + list((now_utc + timedelta(days=d)).strftime("%Y%m%d") for d in (0, 1, 2, 3))

    ratings, espn_fx = dict(), list()
    with ThreadPoolExecutor(max_workers=12) as pool:
        for r_loc in pool.map(fetch_espn_standings, ESPN_LEAGUES):
            ratings.update(r_loc)
        sb_tasks = list((lg, d) for lg in ESPN_LEAGUES for d in single_dates)
        for fx_loc in pool.map(fetch_espn_scoreboard_task, sb_tasks):
            espn_fx.extend(fx_loc)

    matches = list()
    for rec in store.values():
        ko_ts = parse_iso_ts(rec.get("kickoff"))
        if ko_ts and ko_ts < now_ts - 180:
            continue
        if not rec.get("lines") and not rec.get("hadHome"):
            continue
        if rec.get("lines"):
            rec.get("lines").sort(key=line_sort_key)
            m0 = nth(rec.get("lines"), 0)
            put(rec, "line", m0.get("line"))
            put(rec, "oddsHigh", m0.get("over"))
            put(rec, "oddsLow", m0.get("under"))
            put(rec, "hasHilo", True)
        else:
            put(rec, "line", "Pending")
            put(rec, "oddsHigh", None)
            put(rec, "oddsLow", None)
            put(rec, "hasHilo", False)
        matches.append(rec)

    need_backfill = count_after_20hkt(store) < 20
    seen_ids = set()
    for ef in espn_fx:
        eid = ef.get("id")
        if not eid or eid in seen_ids:
            continue
        seen_ids.add(eid)
        e_ts = parse_iso_ts(ef.get("kickoff"))
        if not e_ts or e_ts < now_ts:
            continue
        paired = None
        for hm in matches:
            m_ts = parse_iso_ts(hm.get("kickoff"))
            if m_ts and abs(m_ts - e_ts) <= 43200:
                if team_sim(hm.get("home"), ef.get("home")) >= 0.68 and team_sim(hm.get("away"), ef.get("away")) >= 0.68:
                    paired = hm
                    break
        if paired:
            if ef.get("espnQuote"):
                put(paired, "sharpQuotes", list((ef.get("espnQuote"),)))
            if not paired.get("hadHome") and ef.get("hadHome"):
                put(paired, "hadHome", ef.get("hadHome"))
                put(paired, "hadDraw", ef.get("hadDraw"))
                put(paired, "hadAway", ef.get("hadAway"))
        elif need_backfill:
            m0 = nth(ef.get("lines"), 0)
            put(ef, "line", m0.get("line"))
            put(ef, "oddsHigh", m0.get("over"))
            put(ef, "oddsLow", m0.get("under"))
            put(ef, "hasHilo", True)
            put(ef, "sharpQuotes", list((ef.get("espnQuote"),)) if ef.get("espnQuote") else list())
            matches.append(ef)

    if not matches:
        print("0 matches available; preserving prior JSON.")
        return

    now_iso = now_utc.isoformat()
    by_day = dict()
    for m in matches:
        prev = old_map.get(str(m.get("id")))
        if m.get("hasHilo"):
            put(m, "openLine", prev.get("openLine", m.get("line")) if (prev and prev.get("openHigh")) else m.get("line"))
            put(m, "openHigh", prev.get("openHigh", m.get("oddsHigh")) if (prev and prev.get("openHigh")) else m.get("oddsHigh"))
            put(m, "openLow", prev.get("openLow", m.get("oddsLow")) if (prev and prev.get("openLow")) else m.get("oddsLow"))
        put(m, "updatedAt", now_iso)
        ts = parse_iso_ts(m.get("kickoff"))
        d_key = datetime.fromtimestamp(ts, HKT).strftime("%Y-%m-%d") if ts else take_str(m.get("kickoff") or "TBD", 10)
        put(by_day, d_key, by_day.get(d_key, 0) + 1)

        rh, ra = lookup_rating(m.get("home"), ratings), lookup_rating(m.get("away"), ratings)
        if rh and ra:
            avg = 0.5 * (rh.get("lgAvg") + ra.get("lgAvg"))
            lam = 1.06 * (rh.get("gf") * ra.get("ga")) / max(0.6, avg) + 0.94 * (ra.get("gf") * rh.get("ga")) / max(0.6, avg)
            val = round(max(1.18, min(4.75, lam)), 3)
            put(m, "formGoals", val)
            put(m, "xgTotal", val)

    matches.sort(key=lambda x: (parse_iso_ts(x.get("kickoff")) or 9999999999, str(x.get("code") or "")))
    out_doc = dict(version="40.0-math", updatedAt=now_iso, count=len(matches), matches=matches)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out_doc, f, ensure_ascii=False, indent=2)
    print(f"v40.0 saved {len(matches)} matches across HKT dates: {by_day}")


if __name__ == "__main__":
    asyncio.run(main())
