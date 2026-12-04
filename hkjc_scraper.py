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

# Expanded 52-League Global ESPN Pool (Standings GF/GA + Scoreboard Kickoffs & Consensus Totals)
ESPN_LEAGUES = [
    "eng.1", "eng.2", "eng.3", "eng.4", "eng.fa", "eng.league_cup",
    "esp.1", "esp.2", "esp.copa_del_rey",
    "ger.1", "ger.2", "ger.dfb_pokal",
    "ita.1", "ita.2", "ita.coppa_italia",
    "fra.1", "fra.2", "fra.coupe_de_france",
    "ned.1", "ned.2", "por.1", "bel.1", "sco.1", "tur.1", "rus.1",
    "aut.1", "sui.1", "den.1", "nor.1", "swe.1", "gre.1", "pol.1", "cze.1", "rou.1", "cro.1",
    "jpn.1", "kor.1", "aus.1", "chn.1", "tha.1", "idn.1", "ksa.1", "qat.1", "uae.1",
    "usa.1", "mex.1", "bra.1", "arg.1", "col.1", "chi.1",
    "uefa.champions", "uefa.europa", "uefa.europa.conf", "uefa.wchampions", "fifa.friendly", "fifa.friendly.w"
]

CLUB_ALIASES = {
    "man utd": "manchester united",
    "man united": "manchester united",
    "man city": "manchester city",
    "nottm forest": "nottingham forest",
    "sheff utd": "sheffield united",
    "sheff wed": "sheffield wednesday",
    "wolves": "wolverhampton",
    "spurs": "tottenham",
    "psg": "paris saint germain",
    "paris sg": "paris saint germain",
    "m gladbach": "monchengladbach",
    "bayer leverkusen": "leverkusen",
    "atletico": "atletico madrid",
    "ath bilbao": "athletic bilbao",
    "inter": "internazionale milan",
    "inter milan": "internazionale milan",
    "qpr": "queens park rangers",
    "al qadsiah": "al qadisiya",
    "al qadisiyah": "al qadisiya",
    "al shahaniya": "al shahania",
    "krylya sovetov": "krylia sovetov",
}

NOISE_TOKENS = {
    "fc", "sc", "cf", "afc", "ac", "as", "fk", "sk", "bk", "ik", "cd", "ud", "sd",
    "rc", "rcd", "osc", "aj", "us", "ss", "ssc", "sv", "tsv", "fsv", "vfb", "vfl",
    "sg", "spvgg", "vvv", "rkc", "pec", "nec", "arminia", "borussia", "dynamo",
    "real", "club", "deportivo", "sporting", "olympique", "stade", "de", "la", "el", "al"
}

HKJC_LEAGUE_HINTS = [
    ("eng premier", "soccer_epl"),
    ("eng championship", "soccer_efl_champ"),
    ("eng league 1", "soccer_england_league1"),
    ("eng league 2", "soccer_england_league2"),
    ("eng fa", "soccer_fa_cup"),
    ("eng league cup", "soccer_england_efl_cup"),
    ("spanish division 1", "soccer_spain_la_liga"),
    ("spanish division 2", "soccer_spain_segunda_division"),
    ("german division 1", "soccer_germany_bundesliga"),
    ("german division 2", "soccer_germany_bundesliga2"),
    ("italian division 1", "soccer_italy_serie_a"),
    ("italian division 2", "soccer_italy_serie_b"),
    ("french division 1", "soccer_france_ligue_one"),
    ("french division 2", "soccer_france_ligue_two"),
    ("dutch division 1", "soccer_netherlands_eredivisie"),
    ("dutch division 2", "soccer_netherlands_eerste_divisie"),
    ("portuguese", "soccer_portugal_primeira_liga"),
    ("belgian", "soccer_belgium_first_div"),
    ("scottish premier", "soccer_spl"),
    ("turkish", "soccer_turkey_super_league"),
    ("greek", "soccer_greece_super_league"),
    ("austrian", "soccer_austria_bundesliga"),
    ("swiss", "soccer_switzerland_superleague"),
    ("danish", "soccer_denmark_superliga"),
    ("norwegian", "soccer_norway_eliteserien"),
    ("swedish", "soccer_sweden_allsvenskan"),
    ("polish", "soccer_poland_ekstraklasa"),
    ("russian", "soccer_russia_premier_league"),
    ("japanese division 1", "soccer_japan_j_league"),
    ("korean", "soccer_korea_kleague1"),
    ("australian", "soccer_australia_aleague"),
    ("saudi", "soccer_saudi_arabia_pro_league"),
    ("us major", "soccer_usa_mls"),
    ("mexican", "soccer_mexico_ligamx"),
    ("brazilian", "soccer_brazil_campeonato"),
    ("argentine", "soccer_argentina_primera_division"),
    ("champions league", "soccer_uefa_champs_league"),
    ("europa league", "soccer_uefa_europa_league"),
    ("conference league", "soccer_uefa_europa_conference_league"),
]


