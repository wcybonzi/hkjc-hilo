import json
import os
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import islice

OUTPUT_PATH = "data/hkjc_hilo.json"
ENGINE_VERSION = "45.0-calibrated-nonint"
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "").strip()

WOMEN_LIDS = {"L05", "L07", "L13", "L18", "L37", "L40", "L44"}
WOMEN_TAG_RE = re.compile(
    r"\b(?:women|woman|w-league|wsl|liga f|we league|damallsvenskan|"
    r"femenina|femenino|feminino|femminile|frauen|ladies|dam|vrouwen)\b"
    r"|\(\s*w\s*\)|\ba-league\s+w\b",
    re.I,
)

LEAGUE_RULES = (
    ("L05", "Women's Super League", "england|english", "super league|wsl", "men|amateur|championship|cup", "eng.w.1", "", False),
    ("L07", "A-League Women", "australia|australian", "a-league|w-league|ninja", "youth|npl", "aus.w.1", "", False),
    ("L13", "WE League", "japan|japanese", "we league", "cup", "", "", False),
    ("L18", "Liga F", "spain|spanish", "liga f|primera division femenina|femenina", "2|cup", "esp.w.1", "", False),
    ("L37", "Damallsvenskan", "sweden|swedish", "damallsvenskan", "elitettan|cup", "", "", False),
    ("L40", "Argentina Femenino", "argentina|argentine", "femenino|primera a", "reserve|b", "", "", False),
    ("L44", "Brasileirao Feminino", "brazil|brazilian", "brasileiro feminino|serie a1|feminino", "a2|a3|paulista|u20", "", "", False),
    ("L01", "English Premier League", "england|english", "premier league|epl", "2|u18|u21|u23|women|wsl|national|northern|southern|isthmian|cup|trophy", "eng.1", "soccer_epl", False),
    ("L02", "EFL Championship", "england|english", "championship", "u21|u23|women|scottish|usl|cup|trophy", "eng.2", "soccer_efl_champ", True),
    ("L03", "EFL League One", "england|english", "league one|league 1", "u21|women|scottish|china|thai|french|cup|trophy", "eng.3", "soccer_england_league1", True),
    ("L04", "EFL League Two", "england|english", "league two|league 2", "u21|women|scottish|greek|greece|french|cup|trophy", "eng.4", "soccer_england_league2", True),
    ("L06", "A-League Men", "australia|australian", "a-league|a league", "women|w-league|youth|npl", "aus.1", "soccer_australia_aleague", False),
    ("L08", "NPL New South Wales", "australia|australian", "npl new south wales|new south wales npl|nsw npl|npl nsw", "women|u20|2", "", "", False),
    ("L09", "NPL Victoria", "australia|australian", "npl victoria|victoria npl|npl vic", "women|u20|2", "", "", False),
    ("L10", "NPL Queensland", "australia|australian", "npl queensland|queensland npl|npl qld", "women|u20|2", "", "", False),
    ("L11", "J1 League", "japan|japanese", "j1 league|j.league|j-league|j league 1", "j2|j3|women|we league|cup", "jpn.1", "soccer_japan_j_league", False),
    ("L12", "J2 League", "japan|japanese", "j2 league|j.league 2|j league 2", "j1|j3|women|cup", "jpn.2", "", False),
    ("L14", "K League 1", "korea|south korea", "k league 1|k-league 1", "k league 2|k-league 2|women|cup", "kor.1", "soccer_korea_kleague1", False),
    ("L15", "K League 2", "korea|south korea", "k league 2|k-league 2", "women|cup", "", "", False),
    ("L16", "La Liga", "spain|spanish", "la liga|laliga|primera division", "2|segunda|hypermotion|women|femenina|liga f|rfef|cup", "esp.1", "soccer_spain_la_liga", False),
    ("L17", "Segunda Division", "spain|spanish", "segunda division|laliga 2|la liga 2|hypermotion", "rfef|federacion|women|b", "esp.2", "soccer_spain_segunda_division", True),
    ("L19", "Serie A", "italy|italian", "serie a", "serie b|serie c|women|femminile|primavera|cup|coppa", "ita.1", "soccer_italy_serie_a", False),
    ("L20", "Bundesliga", "germany|german", "bundesliga|1. bundesliga", "2. bundesliga|bundesliga 2|3. liga|women|frauen|junior|u19|austria", "ger.1", "soccer_germany_bundesliga", False),
    ("L21", "2. Bundesliga", "germany|german", "2. bundesliga|bundesliga 2", "women|frauen|austria", "ger.2", "soccer_germany_bundesliga2", False),
    ("L22", "Ligue 1", "france|french", "ligue 1", "ligue 2|feminine|women|u19|cup|coupe", "fra.1", "soccer_france_ligue_one", False),
    ("L23", "Ligue 2", "france|french", "ligue 2", "women|feminine|cup|coupe", "fra.2", "soccer_france_ligue_two", False),
    ("L24", "Liga MX", "mexico|mexican", "liga mx|primera division", "expansion|femenil|women|u23|u20|cup", "mex.1", "soccer_mexico_ligamx", False),
    ("L25", "Liga de Expansion MX", "mexico|mexican", "expansion mx|liga de expansion", "women|femenil", "mex.2", "", False),
    ("L26", "Major League Soccer", "usa|united states", "major league soccer|mls", "next pro|usl|women|nwsl|cup", "usa.1", "soccer_usa_mls", True),
    ("L27", "USL Championship", "usa|united states", "usl championship", "league one|league two|women|super league", "usa.usl.1", "", True),
    ("L28", "Thai League 1", "thailand|thai", "thai league 1|thai league", "2|3|cup|women", "tha.1", "", False),
    ("L29", "Qatar Stars League", "qatar|qatari", "stars league", "cup|2|reserve", "", "", False),
    ("L30", "QSL Cup", "qatar|qatari", "stars cup|qsl cup|ooredoo cup", "league", "", "", False),
    ("L31", "Saudi Pro League", "saudi", "pro league|professional league|roshan", "division 1|first division|women|youth|cup", "ksa.1", "soccer_saudi_arabia_pro_league", False),
    ("L32", "UAE Pro League", "uae|united arab emirates", "pro league|arabian gulf league|adnoc", "cup|division 1|u21|u23", "", "", False),
    ("L33", "UAE League Cup", "uae|united arab emirates", "league cup|adib cup|arabian gulf cup", "pro league", "", "", False),
    ("L34", "Veikkausliiga", "finland|finnish", "veikkausliiga", "ykkonen|ykkosliiga|women|cup", "fin.1", "soccer_finland_veikkausliiga", False),
    ("L35", "Eliteserien", "norway|norwegian", "eliteserien", "obos|1. divisjon|toppserien|women|cup", "nor.1", "soccer_norway_eliteserien", False),
    ("L36", "Allsvenskan", "sweden|swedish", "allsvenskan", "superettan|damallsvenskan|women|u21|cup", "swe.1", "soccer_sweden_allsvenskan", False),
    ("L38", "Russian Premier League", "russia|russian", "premier league|premier liga", "first league|fnl|youth|women|cup", "rus.1", "", False),
    ("L39", "Argentine Primera", "argentina|argentine", "liga profesional|primera division", "nacional|metro|b|c|reserve|women|femenino|cup|copa", "arg.1", "soccer_argentina_primera_division", True),
    ("L41", "Brasileirao Serie A", "brazil|brazilian", "serie a|brasileirao", "serie b|serie c|serie d|paulista|carioca|gaucho|mineiro|women|feminino|u20|cup|copa", "bra.1", "soccer_brazil_campeonato", False),
    ("L42", "Brasileirao Serie B", "brazil|brazilian", "serie b", "paulista|carioca|women|u20", "bra.2", "soccer_brazil_serie_b", False),
    ("L43", "Campeonato Paulista", "brazil|brazilian", "paulista", "a2|a3|women|feminino|u20|cup", "bra.camp.paulista", "", False),
    ("L45", "Eredivisie", "netherlands|dutch|holland", "eredivisie", "eerste|women|vrouwen|cup|beker", "ned.1", "soccer_netherlands_eredivisie", False),
    ("L46", "Eerste Divisie", "netherlands|dutch|holland", "eerste divisie|keuken kampioen", "women|cup", "ned.2", "", False),
    ("L47", "Primeira Liga", "portugal|portuguese", "primeira liga|liga portugal", "2|segunda|liga 3|revelacao|u23|women|cup|taca", "por.1", "soccer_portugal_primeira_liga", False),
    ("L48", "Scottish Premiership", "scotland|scottish", "premiership|premier league", "championship|league one|league two|women|cup", "sco.1", "soccer_spl", False),
    ("L49", "Belgian Pro League", "belgium|belgian", "pro league|first division a|jupiler", "challenger|1b|women|u21|cup", "bel.1", "soccer_belgium_first_div", False),
    ("L50", "Chilean Primera", "chile|chilean", "primera division|liga de primera", "primera b|segunda|cup|copa|women", "chi.1", "soccer_chile_campeonato", False),
    ("L51", "Copa Chile", "chile|chilean", "copa chile", "primera division", "", "", False),
    ("L52", "Uruguayan Primera", "uruguay|uruguayan", "primera division|liga auf", "segunda|reserve|women|cup", "uru.1", "", False),
    ("L53", "Austrian Bundesliga", "austria|austrian", "bundesliga", "2. liga|erste|women|cup", "aut.1", "soccer_austria_bundesliga", False),
    ("L54", "Swiss Super League", "switzerland|swiss", "super league", "challenge|women|cup", "sui.1", "soccer_switzerland_superleague", False),
    ("L55", "Danish Superliga", "denmark|danish", "superliga|superligaen", "1st division|1. division|women|cup", "den.1", "soccer_denmark_superliga", False),
    ("L56", "Egyptian Premier League", "egypt|egyptian", "premier league", "second|2|cup|women", "", "", False),
    ("L57", "South African Premiership", "south africa|south african", "premiership|premier soccer league|psl|betway", "first division|motsepe|diski|cup|women", "rsa.1", "", False),
)

