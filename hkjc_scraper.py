import json
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import islice

OUTPUT_PATH = "data/hkjc_hilo.json"
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()

LEAGUE_META = (
    ("L01", "Premier League", "England", "eng.1", "soccer_epl", "premier league|epl"),
    ("L02", "EFL Championship", "England", "eng.2", "soccer_efl_champ", "efl championship|sky bet championship|eng.2"),
    ("L03", "EFL League One", "England", "eng.3", "soccer_england_league1", "league one|eng.3"),
    ("L04", "EFL League Two", "England", "eng.4", "soccer_england_league2", "league two|eng.4"),
    ("L05", "Women's Super League", "England", "eng.w.1", "", "women s super league|barclays wsl|fa wsl"),
    ("L06", "A-League Men", "Australia", "aus.1", "soccer_australia_aleague", "a-league men|isuzu ute|australian a-league"),
    ("L07", "A-League Women", "Australia", "aus.w.1", "", "a-league women|ninja a-league|w-league"),
    ("L08", "NPL New South Wales", "Australia", "", "", "npl new south wales|npl nsw"),
    ("L09", "NPL Victoria", "Australia", "", "", "npl victoria|npl vic"),
    ("L10", "NPL Queensland", "Australia", "", "", "npl queensland|npl qld"),
    ("L11", "J1 League", "Japan", "jpn.1", "soccer_japan_j_league", "j1 league|japanese j1"),
    ("L12", "J2 League", "Japan", "", "", "j2 league|japanese j2"),
    ("L13", "WE League", "Japan", "", "", "we league"),
    ("L14", "K League 1", "South Korea", "kor.1", "soccer_korea_kleague1", "k league 1"),
    ("L15", "K League 2", "South Korea", "", "", "k league 2"),
    ("L16", "La Liga", "Spain", "esp.1", "soccer_spain_la_liga", "spanish laliga|la liga|laliga"),
    ("L17", "Segunda Division", "Spain", "esp.2", "soccer_spain_segunda_division", "segunda division|laliga 2|hypermotion"),
    ("L18", "Liga F", "Spain", "esp.w.1", "", "liga f|primera division femenina"),
    ("L19", "Serie A", "Italy", "ita.1", "soccer_italy_serie_a", "italian serie a|italy serie a"),
    ("L20", "Bundesliga", "Germany", "ger.1", "soccer_germany_bundesliga", "german bundesliga|1. bundesliga"),
    ("L21", "2. Bundesliga", "Germany", "ger.2", "soccer_germany_bundesliga2", "2. bundesliga|german 2. bundesliga|bundesliga 2"),
    ("L22", "Ligue 1", "France", "fra.1", "soccer_france_ligue_one", "french ligue 1|france ligue 1"),
    ("L23", "Ligue 2", "France", "fra.2", "soccer_france_ligue_two", "french ligue 2|france ligue 2"),
    ("L24", "Liga MX", "Mexico", "mex.1", "soccer_mexico_ligamx", "liga mx|mexican liga bbva"),
    ("L25", "Liga de Expansion MX", "Mexico", "mex.2", "", "expansion mx"),
    ("L26", "Major League Soccer", "USA", "usa.1", "soccer_usa_mls", "major league soccer|mls"),
    ("L27", "USL Championship", "USA", "usa.usl.1", "", "usl championship"),
    ("L28", "Thai League 1", "Thailand", "", "", "thai league"),
    ("L29", "Qatar Stars League", "Qatar", "", "", "qatar stars league"),
    ("L30", "QSL Cup", "Qatar", "", "", "qsl cup|qatar stars cup"),
    ("L31", "Saudi Pro League", "Saudi Arabia", "ksa.1", "soccer_saudi_arabia_pro_league", "saudi pro league"),
    ("L32", "UAE Pro League", "UAE", "", "", "uae pro league|arabian gulf league"),
    ("L33", "UAE League Cup", "UAE", "", "", "uae league cup|adib cup"),
    ("L34", "Veikkausliiga", "Finland", "fin.1", "soccer_finland_veikkausliiga", "veikkausliiga"),
    ("L35", "Eliteserien", "Norway", "nor.1", "soccer_norway_eliteserien", "eliteserien|norwegian eliteserien"),
    ("L36", "Allsvenskan", "Sweden", "swe.1", "soccer_sweden_allsvenskan", "allsvenskan|swedish allsvenskan"),
    ("L37", "Damallsvenskan", "Sweden", "", "", "damallsvenskan"),
    ("L38", "Russian Premier League", "Russia", "rus.1", "", "russian premier"),
    ("L39", "Argentine Primera", "Argentina", "arg.1", "soccer_argentina_primera_division", "argentine liga profesional|liga profesional"),
    ("L40", "Argentina Femenino", "Argentina", "", "", "campeonato de futbol femenino|femenino ypf"),
    ("L41", "Brasileirao Serie A", "Brazil", "bra.1", "soccer_brazil_campeonato", "brazilian serie a|brasileirao serie a"),
    ("L42", "Brasileirao Serie B", "Brazil", "bra.2", "soccer_brazil_serie_b", "brazilian serie b|brasileirao serie b"),
    ("L43", "Campeonato Paulista", "Brazil", "", "", "paulista"),
    ("L44", "Brasileirao Feminino", "Brazil", "", "", "brasileiro feminino"),
    ("L45", "Eredivisie", "Netherlands", "ned.1", "soccer_netherlands_eredivisie", "dutch eredivisie|eredivisie"),
    ("L46", "Eerste Divisie", "Netherlands", "ned.2", "", "eerste divisie|keuken kampioen"),
    ("L47", "Primeira Liga", "Portugal", "por.1", "soccer_portugal_primeira_liga", "portuguese primeira|primeira liga|liga portugal"),
    ("L48", "Scottish Premiership", "Scotland", "sco.1", "soccer_spl", "scottish premiership"),
    ("L49", "Belgian Pro League", "Belgium", "bel.1", "soccer_belgium_first_div", "belgian pro league|jupiler"),
    ("L50", "Chilean Primera", "Chile", "chi.1", "soccer_chile_campeonato", "chilean primera|primera division de chile"),
    ("L51", "Copa Chile", "Chile", "", "", "copa chile"),
    ("L52", "Uruguayan Primera", "Uruguay", "uru.1", "", "uruguayan primera|liga auf|campeonato uruguayo"),
    ("L53", "Austrian Bundesliga", "Austria", "aut.1", "soccer_austria_bundesliga", "austrian bundesliga"),
    ("L54", "Swiss Super League", "Switzerland", "sui.1", "soccer_switzerland_superleague", "swiss super league"),
    ("L55", "Danish Superliga", "Denmark", "den.1", "soccer_denmark_superliga", "danish superliga|3f superliga"),
    ("L56", "Egyptian Premier League", "Egypt", "", "", "egyptian premier"),
    ("L57", "South African Premiership", "South Africa", "rsa.1", "", "south african premier|betway premiership"),
)