def clean_float(val):
    if val is None:
        return None
    try:
        s = re.sub(r"[^\d.]", "", str(val).strip())
        if not s:
            return None
        f = float(s)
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
                p0, p1 = float(parts[0]), float(parts[1])
                fmt = lambda x: f"{x:.1f}" if abs(x * 2 - round(x * 2)) < 0.01 else f"{x:g}"
                return f"{fmt(p0)}/{fmt(p1)}"
            except Exception:
                return s
    try:
        v = float(s)
        rem = round((v - int(v)) * 100)
        if rem in (25, 75):
            return f"{v - 0.25:.1f}/{v + 0.25:.1f}"
        return f"{v:.1f}"
    except Exception:
        return s


def normalize_kickoff(raw):
    s = str(raw or "").strip()
    if not s:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", s):
        s = s.replace(" ", "T", 1)
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$", s):
        s = s + "+08:00"
    m_dmy = re.match(r"^(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2})", s)
    if m_dmy:
        dd, mm, yyyy, hh, mi = m_dmy.groups()
        return f"{yyyy}-{mm}-{dd}T{hh}:{mi}:00+08:00"
    return s


def parse_iso_ts(s):
    if not s:
        return None
    try:
        norm = normalize_kickoff(s).replace("Z", "+00:00")
        return datetime.fromisoformat(norm).timestamp()
    except Exception:
        return None


