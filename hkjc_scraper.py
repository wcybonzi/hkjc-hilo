import glob
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import islice

OUTPUT_PATH = "data/hkjc_hilo.json"
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()

LEAGUE_META = (
    ("L01", "Premier League", "England", False, "eng.1", "soccer_epl", "england|premier league|epl"),
    ("L02", "EFL Championship", "England", True, "eng.2", "soccer_efl_champ", "championship"),
    ("L03", "EFL League One", "England", True, "eng.3", "soccer_england_league1", "league one|league 1"),
    ("L04", "EFL League Two", "England", True, "eng.4", "soccer_england_league2", "league two|league 2"),
    ("L05", "Women's Super League", "England", False, "eng.w.1", "", "women s super league|wsl|barclays wsl"),
    ("L06", "A-League Men", "Australia", False, "aus.1", "soccer_australia_aleague", "a league men|isuzu ute|a-league"),
    ("L07", "A-League Women", "Australia", False, "aus.w.1", "", "a league women|ninja a-league|w-league"),
    ("L08", "NPL New South Wales", "Australia", False, "", "", "npl new south wales|npl nsw"),
    ("L09", "NPL Victoria", "Australia", False, "", "", "npl victoria|npl vic"),
    ("L10", "NPL Queensland", "Australia", False, "", "", "npl queensland|npl qld"),
    ("L11", "J1 League", "Japan", False, "jpn.1", "soccer_japan_j_league", "j1 league|j league"),
    ("L12", "J2 League", "Japan", False, "", "", "j2 league"),
    ("L13", "WE League", "Japan", False, "", "", "we league"),
    ("L14", "K League 1", "South Korea", False, "kor.1", "soccer_korea_kleague1", "k league 1"),
    ("L15", "K League 2", "South Korea", False, "", "", "k league 2"),
    ("L16", "La Liga", "Spain", False, "esp.1", "soccer_spain_la_liga", "la liga|laliga|primera division"),
    ("L17", "Segunda Division", "Spain", True, "esp.2", "soccer_spain_segunda_division", "segunda|laliga 2|hypermotion"),
    ("L18", "Liga F", "Spain", False, "esp.w.1", "", "liga f|primera division femenina"),
    ("L19", "Serie A", "Italy", False, "ita.1", "soccer_italy_serie_a", "italy serie a|serie a"),
    ("L20", "Bundesliga", "Germany", False, "ger.1", "soccer_germany_bundesliga", "bundesliga"),
    ("L21", "2. Bundesliga", "Germany", False, "ger.2", "soccer_germany_bundesliga2", "2. bundesliga|bundesliga 2"),
    ("L22", "Ligue 1", "France", False, "fra.1", "soccer_france_ligue_one", "ligue 1"),
    ("L23", "Ligue 2", "France", False, "fra.2", "soccer_france_ligue_two", "ligue 2"),
    ("L24", "Liga MX", "Mexico", False, "mex.1", "soccer_mexico_ligamx", "liga mx"),
    ("L25", "Liga de Expansion MX", "Mexico", False, "mex.2", "", "expansion mx|ascenso"),
    ("L26", "Major League Soccer", "USA", True, "usa.1", "soccer_usa_mls", "major league soccer|mls"),
    ("L27", "USL Championship", "USA", True, "usa.usl.1", "", "usl championship"),
    ("L28", "Thai League 1", "Thailand", False, "tha.1", "", "thai league"),
    ("L29", "Qatar Stars League", "Qatar", False, "qat.1", "", "qatar stars league"),
    ("L30", "QSL Cup", "Qatar", False, "", "", "qsl cup|qatar stars cup|ooredoo cup"),
    ("L31", "Saudi Pro League", "Saudi Arabia", False, "ksa.1", "soccer_saudi_arabia_pro_league", "saudi pro league|roshan"),
    ("L32", "UAE Pro League", "UAE", False, "uae.1", "", "uae pro league|arabian gulf league|adnoc"),
    ("L33", "UAE League Cup", "UAE", False, "", "", "uae league cup|adib cup"),
    ("L34", "Veikkausliiga", "Finland", False, "fin.1", "soccer_finland_veikkausliiga", "veikkausliiga"),
    ("L35", "Eliteserien", "Norway", False, "nor.1", "soccer_norway_eliteserien", "eliteserien"),
    ("L36", "Allsvenskan", "Sweden", False, "swe.1", "soccer_sweden_allsvenskan", "allsvenskan"),
    ("L37", "Damallsvenskan", "Sweden", False, "", "", "damallsvenskan"),
    ("L38", "Russian Premier League", "Russia", False, "rus.1", "", "russian premier"),
    ("L39", "Argentine Primera", "Argentina", True, "arg.1", "soccer_argentina_primera_division", "liga profesional|argentine primera"),
    ("L40", "Argentina Femenino", "Argentina", False, "", "", "femenino ypf|futbol femenino"),
    ("L41", "Brasileirao Serie A", "Brazil", False, "bra.1", "soccer_brazil_campeonato", "brasileirao|brazil serie a"),
    ("L42", "Brasileirao Serie B", "Brazil", False, "bra.2", "soccer_brazil_serie_b", "brazil serie b|brasileirao serie b"),
    ("L43", "Campeonato Paulista", "Brazil", False, "bra.camp.paulista", "", "paulista|paulistao"),
    ("L44", "Brasileirao Feminino", "Brazil", False, "", "", "brasileiro feminino|brasileirao feminino"),
    ("L45", "Eredivisie", "Netherlands", False, "ned.1", "soccer_netherlands_eredivisie", "eredivisie"),
    ("L46", "Eerste Divisie", "Netherlands", False, "ned.2", "", "eerste divisie|keuken kampioen"),
    ("L47", "Primeira Liga", "Portugal", False, "por.1", "soccer_portugal_primeira_liga", "primeira liga|liga portugal"),
    ("L48", "Scottish Premiership", "Scotland", False, "sco.1", "soccer_spl", "scottish premiership"),
    ("L49", "Belgian Pro League", "Belgium", False, "bel.1", "soccer_belgium_first_div", "jupiler|belgian pro league|first division a"),
    ("L50", "Chilean Primera", "Chile", False, "chi.1", "soccer_chile_campeonato", "primera division de chile|campeonato itau"),
    ("L51", "Copa Chile", "Chile", False, "chi.cup", "", "copa chile"),
    ("L52", "Uruguayan Primera", "Uruguay", False, "uru.1", "", "uruguay|campeonato uruguayo|liga auf"),
    ("L53", "Austrian Bundesliga", "Austria", False, "aut.1", "soccer_austria_bundesliga", "austrian bundesliga|admiral bundesliga"),
    ("L54", "Swiss Super League", "Switzerland", False, "sui.1", "soccer_switzerland_superleague", "swiss super league|brack super league"),
    ("L55", "Danish Superliga", "Denmark", False, "den.1", "soccer_denmark_superliga", "superliga|3f superliga"),
    ("L56", "Egyptian Premier League", "Egypt", False, "egy.1", "", "egyptian premier|nile league"),
    ("L57", "South African Premiership", "South Africa", False, "rsa.1", "", "betway premiership|south african premier|psl"),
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
    s = re.sub(r"\b(?:utd)\b", "united", s)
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
    if min_c >= 1.0 and len(min(sa, sb, key=len)) >= 1:
        return 0.90
    return 0.55 * min_c + 0.45 * (hit / max(len(sa), len(sb)))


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


def fetch_json(url, headers=None, timeout=10):
    h = dict({"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_docx_registry():
    clubs = list()
    docx_files = glob.glob("*.docx") + glob.glob("data/*.docx")
    for path in docx_files:
        try:
            with zipfile.ZipFile(path) as zf:
                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            full_txt = " ".join(el.text for el in root.iter() if el.text)
            # Schema A: Lxx,rank,team,aliases,P,avg,h0,l0,h1,l1,h2,l2,h3,l3,h4,l4
            pat_a = re.compile(
                r"(L\d{2}),(\d+),([^,]+),([^,]*),(\d+),(\d+\.\d+),"
                r"(\d+),(\d+),(\d+),(\d+),(\d+),(\d+),(\d+),(\d+),(\d+),(\d+)"
            )
            for m in pat_a.finditer(full_txt):
                g = m.groups()
                clubs.append(dict(
                    lid=nth(g, 0), team=nth(g, 2).strip(),
                    aliases=list(x.strip() for x in nth(g, 3).split("|") if x.strip()),
                    P=int(nth(g, 4)), avg=float(nth(g, 5)),
                    hi=list((int(nth(g, 6)), int(nth(g, 8)), int(nth(g, 10)), int(nth(g, 12)), int(nth(g, 14))))
                ))
            # Schema B: L30 / L33 W/L derived avg_goals
            pat_b = re.compile(
                r"(L30|L33),(\d+),([^,]+),([^,]*),(\d+),(\d+),(\d+),(\d+),(\d+),(\d+),(-?\d+),(\d+\.\d+)"
            )
            for m in pat_b.finditer(full_txt):
                g = m.groups()
                clubs.append(dict(
                    lid=nth(g, 0), team=nth(g, 2).strip(),
                    aliases=list(x.strip() for x in nth(g, 3).split("|") if x.strip()),
                    P=int(nth(g, 4)), avg=float(nth(g, 11)), hi=None
                ))
            if clubs:
                print(f"Parsed {len(clubs)} club records from {path}")
                break
        except Exception as e:
            print(f"Docx parse note ({path}): {e}")
    return clubs


def match_competition(lg_text, home, away, club_index):
    low_lg = f"{lg_text}".lower()
    is_women = bool(re.search(r"\bwomen\b|femenin|feminino|wsl|we league|damallsvenskan|liga f", low_lg + " " + home.lower()))
    for row in LEAGUE_META:
        lid, title, country, _, _, _, kw = row
        row_women = "women" in title.lower() or lid in ("L05", "L07", "L13", "L18", "L37", "L40", "L44")
        if is_women != row_women:
            continue
        for pat in kw.split("|"):
            if pat and pat in low_lg:
                if pat in ("serie a", "primera division", "premier league", "bundesliga") and country.lower() not in low_lg:
                    continue
                return lid, title
    # Fallback: identify competition directly via team membership in the 945-club registry
    for nm in (home, away):
        k = norm_team(nm)
        if k in club_index:
            lid = club_index.get(k)
            meta = next((r for r in LEAGUE_META if nth(r, 0) == lid), None)
            if meta:
                return lid, nth(meta, 1)
    return None, None


def fetch_kambi_instant(club_index):
    out = list()
    urls = (
        "https://eu-offering-api.kambicdn.com/offering/v2018/ubca/listView/football/all/all/all/matches.json?lang=en_GB&market=ZZ&useCombined=true",
        "https://eu.offering-api.kambicdn.com/offering/v2018/pafse/listView/football/all/all/all/matches.json?lang=en_GB&market=ZZ&useCombined=true",
    )
    for u in urls:
        try:
            data = fetch_json(u, timeout=14)
            for item in (data.get("events") or ()):
                ev = item.get("event") or dict()
                if str(ev.get("state") or "").upper() == "STARTED":
                    continue
                home = str(ev.get("homeName") or "").strip()
                away = str(ev.get("awayName") or "").strip()
                path_parts = list(str(p.get("englishName") or p.get("name") or "") for p in (ev.get("path") or ()))
                lg_raw = " ".join(path_parts) or str(ev.get("group") or "")
                lid, lg_name = match_competition(lg_raw, home, away, club_index)
                if not lid or not home or not away:
                    continue
                lines = list()
                h1, hd, h2 = None, None, None
                for bo in (item.get("betOffers") or ()):
                    bt = str((bo.get("betOfferType") or dict()).get("englishName") or "").lower()
                    crit = str((bo.get("criterion") or dict()).get("englishLabel") or "").lower()
                    outs = bo.get("outcomes") or ()
                    if ("over/under" in bt or "total goals" in crit) and "half" not in crit and "team" not in crit:
                        o_odd, u_odd, ln_val = None, None, None
                        for oc in outs:
                            lbl = str(oc.get("englishLabel") or oc.get("label") or "").upper()
                            raw_o = oc.get("odds")
                            raw_l = oc.get("line")
                            if raw_o and raw_l is not None:
                                dec = round(float(raw_o) / 1000.0, 3)
                                ln_val = float(raw_l) / 1000.0
                                if "OVER" in lbl:
                                    o_odd = dec
                                elif "UNDER" in lbl:
                                    u_odd = dec
                        if o_odd and u_odd and ln_val is not None:
                            lines.append(dict(line=f"{ln_val:g}" if ln_val % 1 else f"{ln_val:.1f}", over=o_odd, under=u_odd, book="Unibet/Kambi"))
                    elif "match" in bt or "1x2" in crit or "regular time" in crit:
                        for oc in outs:
                            tp = str(oc.get("type") or "").upper()
                            raw_o = oc.get("odds")
                            if raw_o:
                                dec = round(float(raw_o) / 1000.0, 3)
                                if tp in ("OT_ONE", "1"):
                                    h1 = dec
                                elif tp in ("OT_CROSS", "X"):
                                    hd = dec
                                elif tp in ("OT_TWO", "2"):
                                    h2 = dec
                if lines or h1:
                    out.append(dict(
                        id=f"KMB-{ev.get('id')}", leagueId=lid, league=lg_name,
                        home=home, away=away, kickoff=ev.get("start") or "",
                        book="Unibet / Kambi", hadHome=h1, hadDraw=hd, hadAway=h2, lines=lines
                    ))
            if len(out) >= 25:
                break
        except Exception as e:
            print(f"Kambi feed note: {e}")
    return out


def fetch_pinnacle_and_oddsapi(club_index):
    out = list()
    # 1. Direct Pinnacle Guest Arcadia Feed
    try:
        mu_list = fetch_json("https://guest.api.arcadia.pinnacle.com/0.1/sports/29/matchups?withSpecials=false", timeout=12)
        mk_list = fetch_json("https://guest.api.arcadia.pinnacle.com/0.1/sports/29/markets/straight", timeout=12)
        mk_by_id = dict()
        for mk in (mk_list or ()):
            if mk.get("period") != 0 or mk.get("isAlternate"):
                pass
            if mk.get("period") == 0:
                mid = mk.get("matchupId")
                mk_by_id.setdefault(mid, list()).append(mk)
        for mu in (mu_list or ()):
            if mu.get("type") != "matchup" or mu.get("isLive"):
                continue
            parts = mu.get("participants") or ()
            hc = next((p for p in parts if p.get("alignment") == "home"), None)
            ac = next((p for p in parts if p.get("alignment") == "away"), None)
            if not hc or not ac:
                continue
            home, away = str(hc.get("name") or "").strip(), str(ac.get("name") or "").strip()
            lg_raw = str(((mu.get("league") or dict()).get("name")) or "")
            lid, lg_name = match_competition(lg_raw, home, away, club_index)
            if not lid:
                continue
            lines, h1, hd, h2 = list(), None, None, None
            for mk in mk_by_id.get(mu.get("id"), ()):
                mtype = mk.get("type")
                prices = mk.get("prices") or ()
                if mtype == "total":
                    ov_p = next((x for x in prices if x.get("designation") == "over"), None)
                    un_p = next((x for x in prices if x.get("designation") == "under"), None)
                    if ov_p and un_p and ov_p.get("points") is not None:
                        o_d, u_d = am_to_dec(ov_p.get("price")), am_to_dec(un_p.get("price"))
                        pt = float(ov_p.get("points"))
                        if o_d and u_d:
                            lines.append(dict(line=f"{pt:g}" if pt % 1 else f"{pt:.1f}", over=o_d, under=u_d, book="Pinnacle", isMain=not mk.get("isAlternate")))
                elif mtype == "moneyline":
                    for x in prices:
                        des = x.get("designation")
                        dec = am_to_dec(x.get("price"))
                        if des == "home":
                            h1 = dec
                        elif des == "draw":
                            hd = dec
                        elif des == "away":
                            h2 = dec
            if lines or h1:
                out.append(dict(
                    id=f"PIN-{mu.get('id')}", leagueId=lid, league=lg_name,
                    home=home, away=away, kickoff=mu.get("startTime") or "",
                    book="Pinnacle", hadHome=h1, hadDraw=hd, hadAway=h2, lines=lines
                ))
    except Exception as e:
        print(f"Pinnacle Arcadia note: {e}")

    # 2. Optional Odds API (Pinnacle / Betfair / Bet365)
    if ODDS_API_KEY:
        for row in LEAGUE_META:
            lid, lg_name, _, _, _, okey, _ = row
            if not okey:
                continue
            try:
                u = f"https://api.the-odds-api.com/v4/sports/{okey}/odds/?apiKey={ODDS_API_KEY}&regions=eu,uk&markets=totals,h2h&oddsFormat=decimal"
                evs = fetch_json(u, timeout=9)
                for ev in (evs or ()):
                    bms = ev.get("bookmakers") or ()
                    b_pick = next((b for b in bms if b.get("key") == "pinnacle"), nth(bms, 0))
                    if not b_pick:
                        continue
                    lines, h1, hd, h2 = list(), None, None, None
                    for mk in (b_pick.get("markets") or ()):
                        outs = mk.get("outcomes") or ()
                        if mk.get("key") == "totals":
                            ov = next((o for o in outs if o.get("name") == "Over"), None)
                            un = next((o for o in outs if o.get("name") == "Under"), None)
                            if ov and un:
                                pt = float(ov.get("point") or 2.5)
                                lines.append(dict(line=f"{pt:g}" if pt % 1 else f"{pt:.1f}", over=float(ov.get("price")), under=float(un.get("price")), book=b_pick.get("title")))
                        elif mk.get("key") == "h2h":
                            for o in outs:
                                if o.get("name") == ev.get("home_team"):
                                    h1 = float(o.get("price"))
                                elif o.get("name") == ev.get("away_team"):
                                    h2 = float(o.get("price"))
                                else:
                                    hd = float(o.get("price"))
                    if lines:
                        out.append(dict(
                            id=f"OAPI-{ev.get('id')}", leagueId=lid, league=lg_name,
                            home=ev.get("home_team"), away=ev.get("away_team"), kickoff=ev.get("commence_time") or "",
                            book=b_pick.get("title") or "Pinnacle", hadHome=h1, hadDraw=hd, hadAway=h2, lines=lines
                        ))
            except Exception:
                pass
    return out


def fetch_espn_task(args):
    lid, lg_name, slug, ymd = args
    fx, st_out = list(), dict()
    if not slug:
        return fx, st_out
    if ymd == "STANDINGS":
        try:
            st = fetch_json(f"https://site.api.espn.com/apis/v2/sports/soccer/{slug}/standings", timeout=8)
            for ch in (st.get("children") or (st,)):
                for ent in (((ch.get("standings") or dict()).get("entries")) or ()):
                    nm = ((ent.get("team") or dict()).get("displayName") or "").strip()
                    smap = dict((s.get("name"), float(s.get("value") or 0)) for s in (ent.get("stats") or ()) if s.get("name"))
                    gp = smap.get("gamesPlayed") or 0
                    if nm and gp >= 3:
                        put(st_out, norm_team(nm), dict(raw=nm, lid=lid, gp=int(gp), avg=round(((smap.get("pointsFor") or 0) + (smap.get("pointsAgainst") or 0)) / gp, 3)))
        except Exception:
            pass
        return fx, st_out

    try:
        q = f"?dates={ymd}" if ymd else ""
        sb = fetch_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard{q}", timeout=8)
        for ev in (sb.get("events") or ()):
            comp = nth(ev.get("competitions") or (), 0, dict())
            state = str(((comp.get("status") or dict()).get("type") or dict()).get("state") or "").lower()
            if state in ("post", "in"):
                continue
            cs = comp.get("competitors") or ()
            if len(cs) < 2:
                continue
            hc = next((c for c in cs if c.get("homeAway") == "home"), nth(cs, 0, dict()))
            ac = next((c for c in cs if c.get("homeAway") == "away"), nth(cs, 1, dict()))
            home = ((hc.get("team") or dict()).get("displayName") or "").strip()
            away = ((ac.get("team") or dict()).get("displayName") or "").strip()
            if not home or not away:
                continue
            od = nth(comp.get("odds") or (), 0, dict())
            tot = od.get("total") or dict()
            o_d = am_to_dec(((tot.get("over") or dict()).get("close") or dict()).get("odds") or od.get("overOdds"))
            u_d = am_to_dec(((tot.get("under") or dict()).get("close") or dict()).get("odds") or od.get("underOdds"))
            ou_pt = od.get("overUnder")
            ml = od.get("moneyline") or dict()
            h1 = am_to_dec(((ml.get("home") or dict()).get("close") or dict()).get("odds") or (od.get("homeTeamOdds") or dict()).get("moneyLine"))
            h2 = am_to_dec(((ml.get("away") or dict()).get("close") or dict()).get("odds") or (od.get("awayTeamOdds") or dict()).get("moneyLine"))
            hd = am_to_dec(((ml.get("draw") or dict()).get("close") or dict()).get("odds") or od.get("drawOdds"))
            lines = list()
            if ou_pt is not None and o_d and u_d:
                pt = float(ou_pt)
                lines.append(dict(line=f"{pt:g}" if pt % 1 else f"{pt:.1f}", over=o_d, under=u_d, book="DraftKings / ESPN"))
            fx.append(dict(
                id=f"ESPN-{ev.get('id')}", leagueId=lid, league=lg_name,
                home=home, away=away, kickoff=ev.get("date") or "",
                book="DraftKings / ESPN" if lines else "Schedule Only",
                hadHome=h1, hadDraw=hd, hadAway=h2, lines=lines
            ))
    except Exception:
        pass
    return fx, st_out


def parse_ts(iso_s):
    try:
        return datetime.fromisoformat(str(iso_s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def main():
    os.makedirs("data", exist_ok=True)
    clubs = parse_docx_registry()
    club_index = dict()
    for c in clubs:
        put(club_index, norm_team(c.get("team")), c.get("lid"))
        for al in (c.get("aliases") or ()):
            put(club_index, norm_team(al), c.get("lid"))

    now_utc = datetime.now(timezone.utc)
    now_ts = now_utc.timestamp()
    dates = list(("",)) + list((now_utc + timedelta(days=d)).strftime("%Y%m%d") for d in range(5))

    pinnacle_fx = fetch_pinnacle_and_oddsapi(club_index)
    kambi_fx = fetch_kambi_instant(club_index)
    print(f"Pinnacle/Sharp: {len(pinnacle_fx)} | Kambi/Unibet: {len(kambi_fx)}")

    espn_fx, live_standings = list(), dict()
    tasks = list()
    for row in LEAGUE_META:
        lid, lg_name, _, _, slug, _, _ = row
        if slug:
            tasks.append((lid, lg_name, slug, "STANDINGS"))
            for d in dates:
                tasks.append((lid, lg_name, slug, d))
    with ThreadPoolExecutor(max_workers=14) as pool:
        for f_loc, s_loc in pool.map(fetch_espn_task, tasks):
            espn_fx.extend(f_loc)
            live_standings.update(s_loc)

    # Merge fixtures: Pinnacle > Kambi/Unibet > DraftKings/ESPN
    merged = list()
    for src_list in (pinnacle_fx, kambi_fx, espn_fx):
        for cand in src_list:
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
                ex_map = dict((ln.get("line"), ln) for ln in (hit.get("lines") or ()))
                for ln in (cand.get("lines") or ()):
                    if ln.get("line") not in ex_map:
                        ex_map.__setitem__(ln.get("line"), ln)
                put(hit, "lines", list(ex_map.values()))
                if not hit.get("hadHome") and cand.get("hadHome"):
                    put(hit, "hadHome", cand.get("hadHome"))
                    put(hit, "hadDraw", cand.get("hadDraw"))
                    put(hit, "hadAway", cand.get("hadAway"))
                if hit.get("book") == "Schedule Only" and cand.get("lines"):
                    put(hit, "book", cand.get("book"))

    merged.sort(key=lambda x: parse_ts(x.get("kickoff")) or 9e15)
    payload = dict(
        version="41.0-global-57",
        updatedAt=now_utc.isoformat(),
        count=len(merged),
        registryClubs=clubs,
        liveStandings=live_standings,
        matches=merged
    )
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print(f"Saved {len(merged)} upcoming 57-league matches to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