ALLOWED_NON_INT_LINES = {2.25, 2.5, 2.75, 3.25, 3.5, 3.75, 4.25, 4.5}

FAKE_RE = re.compile(
    r"\b(?:esoccer|e-soccer|esports|e-sports|cyber|virtual|simulated|srl|volta|gt league|battle|"
    r"live arena|2x4|2x5|2x6|2x8|8 mins|10 mins|12 mins|corners|bookings|cards|throw-ins|"
    r"shots on target|offsides|1st half|first half|2nd half|u17|u18|u19|u20|u21|u23|reserves|friendly)\b",
    re.I,
)
GAMER_TAG_RE = re.compile(r"\((?!\s*w\s*\)|\s*women\s*\))[^)]+\)", re.I)
BLOCKED_COMP_RE = re.compile(
    r"\b(?:uefa|champions league|europa|conference league|copa libertadores|copa sudamericana|"
    r"world cup|international|fa cup|efl cup|carabao|copa del rey|coppa italia|dfb pokal|"
    r"coupe de france|playoff|play-off|playoffs|relegation)\b",
    re.I,
)
NOISE = {
    "fc", "sc", "cf", "afc", "ac", "as", "fk", "sk", "bk", "ik",
    "cd", "ud", "sd", "sv", "vfb", "vfl", "sg", "club", "de", "ca", "cs",
}