def norm_team_tokens(name):
    s = str(name or "").lower()
    s = re.sub(r"\((w|women|youth|reserves)\)", r" \1 ", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\b(qadisiyah|qadsiah|qadisiya)\b", "qadisiya", s)
    s = re.sub(r"\b(shahaniya|shahania)\b", "shahania", s)
    s = re.sub(r"\b(krylya|krylia)\b", "krylia", s)
    s = re.sub(r"\s+", " ", s).strip()
    for k, v in CLUB_ALIASES.items():
        if s == k or s.startswith(k + " ") or s.endswith(" " + k):
            s = s.replace(k, v)
    words = [w for w in s.split() if w not in ("women", "w", "u19", "u20", "u21", "u23")]
    core = [w for w in words if w not in NOISE_TOKENS and len(w) >= 2]
    return core if core else words


def has_tag(name, pattern):
    return bool(re.search(pattern, str(name or "").lower()))


def team_sim(a, b, context_a="", context_b=""):
    wa = has_tag(a, r"\bwomen\b|\(w\)") or has_tag(context_a, r"\bwomen\b")
    wb = has_tag(b, r"\bwomen\b|\(w\)") or has_tag(context_b, r"\bwomen\b")
    if wa != wb:
        return 0.0
    ua = re.findall(r"\bu(19|20|21|23)\b", (str(a) + " " + str(context_a)).lower())
    ub = re.findall(r"\bu(19|20|21|23)\b", (str(b) + " " + str(context_b)).lower())
    if bool(ua) != bool(ub) or (ua and ub and ua[0] != ub[0]):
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
        if min_cov >= 1.0 and len(min(ta, tb, key=len)[0]) >= 4:
            return 0.90
        return 0.55 * min_cov + 0.45 * max_cov
    if (sa in sb or sb in sa) and min(len(sa), len(sb)) >= 5:
        return 0.86
    return 0.0


def match_pair_ok(m_home, m_away, m_lg, m_ts, c_home, c_away, c_lg, c_ts):
    if m_ts and c_ts:
        diff = abs(m_ts - c_ts)
        if diff > 36000:
            return False, 0.0
        tight_time = diff <= 7200
    else:
        tight_time = False

    d_h = team_sim(m_home, c_home, m_lg, c_lg)
    d_a = team_sim(m_away, c_away, m_lg, c_lg)
    s_h = team_sim(m_home, c_away, m_lg, c_lg)
    s_a = team_sim(m_away, c_home, m_lg, c_lg)

    best_min = max(min(d_h, d_a), min(s_h, s_a))
    best_sum = max(d_h + d_a, s_h + s_a)
    if best_min >= 0.72:
        return True, best_sum
    if tight_time and best_sum >= 1.42 and best_min >= 0.50:
        return True, best_sum
    return False, 0.0


def fetch_json_url(url, timeout=9):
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
            key = " ".join(norm_team_tokens(t_name))
            if key:
                ratings_local[key] = {
                    "raw": t_name,
                    "gf": (gp * (gf / gp) + 6.0 * lg_avg) / (gp + 6.0),
                    "ga": (gp * (ga / gp) + 6.0 * lg_avg) / (gp + 6.0),
                    "lgAvg": lg_avg,
                }
    except Exception:
        pass

    try:
        sb = fetch_json_url(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{lg}/scoreboard?dates={date_range}", timeout=8)
        lg_name = ((sb.get("leagues") or [{}])[0] or {}).get("name") or lg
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
                "league": lg_name,
                "kickoff": ev.get("date") or "",
                "espnQuote": {
                    "book": "ESPN Global Consensus",
                    "line": float(ou_line),
                    "over": o_dec,
                    "under": u_dec,
                    "tier": 2,
                    "weight": 0.45
                } if (ou_line and o_dec and u_dec) else None
            })
    except Exception:
        pass

    return ratings_local, fixtures_local


def fetch_espn_parallel():
    now_utc = datetime.now(timezone.utc)
    d_start = now_utc.strftime("%Y%m%d")
    d_end = (now_utc + timedelta(days=7)).strftime("%Y%m%d")
    date_range = f"{d_start}-{d_end}"

    team_ratings, free_fixtures = {}, []
    with ThreadPoolExecutor(max_workers=14) as pool:
        for r_loc, f_loc in pool.map(fetch_single_espn_league, [(lg, date_range) for lg in ESPN_LEAGUES]):
            team_ratings.update(r_loc)
            free_fixtures.extend(f_loc)
    return team_ratings, free_fixtures