NOISE = {"fc", "sc", "cf", "afc", "ac", "as", "fk", "sk", "bk", "ik", "cd", "ud", "sd", "sv", "vfb", "vfl", "sg", "club", "de", "ca", "cs"}


def nth(seq, n, default=None):
    return next(islice(seq, n, None), default) if seq is not None else default


def put(d, k, v):
    d.__setitem__(k, v)
    return v


def norm_team(name):
    s = str(name or "").lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"\butd\b", "united", s)
    s = re.sub(r"\W+", " ", s)
    toks = list(t for t in s.split() if t not in NOISE and len(t) >= 2)
    return " ".join(toks) if toks else s.strip()


def team_sim(a, b):
    la, lb = str(a or "").lower(), str(b or "").lower()
    if bool(re.search(r"\bwomen\b|femenin|feminino|ladies|dam\b", la)) != bool(re.search(r"\bwomen\b|femenin|feminino|ladies|dam\b", lb)):
        return 0.0
    na, nb = norm_team(a), norm_team(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sa, sb = set(na.split()), set(nb.split())
    hit = len(sa & sb)
    if not hit:
        return 0.84 if (na in nb or nb in na) and min(len(na), len(nb)) >= 5 else 0.0
    min_c = hit / min(len(sa), len(sb))
    return 0.90 if min_c >= 1.0 else (0.55 * min_c + 0.45 * (hit / max(len(sa), len(sb))))


def am_to_dec(val):
    try:
        s = str(val).strip().upper()
        if s == "EVEN":
            return 2.0
        am = float(s.replace("+", ""))
        if am == 0:
            return None
        d = (1.0 + am / 100.0) if am > 0 else (1.0 + 100.0 / abs(am))
        return round(d, 3) if 1.08 <= d <= 12.0 else None
    except Exception:
        return None


def fetch_json(url, timeout=9):
    req = urllib.request.Request(url, headers=dict({"User-Agent": "Mozilla/5.0", "Accept": "application/json"}))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_embedded_team_index():
    idx = dict()
    if not os.path.exists("index.html"):
        return idx
    try:
        with open("index.html", "r", encoding="utf-8") as f:
            html = f.read()
        m = re.search(r"const\s+TEAM_DB_RAW\s*=\s*`([^`]+)`", html)
        if not m:
            return idx
        for line in m.group(1).strip().splitlines():
            line = line.strip()
            if "=" not in line:
                continue
            lid, rest = line.split("=", 1)
            for item in rest.split(";"):
                if not item.strip():
                    continue
                names_part = nth(item.split(","), 0, "")
                for nm in names_part.split("|"):
                    k = norm_team(nm)
                    if k:
                        put(idx, k, lid.strip())
    except Exception as e:
        print(f"Embedded index note: {e}")
    return idx


def resolve_league(lg_raw, home, away, club_index):
    low = str(lg_raw or "").lower()
    is_w = bool(re.search(r"\bwomen\b|femenin|feminino|wsl|we league|damallsvenskan|liga f", low + " " + str(home).lower()))
    # First check exact club membership from the 945-team index (both teams in same league -> 100% match)
    kh, ka = norm_team(home), norm_team(away)
    lh, la = club_index.get(kh), club_index.get(ka)
    if lh and lh == la:
        meta = next((r for r in LEAGUE_META if nth(r, 0) == lh), None)
        if meta:
            return lh, nth(meta, 1)
    for row in LEAGUE_META:
        lid, title, country, _, _, kw = row
        row_w = lid in ("L05", "L07", "L13", "L18", "L37", "L40", "L44")
        if is_w != row_w:
            continue
        for pat in kw.split("|"):
            if pat and pat in low:
                return lid, title
    chosen = lh or la
    if chosen:
        meta = next((r for r in LEAGUE_META if nth(r, 0) == chosen), None)
        if meta:
            return chosen, nth(meta, 1)
    return None, None


def fetch_pinnacle(club_index):
    out = list()
    try:
        mu_list = fetch_json("https://guest.api.arcadia.pinnacle.com/0.1/sports/29/matchups?withSpecials=false", timeout=11)
        mk_list = fetch_json("https://guest.api.arcadia.pinnacle.com/0.1/sports/29/markets/straight", timeout=11)
        mk_map = dict()
        for mk in (mk_list or ()):
            if mk.get("period") == 0:
                mk_map.setdefault(mk.get("matchupId"), list()).append(mk)
        for mu in (mu_list or ()):
            if mu.get("type") != "matchup" or mu.get("isLive"):
                continue
            ps = mu.get("participants") or ()
            hc = next((p for p in ps if p.get("alignment") == "home"), None)
            ac = next((p for p in ps if p.get("alignment") == "away"), None)
            if not hc or not ac:
                continue
            home, away = str(hc.get("name") or "").strip(), str(ac.get("name") or "").strip()
            lg_raw = str(((mu.get("league") or dict()).get("name")) or "")
            lid, lg_name = resolve_league(lg_raw, home, away, club_index)
            if not lid:
                continue
            lines, h1, hd, h2 = list(), None, None, None
            for mk in mk_map.get(mu.get("id"), ()):
                prs = mk.get("prices") or ()
                if mk.get("type") == "total":
                    ov = next((x for x in prs if x.get("designation") == "over"), None)
                    un = next((x for x in prs if x.get("designation") == "under"), None)
                    if ov and un and ov.get("points") is not None:
                        od, ud = am_to_dec(ov.get("price")), am_to_dec(un.get("price"))
                        pt = float(ov.get("points"))
                        if od and ud:
                            lines.append(dict(line=f"{pt:g}" if pt % 1 else f"{pt:.1f}", over=od, under=ud, book="Pinnacle"))
                elif mk.get("type") == "moneyline":
                    for x in prs:
                        dec = am_to_dec(x.get("price"))
                        if x.get("designation") == "home":
                            h1 = dec
                        elif x.get("designation") == "draw":
                            hd = dec
                        elif x.get("designation") == "away":
                            h2 = dec
            if lines or h1:
                out.append(dict(
                    id=f"PIN-{mu.get('id')}", leagueId=lid, league=lg_name,
                    home=home, away=away, kickoff=mu.get("startTime") or "",
                    book="Pinnacle", hadHome=h1, hadDraw=hd, hadAway=h2, lines=lines
                ))
    except Exception as e:
        print(f"Pinnacle note: {e}")

    if ODDS_API_KEY:
        for row in LEAGUE_META:
            lid, lg_name, _, _, okey, _ = row
            if not okey:
                continue
            try:
                evs = fetch_json(f"https://api.the-odds-api.com/v4/sports/{okey}/odds/?apiKey={ODDS_API_KEY}&regions=eu,uk&markets=totals,h2h&oddsFormat=decimal", timeout=8)
                for ev in (evs or ()):
                    bms = ev.get("bookmakers") or ()
                    bm = next((b for b in bms if b.get("key") == "pinnacle"), nth(bms, 0))
                    if not bm:
                        continue
                    lines, h1, hd, h2 = list(), None, None, None
                    for mk in (bm.get("markets") or ()):
                        outs = mk.get("outcomes") or ()
                        if mk.get("key") == "totals":
                            ov = next((o for o in outs if o.get("name") == "Over"), None)
                            un = next((o for o in outs if o.get("name") == "Under"), None)
                            if ov and un:
                                pt = float(ov.get("point") or 2.5)
                                lines.append(dict(line=f"{pt:g}" if pt % 1 else f"{pt:.1f}", over=float(ov.get("price")), under=float(un.get("price")), book=bm.get("title")))
                    if lines:
                        out.append(dict(
                            id=f"OA-{ev.get('id')}", leagueId=lid, league=lg_name,
                            home=ev.get("home_team"), away=ev.get("away_team"), kickoff=ev.get("commence_time") or "",
                            book=bm.get("title") or "Pinnacle", hadHome=h1, hadDraw=hd, hadAway=h2, lines=lines
                        ))
            except Exception:
                pass
    return out


def fetch_kambi(club_index):
    out = list()
    urls = (
        "https://eu-offering-api.kambicdn.com/offering/v2018/ubca/listView/football/all/all/all/matches.json?lang=en_GB&market=ZZ&useCombined=true",
        "https://eu-offering-api.kambicdn.com/offering/v2018/pafse/listView/football/all/all/all/matches.json?lang=en_GB&market=ZZ&useCombined=true",
    )
    for u in urls:
        try:
            data = fetch_json(u, timeout=12)
            for it in (data.get("events") or ()):
                ev = it.get("event") or dict()
                if str(ev.get("state") or "").upper() == "STARTED":
                    continue
                home, away = str(ev.get("homeName") or "").strip(), str(ev.get("awayName") or "").strip()
                lg_raw = " ".join(str(p.get("englishName") or p.get("name") or "") for p in (ev.get("path") or ()))
                lid, lg_name = resolve_league(lg_raw, home, away, club_index)
                if not lid or not home or not away:
                    continue
                lines, h1, hd, h2 = list(), None, None, None
                for bo in (it.get("betOffers") or ()):
                    bt = str((bo.get("betOfferType") or dict()).get("englishName") or "").lower()
                    cr = str((bo.get("criterion") or dict()).get("englishLabel") or "").lower()
                    outs = bo.get("outcomes") or ()
                    if ("over/under" in bt or "total goals" in cr) and "half" not in cr and "team" not in cr:
                        oo, uo, lv = None, None, None
                        for oc in outs:
                            lb = str(oc.get("englishLabel") or oc.get("label") or "").upper()
                            if oc.get("odds") and oc.get("line") is not None:
                                lv = float(oc.get("line")) / 1000.0
                                dec = round(float(oc.get("odds")) / 1000.0, 3)
                                if "OVER" in lb:
                                    oo = dec
                                elif "UNDER" in lb:
                                    uo = dec
                        if oo and uo and lv is not None:
                            lines.append(dict(line=f"{lv:g}" if lv % 1 else f"{lv:.1f}", over=oo, under=uo, book="Unibet"))
                    elif "match" in bt or "regular time" in cr:
                        for oc in outs:
                            if oc.get("odds"):
                                dec = round(float(oc.get("odds")) / 1000.0, 3)
                                tp = str(oc.get("type") or "")
                                if tp == "OT_ONE":
                                    h1 = dec
                                elif tp == "OT_CROSS":
                                    hd = dec
                                elif tp == "OT_TWO":
                                    h2 = dec
                if lines or h1:
                    out.append(dict(
                        id=f"KMB-{ev.get('id')}", leagueId=lid, league=lg_name,
                        home=home, away=away, kickoff=ev.get("start") or "",
                        book="Unibet" if lines else "Schedule Only", hadHome=h1, hadDraw=hd, hadAway=h2, lines=lines
                    ))
            if len(out) >= 20:
                break
        except Exception as e:
            print(f"Kambi note: {e}")
    return out


def fetch_global_day(args):
    ymd, club_index = args
    out = list()
    try:
        sb = fetch_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard?limit=300&dates={ymd}", timeout=10)
        for ev in (sb.get("events") or ()):
            comp = nth(ev.get("competitions") or (), 0, dict())
            st = str(((comp.get("status") or dict()).get("type") or dict()).get("state") or "").lower()
            if st in ("in", "post"):
                continue
            cs = comp.get("competitors") or ()
            if len(cs) < 2:
                continue
            hc = next((c for c in cs if c.get("homeAway") == "home"), nth(cs, 0, dict()))
            ac = next((c for c in cs if c.get("homeAway") == "away"), nth(cs, 1, dict()))
            home = ((hc.get("team") or dict()).get("displayName") or "").strip()
            away = ((ac.get("team") or dict()).get("displayName") or "").strip()
            slug_raw = str(((ev.get("season") or dict()).get("slug")) or "").replace("-", " ")
            lid, lg_name = resolve_league(slug_raw, home, away, club_index)
            if not lid or not home or not away:
                continue
            od = nth(comp.get("odds") or (), 0, dict())
            tot = od.get("total") or dict()
            o_d = am_to_dec(((tot.get("over") or dict()).get("close") or dict()).get("odds") or od.get("overOdds"))
            u_d = am_to_dec(((tot.get("under") or dict()).get("close") or dict()).get("odds") or od.get("underOdds"))
            ml = od.get("moneyline") or dict()
            h1 = am_to_dec(((ml.get("home") or dict()).get("close") or dict()).get("odds") or (od.get("homeTeamOdds") or dict()).get("moneyLine"))
            h2 = am_to_dec(((ml.get("away") or dict()).get("close") or dict()).get("odds") or (od.get("awayTeamOdds") or dict()).get("moneyLine"))
            hd = am_to_dec(((ml.get("draw") or dict()).get("close") or dict()).get("odds") or od.get("drawOdds"))
            lines = list()
            if od.get("overUnder") is not None and o_d and u_d:
                pt = float(od.get("overUnder"))
                lines.append(dict(line=f"{pt:g}" if pt % 1 else f"{pt:.1f}", over=o_d, under=u_d, book="DraftKings"))
            out.append(dict(
                id=f"GLB-{ev.get('id')}", leagueId=lid, league=lg_name,
                home=home, away=away, kickoff=ev.get("date") or "",
                book="DraftKings" if lines else "Schedule Only", hadHome=h1, hadDraw=hd, hadAway=h2, lines=lines
            ))
    except Exception as e:
        print(f"Global day {ymd} note: {e}")
    return out


def fetch_standings(row):
    lid, _, _, slug, _, _ = row
    st_out = dict()
    if not slug:
        return st_out
    try:
        st = fetch_json(f"https://site.api.espn.com/apis/v2/sports/soccer/{slug}/standings", timeout=8)
        for ch in (st.get("children") or (st,)):
            for ent in (((ch.get("standings") or dict()).get("entries")) or ()):
                nm = ((ent.get("team") or dict()).get("displayName") or "").strip()
                smap = dict((s.get("name"), float(s.get("value") or 0)) for s in (ent.get("stats") or ()) if s.get("name"))
                gp = smap.get("gamesPlayed") or 0
                if nm and gp >= 3:
                    avg = round(((smap.get("pointsFor") or 0) + (smap.get("pointsAgainst") or 0)) / gp, 3)
                    put(st_out, norm_team(nm), dict(raw=nm, lid=lid, gp=int(gp), avg=avg))
    except Exception:
        pass
    return st_out


def parse_ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def main():
    os.makedirs("data", exist_ok=True)
    club_index = load_embedded_team_index()
    print(f"Indexed {len(club_index)} embedded team keys across L01-L57")

    now_utc = datetime.now(timezone.utc)
    now_ts = now_utc.timestamp()
    ymds = list((now_utc + timedelta(days=d)).strftime("%Y%m%d") for d in range(6))

    pin_fx = fetch_pinnacle(club_index)
    kmb_fx = fetch_kambi(club_index)

    glb_fx, live_st = list(), dict()
    with ThreadPoolExecutor(max_workers=12) as pool:
        for f_l in pool.map(fetch_global_day, list((d, club_index) for d in ymds)):
            glb_fx.extend(f_l)
        for s_l in pool.map(fetch_standings, LEAGUE_META):
            live_st.update(s_l)

    merged = list()
    for batch in (pin_fx, kmb_fx, glb_fx):
        for cand in batch:
            c_ts = parse_ts(cand.get("kickoff"))
            if not c_ts or c_ts <= now_ts:
                continue
            hit = None
            for ex in merged:
                e_ts = parse_ts(ex.get("kickoff"))
                if e_ts and abs(e_ts - c_ts) <= 43200:
                    if team_sim(ex.get("home"), cand.get("home")) >= 0.68 and team_sim(ex.get("away"), cand.get("away")) >= 0.68:
                        hit = ex
                        break
            if not hit:
                merged.append(cand)
            else:
                lmap = dict((ln.get("line"), ln) for ln in (hit.get("lines") or ()))
                for ln in (cand.get("lines") or ()):
                    if ln.get("line") not in lmap:
                        put(lmap, ln.get("line"), ln)
                put(hit, "lines", list(lmap.values()))
                if not hit.get("hadHome") and cand.get("hadHome"):
                    put(hit, "hadHome", cand.get("hadHome"))
                    put(hit, "hadDraw", cand.get("hadDraw"))
                    put(hit, "hadAway", cand.get("hadAway"))
                if hit.get("book") == "Schedule Only" and cand.get("lines"):
                    put(hit, "book", cand.get("book"))

    merged.sort(key=lambda x: parse_ts(x.get("kickoff")) or 9e15)
    doc = dict(version="42.0-team-945", updatedAt=now_utc.isoformat(), count=len(merged), liveStandings=live_st, matches=merged)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    print(f"v42.0 saved {len(merged)} upcoming matches across L01-L57")


if __name__ == "__main__":
    main()