def nth(seq, n, default=None):
    return next(islice(seq, n, None), default) if seq is not None else default


def is_fake_or_esports(home, away, league_text=""):
    if GAMER_TAG_RE.search(str(home or "")) or GAMER_TAG_RE.search(str(away or "")):
        return True
    return bool(FAKE_RE.search(f"{home} {away} {league_text}"))


def valid_goal_line(val):
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        if "/" in s:
            parts = s.split("/")
            if len(parts) != 2:
                return None
            v = 0.5 * (float(parts[0]) + float(parts[1]))
        else:
            v = float(s)
    except Exception:
        return None
    q = round(v * 4.0) / 4.0
    if abs(v - q) > 0.02 or q not in ALLOWED_NON_INT_LINES:
        return None
    return f"{q:.1f}" if (q * 2.0) % 1.0 == 0 else f"{q:.2f}"


def norm_team(name, strip_women=False):
    s = str(name or "").lower()
    s = re.sub(r"\(\s*(?:w|women)\s*\)", " women ", s)
    if strip_women:
        s = re.sub(r"\b(?:women|woman|femenino|femenina|feminino|ladies|dam)\b", " ", s)
    s = re.sub(r"\butd\b", "united", s)
    s = re.sub(r"\bpathumthani\b", "pathum", s)
    s = re.sub(r"\b(?:qadsiah|qadisiyah)\b", "qadisiya", s)
    s = re.sub(r"\bkrylya\b", "krylia", s)
    s = re.sub(r"\W+", " ", s)
    toks = [t for t in s.split() if t not in NOISE and len(t) >= 2]
    return " ".join(toks) if toks else s.strip()