def fetch_sharp_consensus_pool(prev_cache, hkjc_matches):
    api_key = os.environ.get("ODDS_API_KEY", "").strip()
    now_ts = datetime.now(timezone.utc).timestamp()
    if prev_cache and (now_ts - prev_cache.get("ts", 0) < 1500) and prev_cache.get("games"):
        return prev_cache
    if not api_key:
        return prev_cache or {"ts": 0, "games": []}

    board_leagues = " | ".join(str(m.get("league") or "").lower() for m in hkjc_matches)
    board_blob = " ".join(f"{m.get('league','')} {m.get('home','')} {m.get('away','')}" for m in hkjc_matches).lower()

    target_keys = set()
    for hk_sub, oa_key in HKJC_LEAGUE_HINTS:
        if hk_sub in board_leagues:
            target_keys.add(oa_key)

    sharp_weights = {
        "pinnacle": 1.0,
        "betfair_ex_eu": 0.82,
        "betfair_ex_uk": 0.82,
        "matchbook": 0.76,
        "smarkets": 0.70,
        "marathonbet": 0.52,
        "coolbet": 0.48,
        "betsson": 0.44,
        "nordicbet": 0.42,
        "unibet_eu": 0.40,
        "williamhill": 0.38,
        "betvictor": 0.38,
        "onexbet": 0.36,
    }
    tier1_keys = {"pinnacle", "betfair_ex_eu", "betfair_ex_uk", "matchbook", "smarkets"}
    games_out = []

    try:
        sports = fetch_json_url(f"https://api.the-odds-api.com/v4/sports/?apiKey={api_key}")
        active = [s for s in sports if s.get("group") == "Soccer" and s.get("active") and not s.get("has_outrights")]

        def rank_sport(s):
            k = s["key"]
            if k in target_keys:
                return (0, k)
            words = [w for w in re.split(r"\W+", s.get("title", "").lower()) if len(w) >= 4]
            if any(w in board_blob for w in words):
                return (1, k)
            return (2, k)

        active.sort(key=rank_sport)

        for sp in active[:24]:
            try:
                # Requesting regions=eu,uk without restricting bookmakers returns ALL EU+UK books at the exact same credit cost
                url = (
                    f"https://api.the-odds-api.com/v4/sports/{sp['key']}/odds/"
                    f"?apiKey={api_key}&regions=eu,uk&markets=totals"
                )
                for g in fetch_json_url(url, timeout=10):
                    ko_ts = parse_iso_ts(g.get("commence_time"))
                    quotes = []
                    for bk in (g.get("bookmakers") or []):
                        bkey = bk.get("key", "")
                        upd_ts = parse_iso_ts(bk.get("last_update"))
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
                                "tier": 1 if bkey in tier1_keys else 2,
                                "weight": sharp_weights.get(bkey, 0.30)
                            })
                    if quotes:
                        quotes.sort(key=lambda q: (-q["weight"], q["tier"]))
                        games_out.append({
                            "home": g.get("home_team"),
                            "away": g.get("away_team"),
                            "league": sp.get("title", ""),
                            "kickoff": g.get("commence_time"),
                            "quotes": quotes[:6]
                        })
            except Exception:
                continue
        return {"ts": now_ts, "games": games_out}
    except Exception as e:
        print(f"Sharp API note: {e}")
        return prev_cache or {"ts": 0, "games": []}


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
    for k in ("name_en", "nameEn", "shortName_en", "shortNameEn", "enName", "displayName", "name"):
        v = obj.get(k)
        if v and str(v).strip():
            return str(v).strip()
    return ""