def team_sim(a, b, ignore_gender=False):
    if not ignore_gender:
        if bool(WOMEN_TAG_RE.search(str(a or ""))) != bool(WOMEN_TAG_RE.search(str(b or ""))):
            return 0.0
    na, nb = norm_team(a, ignore_gender), norm_team(b, ignore_gender)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sa, sb = na.split(), nb.split()
    hits = sum(
        1
        for wa in sa
        if any(
            wa == wb or (min(len(wa), len(wb)) >= 6 and (wa.startswith(wb) or wb.startswith(wa)))
            for wb in sb
        )
    )
    if not hits:
        return 0.0
    min_c = hits / min(len(sa), len(sb))
    return 0.90 if min_c >= 1.0 else (0.55 * min_c + 0.45 * (hits / max(len(sa), len(sb))))


def am_to_dec(val):
    try:
        s = str(val or "").strip().upper()
        if not s:
            return None
        if s == "EVEN":
            return 2.0
        am = float(s.replace("+", ""))
        if am == 0:
            return None
        d = (1.0 + am / 100.0) if am > 0 else (1.0 + 100.0 / abs(am))
        return round(d, 3) if 1.20 <= d <= 6.80 else None
    except Exception:
        return None


def fetch_json(url, timeout=9):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_embedded_clubs():
    """Parses all L01-L57 team names & aliases directly out of index.html."""
    by_lid = {}
    if not os.path.exists("index.html"):
        return by_lid
    try:
        with open("index.html", "r", encoding="utf-8") as f:
            html = f.read()
        for lid, rest in re.findall(r"\b(L\d{2})=([^\n`\"]+)", html):
            if "Danish_Placeholder" in rest:
                continue
            club_list = by_lid.setdefault(lid.strip(), [])
            for item in rest.split(";"):
                names_col = nth(item.split(","), 0, "")
                for nm in names_col.split("|"):
                    clean_nm = nm.strip()
                    if clean_nm and clean_nm not in club_list:
                        club_list.append(clean_nm)
    except Exception as exc:
        print(f"load_embedded_clubs note: {exc}")
    return by_lid


def club_in_league(team_name, lid, clubs_by_lid):
    ig = lid in WOMEN_LIDS
    return any(team_sim(team_name, ref, ignore_gender=ig) >= 0.74 for ref in clubs_by_lid.get(lid, ()))


def strict_resolve_league(country_txt, league_txt, home, away, clubs_by_lid):
    if is_fake_or_esports(home, away, f"{country_txt} {league_txt}"):
        return None, None
    c_low = str(country_txt or "").lower().strip()
    l_low = str(league_txt or "").lower().strip()
    full_low = f"{c_low} {l_low}".strip()
    if BLOCKED_COMP_RE.search(full_low):
        return None, None
    is_women_ctx = bool(WOMEN_TAG_RE.search(f"{full_low} {home} {away}"))
    for row in LEAGUE_RULES:
        lid, title, c_pats, l_pats, ex_pats, _, _, is_trunc = row
        if (lid in WOMEN_LIDS) != is_women_ctx:
            continue
        if not any(cp in c_low or cp in full_low for cp in c_pats.split("|") if cp):
            continue
        if ex_pats and any(re.search(rf"\b{re.escape(ep)}\b", l_low) for ep in ex_pats.split("|") if ep):
            continue
        if not any(lp in l_low for lp in l_pats.split("|") if lp):
            continue
        if club_in_league(home, lid, clubs_by_lid) or club_in_league(away, lid, clubs_by_lid) or is_trunc:
            return lid, title
    for row in LEAGUE_RULES:
        lid, title = row[0], row[1]
        if (lid in WOMEN_LIDS) == is_women_ctx and club_in_league(home, lid, clubs_by_lid) and club_in_league(away, lid, clubs_by_lid):
            return lid, title
    return None, None


def fetch_pinnacle(clubs_by_lid):
    out = []
    try:
        mu_list = fetch_json("https://guest.api.arcadia.pinnacle.com/0.1/sports/29/matchups?withSpecials=false", timeout=11)
        mk_list = fetch_json("https://guest.api.arcadia.pinnacle.com/0.1/sports/29/markets/straight", timeout=11)
        mk_map = {}
        for mk in (mk_list or ()):
            if mk.get("period") == 0:
                mk_map.setdefault(mk.get("matchupId"), []).append(mk)
        for mu in (mu_list or ()):
            if (
                mu.get("type") != "matchup"
                or mu.get("isLive")
                or mu.get("parentId") is not None
                or str(mu.get("units") or "Regular") != "Regular"
            ):
                continue
            ps = mu.get("participants") or ()
            hc = next((p for p in ps if p.get("alignment") == "home"), None)
            ac = next((p for p in ps if p.get("alignment") == "away"), None)
            if not hc or not ac:
                continue
            home = str(hc.get("name") or "").strip()
            away = str(ac.get("name") or "").strip()
            lg_full = str(((mu.get("league") or {}).get("name")) or "")
            parts = lg_full.split(" - ", 1)
            lid, lg_name = strict_resolve_league(
                nth(parts, 0, ""),
                nth(parts, 1, lg_full),
                home,
                away,
                clubs_by_lid,
            )
            if not lid:
                continue
            lines, h1, hd, h2 = [], None, None, None
            for mk in mk_map.get(mu.get("id"), ()):
                prs = mk.get("prices") or ()
                if mk.get("type") == "total":
                    ov = next((x for x in prs if x.get("designation") == "over"), None)
                    un = next((x for x in prs if x.get("designation") == "under"), None)
                    if ov and un and ov.get("points") is not None:
                        l_str = valid_goal_line(ov.get("points"))
                        od = am_to_dec(ov.get("price"))
                        ud = am_to_dec(un.get("price"))
                        if l_str and od and ud:
                            lines.append({"line": l_str, "over": od, "under": ud, "book": "Pinnacle"})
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
                out.append(
                    {
                        "id": f"PIN-{mu.get('id')}",
                        "leagueId": lid,
                        "league": lg_name,
                        "home": home,
                        "away": away,
                        "kickoff": mu.get("startTime") or "",
                        "book": "Pinnacle" if lines else "Schedule Only",
                        "hadHome": h1,
                        "hadDraw": hd,
                        "hadAway": h2,
                        "lines": lines,
                    }
                )
    except Exception as exc:
        print(f"Pinnacle note: {exc}")

    if ODDS_API_KEY:
        for row in LEAGUE_RULES:
            lid, lg_name, _, _, _, _, okey, _ = row
            if not okey:
                continue
            try:
                evs = fetch_json(
                    f"https://api.the-odds-api.com/v4/sports/{okey}/odds/"
                    f"?apiKey={ODDS_API_KEY}&regions=eu&markets=totals&oddsFormat=decimal",
                    timeout=8,
                )
                for ev in (evs or ()):
                    home = str(ev.get("home_team") or "").strip()
                    away = str(ev.get("away_team") or "").strip()
                    if is_fake_or_esports(home, away, lg_name):
                        continue
                    bms = ev.get("bookmakers") or ()
                    bm = next((b for b in bms if b.get("key") == "pinnacle"), nth(bms, 0))
                    if not bm:
                        continue
                    lines = []
                    for mk in (bm.get("markets") or ()):
                        if mk.get("key") == "totals":
                            outs = mk.get("outcomes") or ()
                            ov = next((o for o in outs if o.get("name") == "Over"), None)
                            un = next((o for o in outs if o.get("name") == "Under"), None)
                            if ov and un:
                                l_str = valid_goal_line(ov.get("point"))
                                od = float(ov.get("price") or 0)
                                ud = float(un.get("price") or 0)
                                if l_str and 1.20 <= od <= 6.80 and 1.20 <= ud <= 6.80:
                                    lines.append(
                                        {
                                            "line": l_str,
                                            "over": round(od, 3),
                                            "under": round(ud, 3),
                                            "book": bm.get("title") or "Pinnacle",
                                        }
                                    )
                    if lines:
                        out.append(
                            {
                                "id": f"OA-{ev.get('id')}",
                                "leagueId": lid,
                                "league": lg_name,
                                "home": home,
                                "away": away,
                                "kickoff": ev.get("commence_time") or "",
                                "book": bm.get("title") or "Pinnacle",
                                "hadHome": None,
                                "hadDraw": None,
                                "hadAway": None,
                                "lines": lines,
                            }
                        )
            except Exception as err:
                if "401" in str(err):
                    break
    return out