def collect_comb_tokens(c):
    tokens = set()
    if not isinstance(c, dict):
        return tokens
    for k in ("str", "sel", "combId", "combinationId", "code", "type", "name_en", "nameEn", "name_ch", "nameCh"):
        v = c.get(k)
        if v is not None and str(v).strip():
            tokens.add(str(v).strip().upper())
    for s in (c.get("selections") or []):
        if isinstance(s, dict):
            for k in ("str", "sel", "selId", "code", "name_en", "nameEn", "name_ch", "nameCh"):
                v = s.get(k)
                if v is not None and str(v).strip():
                    tokens.add(str(v).strip().upper())
    return tokens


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
    parsed_count = 0

    over_tokens = {"H", "HIGH", "OVER", "O", "00", "HI", "大", "101"}
    under_tokens = {"L", "LOW", "UNDER", "U", "01", "LO", "細", "102"}

    for m in candidates:
        mid = str(m.get("id") or m.get("frontEndId") or m.get("matchId") or "").strip()
        if not mid:
            continue
        status = str(m.get("status") or "").upper()
        if status in ("CLOSED", "COMPLETED", "CANCELLED", "ABANDONED", "POSTPONED", "INPLAY", "STARTED"):
            continue

        home = extract_en_name(m.get("homeTeam") or m.get("homeTeamName"))
        away = extract_en_name(m.get("awayTeam") or m.get("awayTeamName"))
        league = extract_en_name(m.get("tournament") or m.get("league")) or "Football"
        if not home or not away:
            continue

        code = str(m.get("frontEndId") or m.get("matchDay") or mid).strip()
        raw_ko = m.get("kickOffTime") or m.get("matchTime") or m.get("startTime") or m.get("matchDate") or ""
        kickoff = normalize_kickoff(raw_ko)

        rec = store.get(mid, {
            "id": mid,
            "code": code,
            "league": league,
            "home": home,
            "away": away,
            "kickoff": kickoff,
            "lines": [],
            "hadHome": None,
            "hadDraw": None,
            "hadAway": None
        })
        if kickoff and (not rec.get("kickoff") or "T" in kickoff):
            rec["kickoff"] = kickoff
        if code and code != mid:
            rec["code"] = code
        if league and league != "Football":
            rec["league"] = league

        line_map = {ln["line"]: ln for ln in rec["lines"]}
        pools = m.get("foPools") or m.get("pools") or m.get("oddsPools") or []

        for pool in pools:
            if not isinstance(pool, dict) or not is_open_status(pool):
                continue
            ptype = str(pool.get("oddsType") or pool.get("poolType") or pool.get("type") or "").upper()

            if ptype in ("HIL", "HILO"):
                for ln in (pool.get("lines") or []):
                    if not isinstance(ln, dict) or not is_open_status(ln):
                        continue
                    raw_cond = ln.get("condition") or ln.get("line") or ln.get("mainLine") or ln.get("hiloLine") or ""
                    cond = normalize_line_str(raw_cond)
                    if not cond:
                        continue

                    combos = [c for c in (ln.get("combinations") or ln.get("selections") or ln.get("odds") or []) if isinstance(c, dict) and is_open_status(c)]
                    o_hi, o_lo = None, None

                    for c in combos:
                        odd = clean_float(c.get("currentOdds") or c.get("odds") or c.get("val") or c.get("rate"))
                        if not odd:
                            continue
                        toks = collect_comb_tokens(c)
                        if toks & over_tokens:
                            o_hi = odd
                        elif toks & under_tokens:
                            o_lo = odd

                    # Positional 2-way fallback: on HKJC HiLo, combination 0 is High (Over) and combination 1 is Low (Under)
                    if not (o_hi and o_lo) and len(combos) == 2:
                        odd0 = clean_float(combos[0].get("currentOdds") or combos[0].get("odds") or combos[0].get("val"))
                        odd1 = clean_float(combos[1].get("currentOdds") or combos[1].get("odds") or combos[1].get("val"))
                        if odd0 and odd1:
                            o_hi, o_lo = odd0, odd1

                    if o_hi and o_lo:
                        is_main = bool(ln.get("main") or ln.get("isMain") or str(ln.get("lineId") or "") == "1")
                        line_map[cond] = {
                            "line": cond,
                            "over": o_hi,
                            "under": o_lo,
                            "high": o_hi,
                            "low": o_lo,
                            "oddsHigh": o_hi,
                            "oddsLow": o_lo,
                            "isMain": is_main
                        }

            elif ptype == "HAD":
                for ln in (pool.get("lines") or []):
                    if not isinstance(ln, dict) or not is_open_status(ln):
                        continue
                    combos = [c for c in (ln.get("combinations") or ln.get("selections") or []) if isinstance(c, dict) and is_open_status(c)]
                    for c in combos:
                        odd = clean_float(c.get("currentOdds") or c.get("odds") or c.get("val"))
                        if not odd:
                            continue
                        toks = collect_comb_tokens(c)
                        if toks & {"H", "HOME", "00", "主"}:
                            rec["hadHome"] = odd
                        elif toks & {"D", "DRAW", "01", "和"}:
                            rec["hadDraw"] = odd
                        elif toks & {"A", "AWAY", "02", "客"}:
                            rec["hadAway"] = odd
                    if not (rec["hadHome"] and rec["hadDraw"] and rec["hadAway"]) and len(combos) == 3:
                        o0 = clean_float(combos[0].get("currentOdds") or combos[0].get("odds"))
                        o1 = clean_float(combos[1].get("currentOdds") or combos[1].get("odds"))
                        o2 = clean_float(combos[2].get("currentOdds") or combos[2].get("odds"))
                        if o0 and o1 and o2:
                            rec["hadHome"], rec["hadDraw"], rec["hadAway"] = o0, o1, o2

        rec["lines"] = list(line_map.values())
        store[mid] = rec
        parsed_count += 1

    return parsed_count


def mutate_pagination_vars(node, start_idx, end_idx, start_date=None, end_date=None):
    changed = False
    if isinstance(node, dict):
        if "startIndex" in node and "endIndex" in node:
            node["startIndex"] = start_idx
            node["endIndex"] = end_idx
            changed = True
        elif "offset" in node and "limit" in node:
            node["offset"] = start_idx - 1
            node["limit"] = end_idx - start_idx + 1
            changed = True
        if start_date is not None and "startDate" in node:
            node["startDate"] = start_date
            changed = True
        if end_date is not None and "endDate" in node:
            node["endDate"] = end_date
            changed = True
        if "featuredMatchesOnly" in node:
            node["featuredMatchesOnly"] = False
        for v in node.values():
            if mutate_pagination_vars(v, start_idx, end_idx, start_date, end_date):
                changed = True
    elif isinstance(node, list):
        for item in node:
            if mutate_pagination_vars(item, start_idx, end_idx, start_date, end_date):
                changed = True
    return changed


async def run_browser_pass(pw, engine_name="chromium"):
    store = {}
    match_gql_templates = []
    seen_post_sigs = set()

    launcher = getattr(pw, engine_name)
    args = ["--no-sandbox", "--disable-blink-features=AutomationControlled"] if engine_name == "chromium" else []
    browser = await launcher.launch(headless=True, args=args)
    context = await browser.new_context(
        locale="en-US",
        timezone_id="Asia/Hong_Kong",
        viewport={"width": 1440, "height": 2600},
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    )
    page = await context.new_page()

    async def on_response(res):
        if "graphql" in res.url.lower() and res.request.method == "POST":
            try:
                data = await res.json()
                cnt = parse_hkjc_graphql(data, store)
                if cnt > 0 and res.request.post_data:
                    sig = res.request.post_data[:180]
                    if sig not in seen_post_sigs:
                        seen_post_sigs.add(sig)
                        raw_h = await res.request.all_headers()
                        safe_h = {k: v for k, v in raw_h.items() if k.lower() not in ("content-length", "host", "connection", "cookie")}
                        match_gql_templates.append({
                            "url": res.url,
                            "headers": safe_h,
                            "post_data": res.request.post_data
                        })
            except Exception:
                pass

    page.on("response", on_response)

    for url in HKJC_URLS:
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=55000)
            await page.wait_for_timeout(4500)

            # Smooth incremental scroll + click any "All" / "More" / pagination controls so lazy batches fire
            for step in range(28):
                await page.evaluate("""(stepIdx) => {
                    window.scrollBy(0, 550);
                    document.querySelectorAll('div, main, section').forEach(el => {
                        if (el.scrollHeight > el.clientHeight + 60) {
                            el.scrollTop += 550;
                        }
                    });
                    if (stepIdx % 6 === 0) {
                        document.querySelectorAll('button, a, div[role="button"], span').forEach(btn => {
                            const txt = (btn.innerText || '').trim().toLowerCase();
                            if (txt === 'more' || txt === 'show more' || txt === 'load more' || txt === 'next' || txt === 'all') {
                                try { btn.click(); } catch (e) {}
                            }
                        });
                    }
                }""", step)
                await page.wait_for_timeout(260)
        except Exception as e:
            print(f"[{engine_name}] nav warning ({url}): {e}")

    now_hkt = datetime.now(timezone(timedelta(hours=8)))
    d_now = now_hkt.strftime("%Y-%m-%d")
    d_end8 = (now_hkt + timedelta(days=8)).strftime("%Y-%m-%d")

    print(f"[{engine_name}] Initial scroll captured {len(store)} matches & {len(match_gql_templates)} match-bearing GraphQL templates.")

    # Replay ONLY verified match-bearing GraphQL templates across full 700-match pagination + 8-day window
    for tmpl in match_gql_templates:
        try:
            # Pass A: Paginate with None dates (unrestricted full coupon) and wide 8-day dates
            for date_pair in ((None, None), (d_now, d_end8)):
                s_dt, e_dt = date_pair
                for start_idx in range(1, 651, 50):
                    body = json.loads(tmpl["post_data"])
                    vars_obj = body.get("variables")
                    if not isinstance(vars_obj, dict):
                        break
                    changed = mutate_pagination_vars(vars_obj, start_idx, start_idx + 49, s_dt, e_dt)
                    if not changed and start_idx > 1:
                        break

                    resp = await page.evaluate("""async ({url, headers, payload}) => {
                        try {
                            const r = await fetch(url, {
                                method: 'POST',
                                headers: Object.assign({'content-type': 'application/json'}, headers),
                                body: JSON.stringify(payload)
                            });
                            return await r.json();
                        } catch (e) {
                            return null;
                        }
                    }""", {"url": tmpl["url"], "headers": tmpl["headers"], "payload": body})

                    if not resp:
                        break
                    added = parse_hkjc_graphql(resp, store)
                    await page.wait_for_timeout(120)
                    if added == 0 and start_idx > 101:
                        break

            # Pass B: Day-by-day sweep across Today through Today+7 if startDate exists in variables
            base_body = json.loads(tmpl["post_data"])
            if "startDate" in json.dumps(base_body.get("variables") or {}):
                for d_off in range(0, 8):
                    day_s = (now_hkt + timedelta(days=d_off)).strftime("%Y-%m-%d")
                    for start_idx in (1, 101, 201):
                        body = json.loads(tmpl["post_data"])
                        mutate_pagination_vars(body.get("variables"), start_idx, start_idx + 99, day_s, day_s)
                        resp = await page.evaluate("""async ({url, headers, payload}) => {
                            try {
                                const r = await fetch(url, {
                                    method: 'POST',
                                    headers: Object.assign({'content-type': 'application/json'}, headers),
                                    body: JSON.stringify(payload)
                                });
                                return await r.json();
                            } catch (e) { return null; }
                        }""", {"url": tmpl["url"], "headers": tmpl["headers"], "payload": body})
                        if not resp:
                            break
                        added = parse_hkjc_graphql(resp, store)
                        await page.wait_for_timeout(100)
                        if added == 0:
                            break
        except Exception as e:
            print(f"Replay note: {e}")

    await browser.close()
    return store