def fetch_kambi(clubs_by_lid):
    out = []
    for brand in ("ubca", "pafse"):
        try:
            data = fetch_json(
                f"https://eu-offering-api.kambicdn.com/offering/v2018/{brand}/"
                f"listView/football/all/all/all/matches.json?lang=en_GB&market=ZZ&useCombined=true",
                timeout=12,
            )
            for it in (data.get("events") or ()):
                ev = it.get("event") or {}
                path = ev.get("path") or ()
                if (
                    str(ev.get("state") or "").upper() == "STARTED"
                    or len(path) < 3
                    or str(nth(path, 0, {}).get("englishName") or "").lower() != "football"
                ):
                    continue
                country_nm = str(nth(path, 1, {}).get("englishName") or "")
                league_nm = " ".join(str(p.get("englishName") or "") for p in islice(path, 2, None))
                home = str(ev.get("homeName") or "").strip()
                away = str(ev.get("awayName") or "").strip()
                lid, lg_name = strict_resolve_league(country_nm, league_nm, home, away, clubs_by_lid)
                if not lid:
                    continue
                lines, h1, hd, h2 = [], None, None, None
                for bo in (it.get("betOffers") or ()):
                    bt = str((bo.get("betOfferType") or {}).get("englishName") or "").lower()
                    cr = str((bo.get("criterion") or {}).get("englishLabel") or "").lower().strip()
                    outs = bo.get("outcomes") or ()
                    if bt == "over/under" and cr in ("total goals", "total goals - regular time"):
                        oo, uo, l_str = None, None, None
                        for oc in outs:
                            lb = str(oc.get("englishLabel") or oc.get("label") or "").upper()
                            if oc.get("odds") and oc.get("line") is not None:
                                l_str = valid_goal_line(float(oc.get("line")) / 1000.0)
                                dec = round(float(oc.get("odds")) / 1000.0, 3)
                                if 1.20 <= dec <= 6.80:
                                    if lb.startswith("OVER"):
                                        oo = dec
                                    elif lb.startswith("UNDER"):
                                        uo = dec
                        if oo and uo and l_str:
                            lines.append({"line": l_str, "over": oo, "under": uo, "book": "Unibet"})
                    elif bt == "match" and cr in ("full time", "regular time", "1x2"):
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
                    out.append(
                        {
                            "id": f"KMB-{ev.get('id')}",
                            "leagueId": lid,
                            "league": lg_name,
                            "home": home,
                            "away": away,
                            "kickoff": ev.get("start") or "",
                            "book": "Unibet" if lines else "Schedule Only",
                            "hadHome": h1,
                            "hadDraw": hd,
                            "hadAway": h2,
                            "lines": lines,
                        }
                    )
            if len(out) >= 15:
                break
        except Exception as exc:
            print(f"Kambi note: {exc}")
    return out