async def scrape_hkjc_resilient():
    async with async_playwright() as pw:
        store = await run_browser_pass(pw, "chromium")
        hilo_cnt = sum(1 for r in store.values() if r["lines"])
        if hilo_cnt < 5:
            print("Chromium captured <5 HiLo matches; engaging Firefox failover...")
            ff_store = await run_browser_pass(pw, "firefox")
            for k, v in ff_store.items():
                if k not in store or (v["lines"] and not store[k]["lines"]):
                    store[k] = v

    valid = []
    now_ts = datetime.now(timezone.utc).timestamp()

    for rec in store.values():
        ko_ts = parse_iso_ts(rec.get("kickoff"))
        if ko_ts and ko_ts < now_ts - 120:
            continue

        # Keep ALL listed HKJC upcoming matches (both open HiLo matches and early HAD-open coupon matches)
        has_hilo = len(rec["lines"]) > 0
        has_had = bool(rec.get("hadHome") and rec.get("hadAway"))
        if not has_hilo and not has_had:
            continue

        if has_hilo:
            rec["lines"].sort(key=lambda x: (
                not x.get("isMain"),
                abs(float(str(x["line"]).split("/")[0]) - 2.5) if re.match(r"^\d", str(x["line"])) else 9
            ))
            main = rec["lines"][0]
            rec["line"] = main["line"]
            rec["oddsHigh"] = main["over"]
            rec["oddsLow"] = main["under"]
            rec["hasHilo"] = True
        else:
            rec["line"] = "Pending"
            rec["oddsHigh"] = None
            rec["oddsLow"] = None
            rec["hasHilo"] = False

        valid.append(rec)

    return valid


def lookup_team_rating(name, lg_context, ratings):
    key = " ".join(norm_team_tokens(name))
    if key in ratings:
        return ratings[key]
    best, best_sc = None, 0.0
    for r in ratings.values():
        sc = team_sim(name, r["raw"], lg_context, "")
        if sc >= 0.76 and sc > best_sc:
            best, best_sc = r, sc
    return best