def fetch_espn_exact_league(args):
    row, date_suffixes = args
    lid, lg_name, _, _, _, slug, _, _ = row
    out, st_out = [], {}
    if not slug:
        return out, st_out
    is_w = lid in WOMEN_LIDS
    try:
        st = fetch_json(f"https://site.api.espn.com/apis/v2/sports/soccer/{slug}/standings", timeout=8)
        for ch in (st.get("children") or (st,)):
            for ent in (((ch.get("standings") or {}).get("entries")) or ()):
                nm = ((ent.get("team") or {}).get("displayName") or "").strip()
                smap = {
                    s.get("name"): float(s.get("value") or 0)
                    for s in (ent.get("stats") or ())
                    if s.get("name")
                }
                gp = smap.get("gamesPlayed") or 0
                # v45.0 Imputation Standard: Require GP >= 4 on live standings
                if nm and gp >= 4:
                    avg = round(((smap.get("pointsFor") or 0) + (smap.get("pointsAgainst") or 0)) / gp, 3)
                    st_out[f"{lid}:{norm_team(nm, is_w)}"] = {
                        "raw": nm,
                        "lid": lid,
                        "gp": int(gp),
                        "avg": avg,
                    }
    except Exception:
        pass

    for q_sfx in date_suffixes:
        try:
            sb = fetch_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard{q_sfx}", timeout=8)
            for ev in (sb.get("events") or ()):
                comp = nth(ev.get("competitions") or (), 0, {})
                state = str(((comp.get("status") or {}).get("type") or {}).get("state") or "").lower()
                if state in ("in", "post"):
                    continue
                season_slug = str((ev.get("season") or {}).get("slug") or "")
                if BLOCKED_COMP_RE.search(season_slug):
                    continue
                cs = comp.get("competitors") or ()
                if len(cs) < 2:
                    continue
                hc = next((c for c in cs if c.get("homeAway") == "home"), nth(cs, 0, {}))
                ac = next((c for c in cs if c.get("homeAway") == "away"), nth(cs, 1, {}))
                home = ((hc.get("team") or {}).get("displayName") or "").strip()
                away = ((ac.get("team") or {}).get("displayName") or "").strip()
                if not home or not away or is_fake_or_esports(home, away, lg_name):
                    continue
                if is_w and not WOMEN_TAG_RE.search(home):
                    home = f"{home} Women"
                if is_w and not WOMEN_TAG_RE.search(away):
                    away = f"{away} Women"
                od = nth(comp.get("odds") or (), 0, {})
                tot = od.get("total") or {}
                ml = od.get("moneyline") or {}
                o_d = am_to_dec(((tot.get("over") or {}).get("close") or {}).get("odds") or od.get("overOdds"))
                u_d = am_to_dec(((tot.get("under") or {}).get("close") or {}).get("odds") or od.get("underOdds"))
                h1 = am_to_dec(((ml.get("home") or {}).get("close") or {}).get("odds") or (od.get("homeTeamOdds") or {}).get("moneyLine"))
                h2 = am_to_dec(((ml.get("away") or {}).get("close") or {}).get("odds") or (od.get("awayTeamOdds") or {}).get("moneyLine"))
                hd = am_to_dec(((ml.get("draw") or {}).get("close") or {}).get("odds") or od.get("drawOdds"))
                l_str = valid_goal_line(od.get("overUnder"))
                lines = [{"line": l_str, "over": o_d, "under": u_d, "book": "DraftKings"}] if (l_str and o_d and u_d) else []
                out.append(
                    {
                        "id": f"ESP-{ev.get('id')}",
                        "leagueId": lid,
                        "league": lg_name,
                        "home": home,
                        "away": away,
                        "kickoff": ev.get("date") or "",
                        "book": "DraftKings" if lines else "Schedule Only",
                        "hadHome": h1,
                        "hadDraw": hd,
                        "hadAway": h2,
                        "lines": lines,
                    }
                )
        except Exception:
            pass
    return out, st_out


def parse_ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def main():
    os.makedirs("data", exist_ok=True)
    clubs_by_lid = load_embedded_clubs()
    now_utc = datetime.now(timezone.utc)
    now_ts = now_utc.timestamp()

    # Single-date ESPN queries (avoids blocked hyphenated date ranges) across 72h window
    d1_ymd = (now_utc + timedelta(days=1)).strftime("%Y%m%d")
    d2_ymd = (now_utc + timedelta(days=2)).strftime("%Y%m%d")
    date_suffixes = ("", f"?dates={d1_ymd}", f"?dates={d2_ymd}")

    pin_fx = fetch_pinnacle(clubs_by_lid)
    kmb_fx = fetch_kambi(clubs_by_lid)
    esp_fx, live_st = [], {}

    with ThreadPoolExecutor(max_workers=12) as pool:
        for fx_l, st_l in pool.map(fetch_espn_exact_league, [(r, date_suffixes) for r in LEAGUE_RULES]):
            esp_fx.extend(fx_l)
            live_st.update(st_l)

    merged = []
    for batch in (pin_fx, kmb_fx, esp_fx):
        for cand in batch:
            c_ts = parse_ts(cand.get("kickoff"))
            if not c_ts or c_ts <= now_ts:
                continue
            lid = cand.get("leagueId")
            ig = lid in WOMEN_LIDS
            clean_l, seen_l = [], set()
            for ln in (cand.get("lines") or ()):
                ls = valid_goal_line(ln.get("line"))
                if ls and ls not in seen_l:
                    seen_l.add(ls)
                    ln["line"] = ls
                    clean_l.append(ln)
            clean_l.sort(key=lambda x: float(x["line"]))
            cand["lines"] = clean_l
            if not clean_l and cand.get("book") != "Schedule Only":
                cand["book"] = "Schedule Only"

            hit = next(
                (
                    ex
                    for ex in merged
                    if ex.get("leagueId") == lid
                    and parse_ts(ex.get("kickoff"))
                    and abs(parse_ts(ex.get("kickoff")) - c_ts) <= 43200
                    and team_sim(ex.get("home"), cand.get("home"), ig) >= 0.70
                    and team_sim(ex.get("away"), cand.get("away"), ig) >= 0.70
                ),
                None,
            )
            if not hit:
                merged.append(cand)
            else:
                lmap = {ln["line"]: ln for ln in (hit.get("lines") or ())}
                for ln in clean_l:
                    existing = lmap.get(ln["line"])
                    if not existing or "pinnacle" in str(ln.get("book") or "").lower():
                        lmap[ln["line"]] = ln
                sorted_l = sorted(lmap.values(), key=lambda x: float(x["line"]))
                hit["lines"] = sorted_l

                cand_is_pin = "pinnacle" in str(cand.get("book") or "").lower()
                if cand_is_pin and cand.get("hadHome"):
                    hit["hadHome"] = cand.get("hadHome")
                    hit["hadDraw"] = cand.get("hadDraw")
                    hit["hadAway"] = cand.get("hadAway")
                elif not hit.get("hadHome") and cand.get("hadHome"):
                    hit["hadHome"] = cand.get("hadHome")
                    hit["hadDraw"] = cand.get("hadDraw")
                    hit["hadAway"] = cand.get("hadAway")

                if cand_is_pin and clean_l:
                    hit["book"] = "Pinnacle"
                elif hit.get("book") == "Schedule Only" and sorted_l:
                    hit["book"] = cand.get("book")

    merged.sort(key=lambda x: parse_ts(x.get("kickoff")) or 9e15)
    payload = {
        "version": ENGINE_VERSION,
        "updatedAt": now_utc.isoformat(),
        "count": len(merged),
        "liveStandings": live_st,
        "matches": merged,
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print(f"v45.0 saved {len(merged)} unified verified matches ({len(clubs_by_lid)} leagues parsed)")


if __name__ == "__main__":
    main()