def update_clv_ledger(old_matches, current_ids, prior_ledger):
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
    return ledger[:60]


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
    hilo_open_count = sum(1 for m in matches if m.get("hasHilo"))
    if hilo_open_count == 0:
        print("Warning: 0 HiLo matches scraped; keeping prior JSON intact.")
        return

    ratings, espn_fixtures = fetch_espn_parallel()
    sharp_cache = fetch_sharp_consensus_pool(prev_sharp_cache, matches)
    sharp_games = sharp_cache.get("games") or []
    now_iso = datetime.now(timezone.utc).isoformat()

    sharp_paired_cnt = 0
    for m in matches:
        prev = old_matches.get(str(m["id"]))
        if m.get("hasHilo"):
            m["openLine"] = (prev.get("openLine") if prev and prev.get("openHigh") else None) or m["line"]
            m["openHigh"] = (prev.get("openHigh") if prev and prev.get("openHigh") else None) or m["oddsHigh"]
            m["openLow"] = (prev.get("openLow") if prev and prev.get("openLow") else None) or m["oddsLow"]
        else:
            m["openLine"], m["openHigh"], m["openLow"] = None, None, None

        m["updatedAt"] = now_iso
        m_ts = parse_iso_ts(m.get("kickoff"))

        # 1. Empirical Bayes Attack x Defense Expected Goals
        rh = lookup_team_rating(m["home"], m["league"], ratings)
        ra = lookup_team_rating(m["away"], m["league"], ratings)
        if rh and ra:
            lg_avg = 0.5 * (rh["lgAvg"] + ra["lgAvg"])
            lam_h = 1.07 * (rh["gf"] * ra["ga"]) / max(0.6, lg_avg)
            lam_a = 0.93 * (ra["gf"] * rh["ga"]) / max(0.6, lg_avg)
            m["formGoals"] = round(max(1.15, min(4.85, lam_h + lam_a)), 3)

        # 2. ESPN Scoreboard Kickoff Backfill & Global Consensus Quote
        quotes = []
        best_ef, best_ef_sc = None, 0.0
        for ef in espn_fixtures:
            e_ts = parse_iso_ts(ef.get("kickoff"))
            ok, sc = match_pair_ok(m["home"], m["away"], m["league"], m_ts, ef["home"], ef["away"], ef.get("league", ""), e_ts)
            if ok and sc > best_ef_sc:
                best_ef, best_ef_sc = ef, sc
        if best_ef:
            if not m.get("kickoff") and best_ef.get("kickoff"):
                m["kickoff"] = best_ef["kickoff"]
                m_ts = parse_iso_ts(m["kickoff"])
            if best_ef.get("espnQuote"):
                quotes.append(best_ef["espnQuote"])

        # 3. Multi-Bookmaker EU/UK Sharp Consensus (Pinnacle, Betfair Ex, Matchbook, EU Books)
        best_sg, best_sg_sc = None, 0.0
        for sg in sharp_games:
            s_ts = parse_iso_ts(sg.get("kickoff"))
            ok, sc = match_pair_ok(m["home"], m["away"], m["league"], m_ts, sg["home"], sg["away"], sg.get("league", ""), s_ts)
            if ok and sc > best_sg_sc:
                best_sg, best_sg_sc = sg, sc
        if best_sg:
            quotes = best_sg["quotes"] + quotes

        if quotes:
            sharp_paired_cnt += 1
        m["sharpQuotes"] = quotes
        m["pinnacle"] = quotes[0] if quotes else None

    clv_ledger = update_clv_ledger(old_matches, {str(m["id"]) for m in matches}, clv_ledger)
    matches.sort(key=lambda x: (parse_iso_ts(x.get("kickoff")) or 9999999999, str(x.get("code") or "")))

    latest_ko = matches[-1].get("kickoff") if matches else "N/A"
    payload = {
        "version": "33.0-en",
        "updatedAt": now_iso,
        "count": len(matches),
        "hiloOpenCount": hilo_open_count,
        "latestKickoff": latest_ko,
        "clvLedger": clv_ledger,
        "_sharpCache": sharp_cache,
        "matches": matches
    }
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"v33.0 synced {len(matches)} total HKJC matches ({hilo_open_count} open HiLo) | Latest KO: {latest_ko} | Sharp paired: {sharp_paired_cnt} | Clubs rated: {len(ratings)}")


if __name__ == "__main__":
    asyncio.run(main())
