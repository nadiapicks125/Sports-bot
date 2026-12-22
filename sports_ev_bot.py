#!/usr/bin/env python3
"""
SHARP SPORTS BOT v5 - NBA, NFL, NHL (PAPER MODE)

Fair price = Pinnacle with the vig removed (power method). Every sportsbook
line AND every Kalshi contract is compared to it.

NEW in v4
  * Kalshi spreads, totals and team totals (not just winners). Kalshi lists
    many alternate lines; the bot prices each one from the sharp main line
    with a points model, and asks for extra edge on those.
  * Confirmation: an edge must show on 2 checks in a row before you're alerted
    (filters stale-data blips). Inside 45 min of start it alerts right away.
  * Burst mode: when a new edge appears or the sharp line jumps, the next
    check comes in 3 minutes instead of waiting.
  * Auto-grading + DAILY RECAP push every morning: yesterday's W-L, paper
    profit, closing-line value, and your running totals.

Alert tiers: SOLID (under +200, 2%+), STEAL (+200 or longer, 5%+),
SHARP DOG (underdog the sharp line is moving toward), KALSHI.

a-Shell:
  python3 sports_ev_bot.py           # loop
  python3 sports_ev_bot.py --once    # one pass
  python3 sports_ev_bot.py --report  # full results report
  python3 sports_ev_bot.py --recap   # send the recap now
"""
import csv, json, os, re, sys, time, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta
from statistics import NormalDist

N = NormalDist()


def _read(name, default):
    env = os.environ.get(name.split(".")[0].upper().replace("ODDS_KEY", "ODDS_API_KEY"))
    if env:
        return env.strip()   # cloud: set as GitHub secrets
    try:
        with open(name) as f:
            return f.read().strip() or default
    except Exception:
        return default

ODDS_API_KEY = _read("odds_key.txt", "PASTE_KEY_HERE")
NTFY_TOPIC   = _read("ntfy_topic.txt", "PASTE_YOUR_TOPIC")

# ============================ SETTINGS ============================
# game   = full-game lines (cheap, whole slate in one call)
# period = 1st-half winner + team totals, per game near start
# props  = star player props, per game near start (the expensive part)
# Set "props": "" to turn props off for a sport and save credits.
SPORTS = {
    # Game lines only: full-game moneyline, spread and total on Kalshi.
    "basketball_nba": {
        "game": "h2h,spreads,totals",
        "kalshi": {"h2h": "KXNBAGAME", "spread": "KXNBASPREAD", "total": "KXNBATOTAL"},
        "sigma": {"spread": 12.5, "total": 18.0},
        "model_ev": 0.05},   # alt lines priced by model: demand 5%
    "americanfootball_nfl": {
        "game": "h2h,spreads,totals",
        "kalshi": {"h2h": "KXNFLGAME", "spread": "KXNFLSPREAD", "total": "KXNFLTOTAL"},
        # No model for NFL: margins pile up on 3 and 7 -> exact lines only.
        "sigma": {},
        "model_ev": 0.06},
    "icehockey_nhl": {
        "game": "h2h,spreads,totals",
        "kalshi": {"h2h": "KXNHLGAME", "spread": "KXNHLSPREAD", "total": "KXNHLTOTAL"},
        "kalshi_periods": ("p1", "p2", "p3"),   # NHL period totals / puck lines
        "kalshi_prefix": "KXNHL",
        "sigma": {},          # hockey: exact lines only
        "model_ev": 0.05},
}

BOOKMAKERS = ("pinnacle,draftkings,fanduel,betmgm,williamhill_us,betrivers,"
              "bovada,betonlineag,betus,lowvig")
SHARP = "pinnacle"
ALERT_BOOKS = None    # e.g. ["draftkings","fanduel"] to limit sportsbook alerts
# KALSHI-ONLY MODE is ON by default (the legal option in CA). It alerts only on
# Kalshi, skips player props + 1st-half pulls, and uses far fewer API credits.
# To go back to all sportsbooks:   echo yes > all_books.txt
# To return to Kalshi-only:        rm all_books.txt
KALSHI_ONLY = not os.path.exists("all_books.txt")
MAX_REAL_EDGE = 0.12  # bigger "edges" are almost always bad data -> never alerted

# ---- Self-correction ("learning") ----
# Every alert belongs to a segment (e.g. "NBA KALSHI totals model"). Once a
# segment has LEARN_MIN measured bets, the bot checks whether the market moved
# WITH you or AGAINST you after you bought (closing-line value). Segments that
# keep losing to the close must show a bigger edge; clearly bad ones are paused.
LEARN_MIN     = 25      # measured bets before a segment is judged
LEARN_OFF_MIN = 50      # measured bets before a segment can be switched off
LEARN_OFF_AVG = -0.02   # switched off if avg CLV is worse than -2% after 50 bets

STAR_MIN_LINE = {
    "player_points": 18.5, "player_rebounds": 7.5, "player_assists": 5.5,
    "player_threes": 2.5, "player_points_rebounds_assists": 28.5,
    "player_pass_yds": 219.5, "player_rush_yds": 54.5,
    "player_reception_yds": 49.5, "player_receptions": 4.5}
STAR_PLAYERS = []     # always scan these players, e.g. ["Nikola Jokic"]

SOLID_MIN_EV     = 0.02
STEAL_MIN_ODDS   = 200
STEAL_MIN_EV     = 0.05
MAX_ODDS         = 1000
NO_SHARP_PENALTY = 0.01
SHARP_DOG_MOVE   = 0.03
KALSHI_MIN_EV    = 0.03   # Kalshi line that exactly matches a sharp line (3% beats fees)
KALSHI_FEE       = 0.07

# ---- 2-leg Kalshi Combos (parlays) ----
# ---- UNDERDOG MODE ("the dog guy") ----
# Only bet underdogs with value: moneyline dogs (fair win chance under 50%) and
# teams getting points on the spread / puck line. Totals and favorites are skipped.
DOG_ONLY        = True
DOG_MIN_P       = 0.15   # skip extreme longshots (under 15% to win): too swingy
LONGSHOT_P      = 0.30   # dogs under 30% get the LONGSHOT tag

COMBO_ON        = True
COMBO_LEGS      = 2
COMBO_MIN_EV    = 0.05   # only take a combo quote 5%+ below its fair price
COMBO_LEG_MIN_P = 0.30   # dog legs only (with DOG_ONLY on)...
COMBO_LEG_MAX_P = 0.75   # ...up to slight favorites when dog mode is off
COMBO_MIN_ODDS  = 250    # only send combos that pay +250 or more
COMBO_HOURS     = 3      # send when the first leg starts within this many hours
COMBO_PER_DAY   = 2
LADDER_MAX_SIGMA = 0.8    # only model Kalshi alt lines near the main line
MIN_BOOKS        = 4
PROP_MIN_BOOKS   = 3

CONFIRM_PASSES   = 2      # edge must appear this many checks in a row
CONFIRM_SKIP_MIN = 45     # ...unless the game starts within this many minutes
BURST_MOVE       = 0.03   # sharp line jump (3 pts) that triggers a fast re-check
BURST_MIN        = 3
MAX_BURSTS       = 3

GAME_HOURS_AHEAD  = 36
NEAR_TIP_HOURS    = 3
EXTRA_REFRESH_MIN = 45     # re-pull props/team totals at most this often per game
MIN_CREDITS       = 15
DAILY_BUDGET      = 600    # after this many credits in a day, skip props/team totals
                           # (20,000/month = ~650/day; game lines keep running)

# ---- Kalshi player props ----
# Kalshi lists ladders like "Player: 20+" (points). The bot finds the matching
# sportsbook prop, prices each rung, and needs a bigger edge on model-priced rungs.
PROP_MODEL_EV = 0.06
PROP_STATS = [   # (words in Kalshi's series title, Odds API prop market)
    (("three",), "player_threes"), (("3-point",), "player_threes"),
    (("rebound",), "player_rebounds"), (("assist",), "player_assists"),
    (("passing yard",), "player_pass_yds"), (("rushing yard",), "player_rush_yds"),
    (("receiving yard",), "player_reception_yds"), (("reception",), "player_receptions"),
    (("point",), "player_points")]
PROP_SKIP = ("protect", "season", "highest", "round", "quarter", "half", "leader",
             "mvp", "combo", "first", "1st", "double", "triple", "award", "+", "&", " and ",
             "combined", "ladder", "escalator", "precise", "margin", "series", "playoff",
             "summer", "head", "h2h", "one ", "exact", "fantasy")
PROP_TICKER_SKIP = ("LADDER", "ESCALATOR", "COMBINED", "PRECISE", "MARGIN", "SERIES", "PLAYOFF",
                    "SUMMER", "H2H", "ONE", "SSS", "PROT", "SEASON", "MVP", "FFPTS", "FANTASY")
# confirmed single-stat series (from the Kalshi debug run); other names are combos/specials
PROP_KNOWN = {"KXNBA": {"KXNBAPTS": "player_points", "KXNBAREB": "player_rebounds",
                        "KXNBAAST": "player_assists", "KXNBA3PT": "player_threes"}}
# the event title must end in exactly one of these (blocks "Points + Rebounds" combos etc.)
PROP_EVENT_WORDS = {
    "player_points": ("points",), "player_rebounds": ("rebounds",),
    "player_assists": ("assists",),
    "player_threes": ("3-pointers", "3 pointers", "threes", "three pointers",
                      "3-pointers made", "three-pointers", "3pt", "3-point field goals"),
    "player_pass_yds": ("passing yards",), "player_rush_yds": ("rushing yards",),
    "player_reception_yds": ("receiving yards",), "player_receptions": ("receptions",)}
# how each stat is spread around its line: ("normal", sd as share of line, min sd)
# or ("poisson",) for small counts
PROP_DIST = {"player_points": ("normal", 0.28, 3.5), "player_pass_yds": ("normal", 0.22, 25),
             "player_rush_yds": ("normal", 0.45, 14), "player_reception_yds": ("normal", 0.5, 14),
             "player_rebounds": ("poisson",), "player_assists": ("poisson",),
             "player_threes": ("poisson",), "player_receptions": ("poisson",)}
RECAP_HOUR        = 9     # local time for the daily recap push

BANKROLL = 500.0
KELLY_FRACTION = 0.25
MAX_STAKE_PCT  = 0.02
LOG_FILE   = "sports_paper_bets.csv"
STATE_FILE = "sports_bot_state.json"
# ==================================================================

ODDS = "https://api.the-odds-api.com/v4/sports"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
FIELDS = ["logged_at", "tier", "sport", "event_id", "game", "commence", "market",
          "name", "point", "player", "book", "odds", "fair_prob", "sharp", "ev",
          "stake", "close_fair_prob", "clv", "result", "profit", "close_at", "legs",
          "k_entry", "k_close", "k_close_at", "modeled", "tags"]
STAT = {"player_points": "PTS", "player_rebounds": "REB", "player_assists": "AST",
        "player_threes": "3PM", "player_points_rebounds_assists": "PRA",
        "player_pass_yds": "Pass Yds", "player_rush_yds": "Rush Yds",
        "player_reception_yds": "Rec Yds", "player_receptions": "Rec",
        "player_1st_td": "1st TD"}
MLABEL = {"h2h": "ML", "h2h_h1": "1H ML", "h2h_q1": "Q1 ML", "h2h_q2": "Q2 ML",
          "h2h_q3": "Q3 ML", "h2h_q4": "Q4 ML"}
GRADABLE = {"h2h", "spreads", "totals", "team_totals"}
SIG_KEY = {"spreads": "spread", "totals": "total", "team_totals": "team_total"}
# ---- quarters + 1st half ----
PERIODS = ("q1", "q2", "q3", "q4", "h1", "p1", "p2", "p3")
PERIOD_NAME = {"q1": "Q1", "q2": "Q2", "q3": "Q3", "q4": "Q4", "h1": "1H",
               "p1": "P1", "p2": "P2", "p3": "P3"}
FIRST_TD_MIN_EV = 0.08   # first-TD prices carry big vig; demand a bigger edge
# Kalshi pays NO to both teams if a quarter/half ends tied; sportsbook 2-way lines push.
# So a Kalshi period-winner YES is worth the 2-way price x (1 - tie chance).
# NFL periods tie far too often (0-0, 7-7) to price this way -> NFL period winners skipped.
PERIOD_TIE = {"basketball_nba": {"q": 0.055, "h": 0.038}}


def sig_key(mk):
    if mk in SIG_KEY:
        return SIG_KEY[mk]
    base, _, per = mk.partition("_")
    if base in ("spreads", "totals") and per in PERIODS:
        return f"{SIG_KEY[base]}_{per[0]}"
    return ""


def period_tie(sport, mk):
    """Tie chance for a period-winner market, or None if we can't price it."""
    per = mk.partition("_")[2]
    if not mk.startswith("h2h_") or per not in PERIODS:
        return 0.0
    t = PERIOD_TIE.get(sport)
    return t.get(per[0]) if t else None
EXTRA_CACHE, FORCE_REFRESH = {}, set()


# ---------------------------- math ----------------------------
def dec(a):  return 1 + (a / 100 if a > 0 else 100 / abs(a))
def imp(a):  return 1 / dec(a)
def fmt(a):  return f"+{a:g}" if a > 0 else f"{a:g}"


def to_american(p):
    p = min(max(p, 0.001), 0.999)
    return round(-100 * p / (1 - p)) if p > .5 else round(100 * (1 - p) / p)


def devig(odds_list):
    q = [imp(o) for o in odds_list]
    if sum(q) <= 1:
        return [x / sum(q) for x in q]
    lo, hi = 1.0, 20.0
    for _ in range(60):
        k = (lo + hi) / 2
        lo, hi = (k, hi) if sum(x ** k for x in q) > 1 else (lo, k)
    p = [x ** ((lo + hi) / 2) for x in q]
    return [x / sum(p) for x in p]


def stake_for(p, odds):
    b = dec(odds) - 1
    f = (b * p - (1 - p)) / b
    return round(max(0, min(f * KELLY_FRACTION, MAX_STAKE_PCT)) * BANKROLL, 2)


def kalshi_cost(a):  return a + KALSHI_FEE * a * (1 - a)


# ---------------------------- data ----------------------------
def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r), r.headers.get("x-requests-remaining")


def iso(t):  return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def parse_t(s):  return datetime.fromisoformat(s.replace("Z", "+00:00"))


def fetch_games(sport, markets, now):
    q = urllib.parse.urlencode({
        "apiKey": ODDS_API_KEY, "bookmakers": BOOKMAKERS, "markets": markets,
        "oddsFormat": "american", "commenceTimeFrom": iso(now),
        "commenceTimeTo": iso(now + timedelta(hours=GAME_HOURS_AHEAD))})
    return http_json(f"{ODDS}/{sport}/odds?{q}")


def fetch_extra(sport, eid, markets, now):
    hit = EXTRA_CACHE.get(eid)
    if hit and eid not in FORCE_REFRESH and now - hit[0] < timedelta(minutes=EXTRA_REFRESH_MIN):
        return hit[1], None
    FORCE_REFRESH.discard(eid)
    q = urllib.parse.urlencode({"apiKey": ODDS_API_KEY, "bookmakers": BOOKMAKERS,
                                "markets": markets, "oddsFormat": "american"})
    data, left = http_json(f"{ODDS}/{sport}/events/{eid}/odds?{q}")
    EXTRA_CACHE[eid] = (now, data)
    return data, left


def merge_books(game, extra):
    books = {bk["key"]: bk for bk in game.get("bookmakers", [])}
    for bk in extra.get("bookmakers", []):
        if bk["key"] in books:
            have = {m["key"] for m in books[bk["key"]]["markets"]}
            books[bk["key"]]["markets"] += [m for m in bk["markets"] if m["key"] not in have]
        else:
            books[bk["key"]] = bk
    game["bookmakers"] = list(books.values())


# ---------------------------- Kalshi ----------------------------
def kalshi_events(series):
    out, cursor = [], None
    for _ in range(3):
        q = {"series_ticker": series, "status": "open",
             "with_nested_markets": "true", "limit": 200}
        if cursor:
            q["cursor"] = cursor
        data, _ = http_json(f"{KALSHI}/events?" + urllib.parse.urlencode(q))
        out += data.get("events", [])
        cursor = data.get("cursor")
        if not cursor:
            break
    return out


def prop_series(prefix, state):
    """Find Kalshi's player-prop series for a league (e.g. KXNBA) once a day.
    Returns [(series_ticker, odds_api_market)]."""
    state.pop("kprops", None)          # old, too-loose list
    cache = state.setdefault("kprops2", {})
    day = datetime.now(timezone.utc).date().isoformat()
    hit = cache.get(prefix)
    if hit and hit.get("day") == day:
        return [tuple(x) for x in hit["series"]]
    found = []
    try:
        data, _ = http_json(f"{KALSHI}/series?" + urllib.parse.urlencode({"category": "Sports"}))
        for s in data.get("series") or []:
            t, title = s.get("ticker", ""), (s.get("title") or "").lower()
            if not t.upper().startswith(prefix) or "player" not in title:
                continue
            if any(w in title for w in PROP_SKIP) or any(w in t.upper() for w in PROP_TICKER_SKIP):
                continue
            for words, mk in PROP_STATS:
                if all(w in title for w in words):
                    found.append((t, mk))
                    break
    except Exception as e:
        print(f"  Kalshi prop list unavailable ({e})")
        return [tuple(x) for x in (hit or {}).get("series", [])]
    if prefix in PROP_KNOWN:
        found = list(PROP_KNOWN[prefix].items())
    cache[prefix] = {"day": day, "series": found}
    return found


def period_series(prefix, state):
    """Find Kalshi's quarter / 1st-half series for a league once a day.
    Returns [(series_ticker, kind, period)] e.g. ('KXNBA1QWINNER', 'h2h', 'q1')."""
    state.pop("kperiods", None)
    cache = state.setdefault("kperiods2", {})
    day = datetime.now(timezone.utc).date().isoformat()
    hit = cache.get(prefix)
    if hit and hit.get("day") == day:
        return [tuple(x) for x in hit["series"]]
    found = []
    try:
        data, _ = http_json(f"{KALSHI}/series?" + urllib.parse.urlencode({"category": "Sports"}))
        for se in data.get("series") or []:
            t, title = se.get("ticker", ""), (se.get("title") or "").lower()
            if not t.upper().startswith(prefix) or "team total" in title:
                continue
            if ("touchdown" in title or " td" in title) and ("first" in title or "1st" in title) \
                    and not any(w in title for w in ("half", "quarter", "team", "season", "game 2")):
                found.append((t, "first_td", None))
                continue
            if "player" in title:
                continue
            q, h, pr = Q_RE.search(title), H1_RE.search(title), P_RE.search(title)
            if not (q or h or pr):
                continue
            per = (f"q{Q_NUM.get(q.group(1), 0) or q.group(2) or q.group(3)}" if q else "h1" if h
                   else f"p{Q_NUM.get(pr.group(1), 0) or pr.group(2) or pr.group(3)}")
            kind = ("spread" if "spread" in title else "total" if "total" in title else
                    "h2h" if any(w in title for w in ("winner", "win", "moneyline")) else None)
            if kind and any(w in title for w in ("season", "series", "playoff", "summer")):
                kind = None
            if kind:
                found.append((t, kind, per))
    except Exception as e:
        print(f"  Kalshi quarter list unavailable ({e})")
        return [tuple(x) for x in (hit or {}).get("series", [])]
    cache[prefix] = {"day": day, "series": found}
    return found


def load_kalshi(cfg, state=None):
    out, counts = [], {}
    todo = [(kind, se, None, None) for kind, series in (cfg.get("kalshi") or {}).items()
            for se in (series if isinstance(series, (tuple, list)) else (series,))]
    if cfg.get("kalshi_props") and state is not None:
        todo += [("prop", s, mk, None) for s, mk in prop_series(cfg["kalshi_props"], state)]
    if (cfg.get("kalshi_periods") or cfg.get("first_td")) and cfg.get("kalshi_prefix") and state is not None:
        for s_, kind, per in period_series(cfg["kalshi_prefix"], state):
            if kind == "first_td" and not cfg.get("first_td"):
                continue
            if per and per not in (cfg.get("kalshi_periods") or ()):
                continue
            todo.append((kind, s_, None, per))
    for kind, series, stat, per in todo:
        try:
            evs = kalshi_events(series)
        except Exception as e:
            print(f"  Kalshi {series}: unavailable ({e})")
            continue
        counts[kind] = counts.get(kind, 0) + len(evs)
        for ev in evs:
            if kind == "prop":   # "Golden State vs Toronto: Points" -> must be plain "points"
                tail = (ev.get("title") or "").rsplit(":", 1)[-1].strip().lower()
                if tail not in PROP_EVENT_WORDS.get(stat, ()):
                    continue
            out.append({"kind": kind, "stat": stat, "period": per,
                        "markets": ev.get("markets") or [],
                        "ticker": ev.get("event_ticker", ""),
                        "text": f"{ev.get('title', '')} {ev.get('sub_title', '')}"})
    return out, counts


MONTHS = {m: i for i, m in enumerate(
    "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}


def ticker_date(ticker):
    """KXNFLSPREAD-26DEC06NEBUF -> date(2026,12,6). None if not found."""
    r = re.search(r"-(\d{2})([A-Z]{3})(\d{2})", ticker.upper())
    if not r or r.group(2) not in MONTHS:
        return None
    try:
        return datetime(2000 + int(r.group(1)), MONTHS[r.group(2)], int(r.group(3))).date()
    except ValueError:
        return None


def ask(m, side):
    v = m.get(f"{side}_ask_dollars")
    if v not in (None, ""):
        try:
            return float(v)
        except ValueError:
            pass
    return (m.get(f"{side}_ask") or 0) / 100


def team_in(text, full):
    """Does `text` name this team? Matches nickname or city
    ('Lakers', 'Los Angeles', 'LA Lakers', 'Los Angeles L', 'Portland')."""
    t = " " + re.sub(r"[^a-z0-9 ]", " ", text.lower()) + " "
    w = full.lower().replace(".", "").split()
    city = " ".join(w[:-1])
    tag = re.search(r" " + re.escape(city) + r" ([a-z]) ", t) if city else None
    if tag:   # "Los Angeles L" / "New York J": the letter decides
        return w[-1].startswith(tag.group(1))
    cands = {w[-1], city}
    if len(w) >= 3:
        cands |= {" ".join(w[:-2]), " ".join(w[-2:])}
    return any(c and f" {c} " in t for c in cands)


PERIOD_WORDS = re.compile(r"\b(half|quarter|1st|2nd|3rd|4th|1h|2h|q[1-4]|period|first|second)\b")


Q_RE = re.compile(r"\b(1st|first|2nd|second|3rd|third|4th|fourth)\s+quarter\b|\bq([1-4])\b|\b([1-4])q\b")
H1_RE = re.compile(r"\b(1st|first)\s+half\b|\b1h\b")
P_RE = re.compile(r"\b(1st|first|2nd|second|3rd|third)\s+period\b|\bp([1-3])\b|\b([1-3])p\b")
Q_NUM = {"1st": 1, "first": 1, "2nd": 2, "second": 2, "3rd": 3, "third": 3, "4th": 4, "fourth": 4}


def period_of(m, ev):
    """None = full game, 'q1'..'q4' / 'h1' = that period, 'skip' = other periods."""
    if ev.get("period"):
        return ev["period"]
    texts = [(m.get(f) or "").lower() for f in ("title", "yes_sub_title", "subtitle")]
    for s in texts:
        if s.startswith("full game"):
            return None
    for s in texts + [ev.get("text", "").lower()]:
        q = Q_RE.search(s)
        if q:
            return f"q{Q_NUM.get(q.group(1), 0) or q.group(2) or q.group(3)}"
        if H1_RE.search(s):
            return "h1"
        pr = P_RE.search(s)
        if pr:
            return f"p{Q_NUM.get(pr.group(1), 0) or pr.group(2) or pr.group(3)}"
    return "skip" if not full_game(m) else None


def strip_period(txt):
    """'1st Quarter: Lakers wins by over 3.5' -> 'Lakers wins by over 3.5'."""
    low = txt.lower()
    return txt.split(":", 1)[1].strip() if ":" in txt and (
        Q_RE.search(low) or H1_RE.search(low) or P_RE.search(low)) else txt


def full_game(m):
    """Kalshi titles look like 'Full Game: over 29.5 points scored?'. Anything
    labeled with a half/quarter is a different bet and must be skipped."""
    for f in ("title", "yes_sub_title", "subtitle"):
        s = (m.get(f) or "").lower()
        if s.startswith("full game"):
            continue
        if PERIOD_WORDS.search(s):
            return False
    return True


def which_team(text, home, away):
    h, a = team_in(text, home), team_in(text, away)
    return home if h and not a else away if a and not h else None


def kalshi_contracts(kal, g, start):
    """Turn every matching Kalshi market into (equivalent sportsbook key, ask, label)."""
    home, away = g["home_team"], g["away_team"]
    other = {home: away, away: home}
    out = []
    for ev in kal:
        mk = ev["markets"]
        if not mk:
            continue
        td = ticker_date(ev.get("ticker", ""))
        if td and abs((td - (start - timedelta(hours=5)).date()).days) > 1:
            continue   # same teams, different date (rematch) -> not this game
        exp = mk[0].get("expected_expiration_time") or ""
        if exp:
            try:
                if abs((parse_t(exp) - start).total_seconds()) > 18 * 3600:
                    continue
            except Exception:
                pass
        alltext = ev["text"] + " " + " ".join(m.get("yes_sub_title") or "" for m in mk)
        if not (team_in(alltext, home) and team_in(alltext, away)):
            continue
        for m in mk:
            per = None if ev["kind"] in ("prop", "first_td") else period_of(m, ev)
            if per and ev["kind"] == "team_total":
                per = "skip"
            if per == "skip":
                continue   # 2nd half / overtime / hockey periods etc.
            sfx = f"_{per}" if per else ""
            pre = f"{PERIOD_NAME[per]} " if per else ""
            txt = strip_period((m.get("yes_sub_title") or m.get("title") or "").strip())
            low = txt.lower()
            yes, no = ask(m, "yes"), ask(m, "no")
            # bad-data guard: YES + NO asks should total just over $1. Below that
            # the prices are stale; far above it the market is too thin to trust.
            if ev["kind"] != "h2h" and not (0.99 <= yes + no <= 1.15):
                continue
            pairs = []
            if ev["kind"] == "h2h":
                t = which_team(txt, home, away)
                if per is None and re.search(r"\b(tie|draw)\b", low) and not t:
                    pairs = [(("h2h", "Draw", None, ""), yes, "Draw")]
                elif t and "tie" not in low:
                    pairs = [(("h2h" + sfx, t, None, ""), yes,
                              f"{t} to win {PERIOD_NAME[per]}" if per else f"{t} to win")]
            elif ev["kind"] == "spread":
                r = re.search(r"(.+?) wins? by over ([\d.]+)", low)
                t = r and which_team(r.group(1), home, away)
                if t:
                    x = float(r.group(2))
                    pairs = [(("spreads" + sfx, t, -x, ""), yes, f"{pre}{t} wins by {x:g}+ (YES)"),
                             (("spreads" + sfx, other[t], x, ""), no, f"{pre}{t} wins by {x:g}+ (NO)")]
            elif ev["kind"] == "total":
                r = re.search(r"over ([\d.]+) (?:points|goals|runs)", low)
                if r:
                    x = float(r.group(1))
                    pairs = [(("totals" + sfx, "Over", x, ""), yes, f"{pre}Over {x:g} total (YES)"),
                             (("totals" + sfx, "Under", x, ""), no, f"{pre}Over {x:g} total (NO)")]
            elif ev["kind"] == "team_total":
                r = re.search(r"(.+?) over ([\d.]+) (?:points|goals|runs)", low)
                t = r and which_team(r.group(1), home, away)
                if t:
                    x = float(r.group(2))
                    pairs = [(("team_totals", "Over", x, t), yes, f"{t} over {x:g} (YES)"),
                             (("team_totals", "Under", x, t), no, f"{t} over {x:g} (NO)")]
            elif ev["kind"] == "first_td":
                who = re.sub(r"\s*[:(].*$", "", txt).strip()
                if who and not any(w in who.lower() for w in ("no touchdown", "none", "no td")):
                    pairs = [(("player_1st_td", "Yes", None, who), yes, f"{who} first TD (YES)"),
                             (("player_1st_td", "No", None, who), no, f"{who} first TD (NO)")]
            elif ev["kind"] == "prop":
                # "Kyshawn George: 10+" = 10 or more = sportsbook Over 9.5
                r = None
                for s in (m.get("yes_sub_title"), m.get("title"), m.get("subtitle")):
                    r = re.search(r"^\s*(.+?):\s*(\d+(?:\.\d+)?)\s*\+", s or "")
                    if r:
                        break
                if r:
                    who, n = r.group(1).strip(), float(r.group(2))
                    stat = STAT.get(ev["stat"], "")
                    pairs = [((ev["stat"], "Over", n - 0.5, who), yes, f"{who} {n:g}+ {stat} (YES)"),
                             ((ev["stat"], "Under", n - 0.5, who), no, f"{who} {n:g}+ {stat} (NO)")]
            for k, a, lab in pairs:
                if 0.02 <= a <= 0.98:
                    out.append((k, a, lab))
    return out


# ---------------------------- analysis ----------------------------
def line_key(market, o):
    if market.startswith("spreads"):
        return abs(o["point"])
    if market.startswith(("totals", "player", "team_totals")):
        return o.get("point")
    return None


def is_star(k):
    mk, _, point, player = k
    if not mk.startswith("player") or KALSHI_ONLY:   # Kalshi picks its own players
        return True
    return player in STAR_PLAYERS or (point is not None and point >= STAR_MIN_LINE.get(mk, 0))


def norm_name(s):
    """'Luka Dončić Jr.' -> 'luka doncic' so Kalshi and sportsbook names match."""
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z ]", " ", s)
    words = [w for w in s.split() if w not in ("jr", "sr", "ii", "iii", "iv", "v")]
    return " ".join(words)


def resolve_player(k, fair):
    """Swap Kalshi's spelling of a player for the sportsbook's, if we can match it."""
    mk, side, point, who = k
    target = norm_name(who)
    names = {pl for (m2, _, _, pl) in fair if m2 == mk and pl}
    exact = [n for n in names if norm_name(n) == target]
    if not exact and target:   # fallback: same last name + first initial
        tw = target.split()
        exact = [n for n in names if (lambda w: w and w[-1] == tw[-1] and w[0][0] == tw[0][0])(
            norm_name(n).split())]
    return (mk, side, point, exact[0]) if len(exact) == 1 else None


def poisson_ge(lam, k):
    """P(X >= k) for a Poisson count."""
    import math
    if k <= 0:
        return 1.0
    term, cdf = math.exp(-lam), 0.0
    for i in range(int(k)):
        cdf += term
        term *= lam / (i + 1)
    return max(0.0, 1 - cdf)


def prop_fair(k, fair):
    """Price any Kalshi prop rung from the sportsbook prop line for that player."""
    import math
    mk, side, point, player = k
    dist = PROP_DIST.get(mk)
    anchors = [(p2, n2, p, fs) for (m2, n2, p2, pl2), (p, fs) in fair.items()
               if m2 == mk and pl2 == player and p2 is not None]
    if not dist or not anchors:
        return None
    if any(a[3] for a in anchors):
        anchors = [a for a in anchors if a[3]]
    probs = []
    for line, n2, p, _ in anchors:
        p_over = p if n2 == "Over" else 1 - p
        p_over = min(max(p_over, 0.02), 0.98)
        if dist[0] == "normal":
            sd = max(dist[2], dist[1] * line)
            mu = line + sd * N.inv_cdf(p_over)
            if abs(point - line) > sd:
                continue
            po = 1 - N.cdf((point - mu) / sd)
        else:
            lo, hi = 0.01, 60.0
            for _ in range(60):          # find the average that matches the line
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if poisson_ge(mid, math.floor(line) + 1) < p_over else (lo, mid)
            lam = (lo + hi) / 2
            if abs(point - line) > max(2.0, 0.5 * lam):
                continue
            po = poisson_ge(lam, math.floor(point) + 1)
        probs.append(po)
    if not probs:
        return None
    po = sum(probs) / len(probs)
    return (po if side == "Over" else 1 - po), anchors[0][3], True


def analyze(event):
    probs, sharp, prices = {}, {}, {}
    for bk in event.get("bookmakers", []):
        for m in bk.get("markets", []):
            mk = m["key"]
            if mk == "player_1st_td":   # one price per player: devig across the whole field
                outs = [o for o in m["outcomes"] if o.get("description") and
                        str(o.get("name", "")).lower() in ("yes", "over", o.get("description", "").lower())]
                if len(outs) >= 15:   # need the full field, or the devig inflates everyone
                    for o, p in zip(outs, devig([o["price"] for o in outs])):
                        for side, pp in (("Yes", p), ("No", 1 - p)):
                            k = (mk, side, None, o["description"])
                            probs.setdefault(k, []).append(pp)
                            if side == "Yes":
                                prices.setdefault(k, []).append((bk["key"], o["price"]))
                            if bk["key"] == SHARP:
                                sharp[k] = pp
                continue
            if mk != "h2h" and any(o["name"] == "Draw" for o in m["outcomes"]):
                continue
            groups = {}
            for o in m["outcomes"]:
                groups.setdefault((o.get("description", ""), line_key(mk, o)), []).append(o)
            for outs in groups.values():
                if len(outs) < 2:
                    continue
                for o, p in zip(outs, devig([o["price"] for o in outs])):
                    k = (mk, o["name"], o.get("point"), o.get("description", ""))
                    if not is_star(k):
                        continue
                    probs.setdefault(k, []).append(p)
                    prices.setdefault(k, []).append((bk["key"], o["price"]))
                    if bk["key"] == SHARP:
                        sharp[k] = p
    fair = {}
    for k, v in probs.items():
        if k in sharp:
            fair[k] = (sharp[k], True)
        elif len(v) >= (PROP_MIN_BOOKS if k[0].startswith("player") else MIN_BOOKS):
            fair[k] = (sum(v) / len(v), False)
    return fair, prices


def fair_for(k, fair, sig):
    """(prob, from_sharp, modeled) for any spread/total/team-total line,
    using the exact line if priced, else a normal model around the main line."""
    if k in fair:
        return fair[k][0], fair[k][1], False
    mk, name, point, player = k
    if mk.startswith("player"):
        return prop_fair(k, fair)
    s = (sig or {}).get(sig_key(mk))
    if point is None or not s:
        return None
    anchors = []
    for (m2, n2, p2, pl2), (p, fs) in fair.items():
        if m2 != mk or p2 is None:
            continue
        if mk.startswith("spreads"):
            mu = -p2 + s * N.inv_cdf(p)          # expected margin for team n2
            anchors.append((mu if n2 == name else -mu, fs))
        elif mk.startswith("totals") or (mk == "team_totals" and pl2 == player):
            mu = p2 + s * N.inv_cdf(p) if n2 == "Over" else p2 - s * N.inv_cdf(p)
            anchors.append((mu, fs))
    if not anchors:
        return None
    if any(fs for _, fs in anchors):
        anchors = [a for a in anchors if a[1]]
    mu = sum(a[0] for a in anchors) / len(anchors)
    thr = -point if mk.startswith("spreads") else point
    if abs(thr - mu) > LADDER_MAX_SIGMA * s:
        return None
    if mk.startswith("spreads") or name == "Over":
        prob = 1 - N.cdf((thr - mu) / s)
    else:
        prob = N.cdf((thr - mu) / s)
    return prob, anchors[0][1], True


MKT_NAME = {"h2h": "ML", "h2h_h1": "1H", "spreads": "spreads", "totals": "totals",
            "team_totals": "team totals"}
for _p in PERIODS:
    MKT_NAME.setdefault(f"h2h_{_p}", f"{PERIOD_NAME[_p]} ML")
    MKT_NAME[f"spreads_{_p}"] = f"{PERIOD_NAME[_p]} spreads"
    MKT_NAME[f"totals_{_p}"] = f"{PERIOD_NAME[_p]} totals"


def seg_of(sport, tier, market, modeled=False):
    s = ("TENNIS" if (sport or "").startswith("tennis") else
         (sport or "").split("_")[-1].upper())
    m = (f"props {STAT.get(market, '')}".strip() if market.startswith("player")
         else MKT_NAME.get(market, market))
    return f"{s} {tier} {m}{' model' if modeled else ''}"


def seg_row(r):
    if r.get("market") == "combo":
        return "COMBO"
    return seg_of(r.get("sport", ""), r.get("tier", ""), r.get("market", ""),
                  r.get("modeled") == "Y")


def learned(state, seg):
    """(extra edge required, switched_off) for a segment."""
    L = state.get("learn", {})
    return L.get("adjust", {}).get(seg, 0.0), seg in L.get("off", [])


def tier_min(tier, from_sharp):
    pen = 0 if from_sharp else NO_SHARP_PENALTY
    return {"SOLID": SOLID_MIN_EV + pen, "STEAL": STEAL_MIN_EV + pen}.get(tier, 0.0)


def grade(p, from_sharp, odds, move):
    ev = p * dec(odds) - 1
    pen = 0 if from_sharp else NO_SHARP_PENALTY
    if odds > MAX_ODDS:
        return None, ev
    if odds >= STEAL_MIN_ODDS and ev >= STEAL_MIN_EV + pen:
        return "STEAL", ev
    if odds < STEAL_MIN_ODDS and ev >= SOLID_MIN_EV + pen:
        return "SOLID", ev
    if p < 0.45 and move >= SHARP_DOG_MOVE and ev >= 0:
        return "SHARP DOG", ev
    return None, ev


def label(k):
    mk, name, point, player = k
    if mk == "player_1st_td":
        return f"{player} first TD ({name})"
    if mk.startswith("player"):
        return f"{player} {name} {point:g} {STAT.get(mk, mk)}"
    if mk == "team_totals":
        return f"{player} Team Total {name} {point:g}"
    if mk.startswith("h2h"):
        return f"{name} {MLABEL.get(mk, mk)}"
    per = mk.partition("_")[2]
    pre = f"{PERIOD_NAME[per]} " if per in PERIOD_NAME else ""
    if mk.startswith("spreads"):
        return f"{pre}{name} {fmt(point)}"
    return f"{pre}{name} {point:g}"


# ---------------------------- alerts / log ----------------------------
TAGS = {"SOLID": "white_check_mark", "STEAL": "rotating_light", "SHARP DOG": "dog",
        "COMBO": "link", "BOARD": "clipboard", "DASH": "chart_with_upwards_trend",
        "KALSHI": "chart_with_upwards_trend", "RECAP": "bar_chart", "INFO": "information_source"}


def notify(tier, title, msg):
    if NTFY_TOPIC.startswith("PASTE"):
        print(f"\n[{tier}] {title}\n{msg}\n")
        return
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}", data=msg.encode(),
        headers={"Title": title.encode("ascii", "ignore").decode(),
                 "Tags": TAGS.get(tier, "moneybag"),
                 "Priority": "urgent" if tier == "STEAL" else "default" if tier == "RECAP" else "high"})
    try:
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        print("ntfy failed:", e)


def load_rows():
    if not os.path.exists(LOG_FILE):
        return []
    with open(LOG_FILE, newline="") as f:
        return list(csv.DictReader(f))


def save_rows(rows):
    with open(LOG_FILE, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore", restval="")
        w.writeheader()
        w.writerows(rows)


def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
    except Exception:
        s = {}
    for k, v in (("alerted", []), ("first", {}), ("last", {}), ("pending", {})):
        s.setdefault(k, v)
    return s


def save_state(state, alerted):
    state["alerted"] = list(alerted)[-3000:]
    for k in ("first", "last"):
        if len(state[k]) > 6000:
            state[k] = dict(list(state[k].items())[-4000:])
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def row_key(r):
    pt = r.get("point") or ""
    return (r["market"], r["name"], float(pt) if pt else None, r.get("player", ""))


# ---------------------------- grading + recap ----------------------------
def grade_row(r, sc, g):
    mk, name, pl = r["market"], r["name"], r.get("player", "")
    pt = float(r["point"]) if r.get("point") else None
    home, away = g["home_team"], g["away_team"]
    opp = away if name == home else home
    if mk == "h2h" and name == "Draw":
        d = 1 if sc[home] == sc[away] else -1
    elif mk == "h2h":
        d = sc[name] - sc[opp]
        if d == 0 and (r.get("sport") or "").startswith("soccer"):
            d = -1                     # 3-way: a draw loses a team bet
    elif mk == "spreads":
        d = sc[name] + pt - sc[opp]
    elif mk == "totals":
        tot = sc[home] + sc[away]
        d = tot - pt if name == "Over" else pt - tot
    else:
        d = sc[pl] - pt if name == "Over" else pt - sc[pl]
    return "W" if d > 0 else "L" if d < 0 else "P"


def grade_one(r, finals):
    g = finals.get(r["event_id"])
    if not g:
        return None
    try:
        sc = {s["name"]: float(s["score"]) for s in g["scores"]}
        return grade_row(r, sc, g)
    except Exception:
        return "NA"


def combo_legs(r):
    try:
        return json.loads(r.get("legs") or "[]")
    except ValueError:
        return []


def grade_combo(r, finals):
    """All legs must win. Any loss = loss. A pushed leg drops out."""
    res = []
    for sport, eid, mk, name, point, player in combo_legs(r):
        leg = {"event_id": eid, "market": mk, "name": name,
               "point": "" if point is None else point, "player": player}
        out = grade_one(leg, finals)
        if out is None:
            return None
        res.append(out)
    if not res or "NA" in res:
        return "NA"
    return "L" if "L" in res else "W" if "W" in res else "P"


def settle(rows, now):
    due = [r for r in rows if not r.get("result")
           and parse_t(r["commence"]) < now - timedelta(hours=3)
           and (r["market"] in GRADABLE or r["market"] == "combo")]
    sports = set()
    for r in due:
        if r["market"] == "combo":
            sports |= {leg[0] for leg in combo_legs(r)}
        else:
            sports.add(r["sport"])
    finals = {}
    for sport in sports:
        try:
            data, _ = http_json(f"{ODDS}/{sport}/scores?" + urllib.parse.urlencode(
                {"apiKey": ODDS_API_KEY, "daysFrom": 3}))
        except Exception as e:
            print(f"scores {sport}: {e}")
            continue
        finals.update({g["id"]: g for g in data if g.get("completed") and g.get("scores")})
    for r in due:
        res = grade_combo(r, finals) if r["market"] == "combo" else grade_one(r, finals)
        if res is None:
            if parse_t(r["commence"]) < now - timedelta(days=3):
                r["result"] = "NA"
            continue
        r["result"] = res
        st = float(r.get("stake") or 0)
        r["profit"] = (f"{st * (dec(float(r['odds'])) - 1):.2f}" if res == "W"
                       else f"{-st:.2f}" if res == "L" else "0.00")


def summarize(lst, title, now):
    if not lst:
        return f"{title}: no alerts."
    g = [r for r in lst if r.get("result") in ("W", "L", "P")]
    w, l, p = (sum(r["result"] == x for r in g) for x in "WLP")
    pl = sum(float(r.get("profit") or 0) for r in g)
    risk = sum(float(r.get("stake") or 0) for r in g if r["result"] != "P")
    started = [r for r in lst if parse_t(r["commence"]) <= now]
    # only count CLV when the bot actually saw a later price before the start
    measured = [r for r in started if r.get("clv") and r.get("close_at")
                and parse_t(r["close_at"]) > parse_t(r["logged_at"])
                and parse_t(r["close_at"]) <= parse_t(r["commence"])]
    clv = [float(r["clv"]) for r in measured]
    s = f"{title}: {len(lst)} alerts | graded {w}-{l}-{p} | paper P/L ${pl:+.2f}"
    if risk:
        s += f" ({pl / risk:+.1%} ROI)"
    if clv:
        s += (f"\n  Avg CLV {sum(clv)/len(clv):+.2%} | beat the close {sum(c > 0 for c in clv)}"
              f"/{len(clv)} (measured on {len(clv)} of {len(started)} started)")
    elif started:
        s += f"\n  CLV: no closing prices measured yet ({len(started)} started)"
    # Kalshi market CLV: did the contract get MORE expensive after we bought?
    # (Measured against Kalshi's own price, not our model - the real test.)
    km = [r for r in started if r.get("k_entry") and r.get("k_close") and r.get("k_close_at")
          and parse_t(r["k_close_at"]) > parse_t(r["logged_at"])
          and parse_t(r["k_close_at"]) <= parse_t(r["commence"])]
    if km:
        moves = [float(r["k_close"]) - float(r["k_entry"]) for r in km]
        s += (f"\n  Kalshi price moved {sum(moves)/len(moves)*100:+.1f}c on avg after you bought"
              f" | beat Kalshi close {sum(m > 0 for m in moves)}/{len(km)}")
    tiers = {}
    for r in g:
        tiers.setdefault(r.get("tier") or "-", []).append(r)
    for t, rs in sorted(tiers.items()):
        tw = sum(r["result"] == "W" for r in rs)
        tl = sum(r["result"] == "L" for r in rs)
        tp = sum(float(r.get("profit") or 0) for r in rs)
        s += f"\n  {t}: {tw}-{tl}  ${tp:+.2f}"
    return s


def over_budget(state, left, now):
    """True once today's credit use passes DAILY_BUDGET (keeps 20K lasting the month)."""
    try:
        left = int(float(left))
    except (TypeError, ValueError):
        return False
    c = state.get("credits", {})
    day = now.astimezone().date().isoformat()
    prev = [d for d in sorted(c) if d < day]
    start = c[prev[-1]]["last"] if prev else c.get(day, {}).get("first")
    if start is None:
        return False
    if start < left:   # plan renewed / reset today
        start = c.get(day, {}).get("first", left)
    return start - left >= DAILY_BUDGET


def record_credits(state, left, now):
    """Remember credits left per local day so the recap can show the burn rate."""
    try:
        left = int(float(left))
    except (TypeError, ValueError):
        return
    day = now.astimezone().date().isoformat()
    c = state.setdefault("credits", {})
    c.setdefault(day, {"first": left})["last"] = left
    for d in sorted(c)[:-40]:   # keep ~40 days
        del c[d]


def credit_line(state, now):
    c = state.get("credits", {})
    days = sorted(c)
    if not days:
        return "Credits: no data yet."
    used, prev = {}, None
    for d in days:
        first, last = c[d]["first"], c[d]["last"]
        if prev is not None and prev >= last:
            used[d] = prev - last          # includes overnight checks
        else:
            used[d] = max(first - last, 0)  # first day, or plan just reset
        prev = last
    left = c[days[-1]]["last"]
    yday = (now.astimezone() - timedelta(days=1)).date().isoformat()
    recent = [used[d] for d in days[-7:]]
    avg = sum(recent) / len(recent)
    s = f"Credits: {left:,} left | used {used.get(yday, 0):,} yesterday | avg {avg:,.0f}/day"
    if avg > 0:
        runway = left / avg
        s += f" | lasts ~{runway:.0f} days at this pace"
        if runway < 7:
            s += "\n  LOW: turn off props or switch to budget mode."
    return s


def row_score(r):
    """How the market moved after the bet. Kalshi bets use Kalshi's own price
    (the real market); others use the sharp closing line. None = not measured."""
    try:
        logged, start = parse_t(r["logged_at"]), parse_t(r["commence"])
        if r.get("k_entry") and r.get("k_close") and r.get("k_close_at"):
            t = parse_t(r["k_close_at"])
            if logged < t <= start:
                return (float(r["k_close"]) - float(r["k_entry"])) / float(r["k_entry"])
        if r.get("clv") and r.get("close_at"):
            t = parse_t(r["close_at"])
            if logged < t <= start:
                return float(r["clv"])
    except (ValueError, KeyError, ZeroDivisionError):
        pass
    return None


def learn(rows, state):
    """Re-grade every segment from scratch (so nothing snowballs) and set how
    much extra edge each one must show. Returns a plain-English summary."""
    segs = {}
    for r in rows:
        s = row_score(r)
        if s is not None:
            segs.setdefault(seg_row(r), []).append(s)
    adjust, off, notes = {}, [], []
    for seg, v in sorted(segs.items()):
        n, avg = len(v), sum(v) / len(v)
        if n < LEARN_MIN:
            continue
        if n >= LEARN_OFF_MIN and avg < LEARN_OFF_AVG:
            off.append(seg)
            notes.append(f"OFF {seg}: CLV {avg:+.1%} over {n} bets")
        elif avg < -0.01:
            adjust[seg] = 0.02
            notes.append(f"STRICTER {seg}: CLV {avg:+.1%} over {n} -> needs +2% more edge")
        elif avg < 0:
            adjust[seg] = 0.01
            notes.append(f"STRICTER {seg}: CLV {avg:+.1%} over {n} -> needs +1% more edge")
        elif avg >= 0.01:
            notes.append(f"WORKING {seg}: CLV {avg:+.1%} over {n}")
    state["learn"] = {"adjust": adjust, "off": off}
    waiting = sum(1 for v in segs.values() if len(v) < LEARN_MIN)
    if not notes:
        if not segs:
            return "Learning: no measured bets yet - no changes."
        return (f"Learning: still collecting ({waiting} segment{'s' if waiting != 1 else ''} "
                f"under {LEARN_MIN} measured bets) - no changes yet.")
    return "Learning:\n  " + "\n  ".join(notes)


def segment_table(rows):
    segs = {}
    for r in rows:
        s = row_score(r)
        if s is not None:
            segs.setdefault(seg_row(r), []).append(s)
    out = ["By segment (CLV = did the market move your way after you bet?):"]
    for seg, v in sorted(segs.items(), key=lambda x: -len(x[1])):
        out.append(f"  {seg:<32} {len(v):>3} measured  avg CLV {sum(v)/len(v):+.2%}"
                   f"  beat close {sum(x > 0 for x in v)}/{len(v)}")
    return "\n".join(out)


def calibration(rows):
    """Do 60% picks win ~60%? Game-line bets only (they're the ones graded)."""
    bins = [(0, .35), (.35, .45), (.45, .55), (.55, .65), (.65, 1.01)]
    out = ["Calibration (fair chance vs. how often it actually won):"]
    for lo, hi in bins:
        g = [r for r in rows if r.get("result") in ("W", "L") and r.get("market") != "combo"
             and r.get("fair_prob") and lo <= float(r["fair_prob"]) < hi]
        if g:
            exp = sum(float(r["fair_prob"]) for r in g) / len(g)
            act = sum(r["result"] == "W" for r in g) / len(g)
            out.append(f"  {lo:.0%}-{min(hi, 1):.0%}: expected {exp:.0%}, won {act:.0%} ({len(g)} bets)")
    return "\n".join(out) if len(out) > 1 else "Calibration: not enough graded bets yet."


def recap(rows, state, now, force=False):
    local = now.astimezone()
    today = local.date().isoformat()
    if not force and (state.get("last_recap") == today or local.hour < RECAP_HOUR):
        return
    settle(rows, now)
    yday = (local - timedelta(days=1)).date()
    ylist = [r for r in rows if parse_t(r["commence"]).astimezone().date() == yday]
    msg = summarize(ylist, "Yesterday", now) + "\n\n" + summarize(rows, "All-time", now)
    msg += "\n\n" + learn(rows, state)
    msg += "\n\n" + credit_line(state, now)
    msg += "\n\n(1st-half + props are judged by CLV only.)"
    notify("RECAP", f"Daily recap - {yday:%a %b %d}", msg)
    print(msg)
    if local.weekday() == 0:   # Mondays: weekly dashboard
        send_dashboard(rows, state, now)
    state["last_recap"] = today


# ---------------------------- main pass ----------------------------
# ---------------------------- situation context (free ESPN data) ----------------------------
ESPN = {"basketball_nba": "basketball/nba", "americanfootball_nfl": "football/nfl",
        "icehockey_nhl": "hockey/nhl"}
CTX_DAYS = {"basketball_nba": 10, "americanfootball_nfl": 15, "icehockey_nhl": 10}


def nick(team):
    return team.lower().split()[-1] if team else ""


ESPN_SEEN = {"events": 0, "final": 0, "err": "", "nba_cdn": 0}
NBA_SCHED = {}


def _score(v):
    if isinstance(v, dict):
        v = v.get("value", v.get("displayValue"))
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def espn_day(sport, day, state):
    """Finished games on one past date. Cached only once every game that day is final."""
    cache = state.setdefault("espn", {})
    key = f"v2|{sport}|{day}"
    if key in cache:
        return cache[key]
    data, _ = http_json(f"https://site.api.espn.com/apis/site/v2/sports/{ESPN[sport]}"
                        f"/scoreboard?dates={day.replace('-', '')}&limit=100")
    games, unfinished = [], 0
    for ev in data.get("events", []):
        ESPN_SEEN["events"] += 1
        comp = (ev.get("competitions") or [{}])[0]
        stype = ((comp.get("status") or ev.get("status") or {}).get("type") or {})
        if not (stype.get("completed") or stype.get("state") == "post"):
            unfinished += 1
            continue
        t = {}
        for c in comp.get("competitors", []):
            team = c.get("team") or {}
            t[c.get("homeAway")] = (team.get("displayName") or team.get("name") or "",
                                    _score(c.get("score")))
        if "home" in t and "away" in t and None not in (t["home"][1], t["away"][1]):
            games.append([t["home"][0], t["away"][0], t["home"][1], t["away"][1]])
            ESPN_SEEN["final"] += 1
    if not unfinished and (games or not data.get("events")):
        cache[key] = games
    for k in [k for k in cache if not k.startswith("v2|")]:
        del cache[k]                      # drop old-format entries
    if len(cache) > 220:   # keep ~200 days (backtests look further back)
        for k in sorted(cache, key=lambda x: x.split("|")[-1])[:-200]:
            del cache[k]
    return games


def nba_cdn_day(day):
    """Backup score source for NBA: the league's own season schedule file (one download)."""
    if "games" not in NBA_SCHED:
        NBA_SCHED["games"] = {}
        data, _ = http_json("https://cdn.nba.com/static/json/staticData/scheduleLeagueV2.json")
        for gd in (data.get("leagueSchedule") or {}).get("gameDates", []):
            for g in gd.get("games", []):
                if g.get("gameStatus") != 3:
                    continue
                raw = g.get("gameDateEst") or gd.get("gameDate") or ""
                if "/" in raw[:10]:
                    m, d_, y = raw[:10].split("/")
                    raw = f"{y}-{m}-{d_}"
                h, a = g.get("homeTeam") or {}, g.get("awayTeam") or {}
                try:
                    NBA_SCHED["games"].setdefault(raw[:10], []).append(
                        [f"{h['teamCity']} {h['teamName']}", f"{a['teamCity']} {a['teamName']}",
                         float(h["score"]), float(a["score"])])
                except (KeyError, TypeError, ValueError):
                    continue
    return NBA_SCHED["games"].get(day, [])


def final_scores(sport, day, state):
    """Final scores for a past date: ESPN first, NBA.com as a backup."""
    err = ""
    try:
        games = espn_day(sport, day, state)
        if games:
            return games
    except Exception as e:
        err = str(e)[:80]
        ESPN_SEEN["err"] = ESPN_SEEN["err"] or err
    if sport == "basketball_nba":
        try:
            games = nba_cdn_day(day)
            ESPN_SEEN["nba_cdn"] += len(games)
            if games:
                state.setdefault("espn", {})[f"v2|{sport}|{day}"] = games
            return games
        except Exception as e:
            ESPN_SEEN["err"] = (ESPN_SEEN["err"] + f" | NBA.com: {str(e)[:60]}").strip(" |")
    if err:
        raise RuntimeError(err)
    return []


def team_context(sport, state, now):
    """nickname -> {'ago': [days ago of each game], 'form': ['W','L',...]} newest first."""
    if sport not in ESPN:
        return {}
    today = (now - timedelta(hours=5)).date()   # ESPN dates are US Eastern
    info = {}
    for i in range(1, CTX_DAYS[sport] + 1):
        d = (today - timedelta(days=i)).isoformat()
        try:
            games = final_scores(sport, d, state)
        except Exception as e:
            print(f"  (context: ESPN {d} unavailable: {e})")
            continue
        for h, a, hs, as_ in games:
            for team, won in ((h, hs > as_), (a, as_ > hs)):
                t = info.setdefault(nick(team), {"ago": [], "form": []})
                t["ago"].append(i)
                t["form"].append("W" if won else "L")
    return info


def team_status(sport, team, ctx, start, now):
    """Rest + form for one team going into this game."""
    t = ctx.get(nick(team))
    gap = ((start - timedelta(hours=5)).date() - (now - timedelta(hours=5)).date()).days
    if not t or not t["ago"]:
        return {"rest": None, "labels": [], "form": ""}
    rest = gap + min(t["ago"]) - 1          # full days off before this game
    labels = []
    if sport == "basketball_nba":
        if rest == 0:
            labels.append("B2B")
        if sum(1 for a in t["ago"] if gap + a <= 3) >= 2:
            labels.append("3in4")
        if rest >= 2:
            labels.append("rested")
    else:
        if rest <= 5:
            labels.append("short week")
        if rest >= 12:
            labels.append("off bye")
    f5 = t["form"][:5]
    w = f5.count("W")
    if len(f5) >= 4 and w >= len(f5) - 1:
        labels.append("hot")
    if len(f5) >= 4 and w <= 1:
        labels.append("cold")
    return {"rest": rest, "labels": labels, "form": f"{w}-{len(f5) - w}" if f5 else ""}


# ---------------------------- TOP PLAYERS (props) ----------------------------
# Props only for each team's top 2 players, ranked by their sportsbook line
# (NBA: points line, NFL: receptions/yards line). Team comes from ESPN rosters.
PROP_TOP_N = 2
PROP_RANK_BY = {"basketball_nba": ("player_points",),
                "americanfootball_nfl": ("player_receptions", "player_reception_yds",
                                         "player_rush_yds", "player_pass_yds")}


def _walk(node, fn):
    if isinstance(node, dict):
        fn(node)
        for x in node.values():
            _walk(x, fn)
    elif isinstance(node, list):
        for x in node:
            _walk(x, fn)


def team_roster(sport, team, state):
    """Normalized player names on a team today (ESPN), cached for the day."""
    day = datetime.now(timezone.utc).date().isoformat()
    rc = state.get("rosters") or {}
    if rc.get("day") != day:
        rc = {"day": day, "ids": {}, "teams": {}}
        state["rosters"] = rc
    key = f"{sport}|{nick(team)}"
    if key in rc["teams"]:
        return rc["teams"][key]
    try:
        if sport not in rc["ids"]:
            data, _ = http_json(f"https://site.api.espn.com/apis/site/v2/sports/{ESPN[sport]}/teams")
            ids = {}
            _walk(data, lambda d: ids.__setitem__(nick(d["displayName"]), str(d["id"]))
                  if d.get("id") and d.get("displayName") and d.get("abbreviation") else None)
            rc["ids"][sport] = ids
        tid = rc["ids"][sport].get(nick(team))
        if not tid:
            return None
        data, _ = http_json(f"https://site.api.espn.com/apis/site/v2/sports/{ESPN[sport]}"
                            f"/teams/{tid}/roster")
        names = set()
        _walk(data, lambda d: names.add(norm_name(d.get("fullName") or d.get("displayName")))
              if (d.get("fullName") or d.get("displayName")) and ("jersey" in d or "position" in d)
              else None)
        names.discard("")
        rc["teams"][key] = sorted(names) if len(names) >= 5 else None
    except Exception as e:
        print(f"  (roster for {team} unavailable: {e})")
        rc["teams"][key] = None
    return rc["teams"][key]


def top_players(g, sport, fair, state):
    """Set of sportsbook player names allowed for props in this game."""
    line = {}
    for mk in PROP_RANK_BY.get(sport, ()):
        for (m2, side, pt, pl), _ in fair.items():
            if m2 == mk and pl and pt is not None and pl not in line:
                line[pl] = pt
        if line:
            break
    if not line:
        return set()
    ranked = sorted(line, key=lambda p: -line[p])
    rosters = {t: set(team_roster(sport, t, state) or []) for t in (g["home_team"], g["away_team"])}
    if not all(rosters.values()):          # no roster data: top 2N in the whole game
        return set(ranked[:PROP_TOP_N * 2])
    keep = set()
    for names in rosters.values():
        keep |= set([p for p in ranked if norm_name(p) in names][:PROP_TOP_N])
    return keep



def game_context(g, sport, ctx, start, now):
    """(one-line summary, {team: status}) for a game."""
    st = {t: team_status(sport, t, ctx, start, now) for t in (g["away_team"], g["home_team"])}
    parts = []
    for t, s in st.items():
        if s["rest"] is None:
            continue
        bits = [f"{s['rest']}d rest"] + [l for l in s["labels"] if l != "rested"]
        if s["form"]:
            bits.append(f"last {sum(map(int, s['form'].split('-')))} {s['form']}")
        parts.append(f"{t.split()[-1]}: {', '.join(bits)}")
    return " | ".join(parts), st


def bet_tags(k, st, home, away):
    """Tags from the bet's point of view: 'us:B2B', 'opp:hot', 'total:B2B game'..."""
    mk, name, _, player = k
    us = name if mk.startswith(("h2h", "spreads")) else player if mk == "team_totals" else None
    tags = []
    if us in st:
        opp = away if us == home else home
        tags += [f"us:{l}" for l in st[us]["labels"]]
        tags += [f"opp:{l}" for l in st.get(opp, {"labels": []})["labels"]]
        if "rested" in st[us]["labels"] and "B2B" in st.get(opp, {"labels": []})["labels"]:
            tags.append("rest edge")
    elif mk.startswith("totals"):
        labs = [l for s in st.values() for l in s["labels"]]
        if "B2B" in labs:
            tags.append("total:B2B game")
        if labs.count("hot") == 2:
            tags.append("total:both hot")
    return tags


def process_game(g, sport, cfg, kal, rows, state, now, hits, pool=None, ctx=None, board=None):
    start = parse_t(g["commence_time"])
    fair, prices = analyze(g)
    sig = cfg.get("sigma")
    game = f"{g['away_team']} @ {g['home_team']}"
    when = start.astimezone().strftime("%a %I:%M %p")
    print(f"\n  {game}  ({when})")
    ctxline, st = game_context(g, sport, ctx or {}, start, now)
    if ctxline:
        print(f"    context: {ctxline}")
    if not fair:
        print("    no lines yet")
    burst = False

    props = []
    for k, (p, from_sharp) in sorted(fair.items(), key=lambda x: (x[0][0], x[0][3], -x[1][0])):
        if k not in prices:
            continue          # e.g. first-TD "No" side: Kalshi-only, no sportsbook price
        fk = f"{g['id']}|{k}"
        first = state["first"].setdefault(fk, p)
        last = state["last"].get(fk, p)
        state["last"][fk] = p
        if k[0] in ("h2h", "spreads", "totals") and abs(p - last) >= BURST_MOVE:
            burst = True
            print(f"    !! sharp jump on {label(k)}: {last:.1%} -> {p:.1%}")
        move = p - first
        best = None
        for book, odds in prices[k]:
            if book == SHARP or (ALERT_BOOKS and book not in ALERT_BOOKS):
                continue
            tier, ev = grade(p, from_sharp, odds, move)
            if best is None or ev > best["ev"]:
                best = dict(tier=tier, k=k, book=book, odds=odds, p=p, sharp=from_sharp,
                            ev=ev, move=move)
        if not best:
            continue
        if best["tier"]:   # apply what the bot has learned about this segment
            adj, off = learned(state, seg_of(sport, best["tier"], k[0]))
            if off or best["ev"] < tier_min(best["tier"], from_sharp) + adj:
                best["tier"] = None
        mv = f"  move {move*100:+.1f}pt" if abs(move) >= 0.01 else ""
        line = (f"    {'>> ' + best['tier'] + ' ' if best['tier'] else ''}{label(k)}: "
                f"best {fmt(best['odds'])} @ {best['book']} | fair {fmt(to_american(p))}"
                f"{' (PIN)' if from_sharp else ''} | edge {best['ev']:+.1%}{mv}")
        if not KALSHI_ONLY:   # Kalshi-only: keep the screen to Kalshi lines
            (props.append((best["ev"], line)) if k[0].startswith("player") else print(line))
        if best["tier"] and not KALSHI_ONLY:
            hits.append(dict(best, eid=g["id"], game=game, when=when, start=start,
                             sport=sport, commence=g["commence_time"],
                             extra=k[0] not in ("h2h", "spreads", "totals"),
                             ctx=ctxline, tags=bet_tags(k, st, g["home_team"], g["away_team"])))
    if props:
        props.sort(reverse=True)
        print(f"    -- star props ({len(props)} lines) --")
        for i, (ev, line) in enumerate(props):
            if i < 5 or ">>" in line:
                print(line)

    # Kalshi: winners + spread/total/team-total ladders
    kshow, know, top = [], {}, None
    for k, a, lab in kalshi_contracts(kal, g, start):
        per = k[0].partition("_")[2]
        if per in PERIODS and per not in (cfg.get("kalshi_periods") or ()):
            continue                      # period not turned on for this sport
        if k[0] == "player_1st_td":
            k = resolve_player(k, fair)
            if not k:
                continue
        elif k[0].startswith("player"):
            k = resolve_player(k, fair)   # Kalshi name -> sportsbook name
            if not k:
                continue                  # no sportsbook line for this player yet
            if top is None:
                top = top_players(g, sport, fair, state)
                if top:
                    print(f"    props limited to: {', '.join(sorted(top))}")
            if k[3] not in top:
                continue                  # not one of his team's top 2
        know[k] = a
        f = fair_for(k, fair, sig)
        if not f:
            continue
        p, from_sharp, modeled = f
        tie = period_tie(sport, k[0])
        if tie is None:
            continue                      # NFL quarter/half winners: too many ties to price
        p *= 1 - tie
        if DOG_ONLY and not is_dog(k, p, fair):
            continue                      # dog mode: favorites and totals skipped
        cost = kalshi_cost(a)
        ev = p / cost - 1
        if k[0] == "player_1st_td":
            need = FIRST_TD_MIN_EV
        elif k[0].startswith("player"):
            need = (PROP_MODEL_EV if modeled else KALSHI_MIN_EV) + (0 if from_sharp else NO_SHARP_PENALTY)
        else:
            need = (cfg.get("model_ev", 0.04) if modeled
                    else KALSHI_MIN_EV + (0 if from_sharp else NO_SHARP_PENALTY))
        adj, off = learned(state, seg_of(sport, "KALSHI", k[0], modeled))
        hit = ev >= need + adj and not off
        if (pool is not None and not modeled and k[0] in ("h2h", "spreads", "totals")
                and COMBO_LEG_MIN_P <= p <= COMBO_LEG_MAX_P and ev >= -0.06):
            pool.append(dict(k=k, p=p, ev=ev, lab=lab, eid=g["id"], game=game, when=when,
                             start=start, sport=sport, commence=g["commence_time"]))
        if board is not None and start > now:
            board.append(dict(ev=ev, lab=lab, a=a, p=p, modeled=modeled, game=game,
                              when=when, start=start, hit=hit))
        kshow.append((ev, f"    {'>> KALSHI ' if hit else ''}Kalshi {lab}: {a*100:.0f}c "
                          f"(+fee {cost*100:.1f}c) | fair {p*100:.1f}c"
                          f"{' (model)' if modeled else ''} | edge {ev:+.1%}"))
        if hit:
            hits.append(dict(tier="KALSHI", k=k, book="kalshi", odds=to_american(cost), p=p,
                             sharp=from_sharp, ev=ev, move=0.0, eid=g["id"], game=game,
                             when=when, start=start, sport=sport, commence=g["commence_time"],
                             extra=k[0] == "team_totals" or k[0].startswith("player"),
                             klabel=lab, kprice=a,
                             modeled=modeled, ctx=ctxline,
                             tags=bet_tags(k, st, g["home_team"], g["away_team"])))
    if kshow:
        kshow.sort(reverse=True)
        print(f"    -- Kalshi ({len(kshow)} contracts priced, best shown) --")
        for i, (ev, line) in enumerate(kshow):
            if i < 3 or ">>" in line:
                print(line)

    # CLV: keep updating fair on open paper bets until the game starts
    for r in rows:
        if r["event_id"] == g["id"]:
            f = fair_for(row_key(r), fair, sig)
            if f and r.get("book") == "kalshi" and period_tie(sport, r["market"]):
                f = (f[0] * (1 - period_tie(sport, r["market"])),) + tuple(f[1:])
            if f:
                r["close_fair_prob"] = f"{f[0]:.4f}"
                r["clv"] = f"{f[0] * dec(float(r['odds'])) - 1:.4f}"
                r["close_at"] = now.isoformat(timespec="minutes")
            # Kalshi's own market price: what this contract costs now vs. what we paid
            if r.get("book") == "kalshi" and r.get("k_entry") and row_key(r) in know:
                r["k_close"] = f"{know[row_key(r)]:.2f}"
                r["k_close_at"] = now.isoformat(timespec="minutes")
    return burst


def fire(h, rows, now):
    k = h["k"]
    stake = stake_for(h["p"], h["odds"])
    why = {"SOLID": "Priced better than the sharp line.",
           "STEAL": "Long price paying way more than it should.",
           "SHARP DOG": "Sharp line moving toward this underdog.",
           "KALSHI": "Kalshi contract cheaper than fair after fees."}[h["tier"]]
    src = "Pinnacle" if h["sharp"] else "book consensus"
    if h["tier"] == "KALSHI":
        title = f"{dog_tag(h)}KALSHI: {h['klabel']} @ {h['kprice']*100:.0f}c ({h['ev']:+.1%})"
        body = (f"{h['game']} - {h['when']}\nBuy on Kalshi with a LIMIT order at "
                f"{h['kprice']*100:.0f}c or less.\n{why}\nFair: {h['p']*100:.1f}c via {src}")
        if DOG_ONLY:
            pays = to_american(kalshi_cost(h["kprice"]))
            body += (f"\nPays {fmt(pays)} - wins about {h['p']:.0%} of the time. "
                     f"Expect losing streaks; the edge shows up over many bets.")
    else:
        title = f"{h['tier']}: {label(k)} {fmt(h['odds'])} ({h['ev']:+.1%})"
        body = (f"{h['game']} - {h['when']}\nBet at: {h['book']}\n{why}\n"
                f"Fair: {fmt(to_american(h['p']))} ({h['p']:.1%}) via {src}")
    if abs(h["move"]) >= 0.01:
        body += f"\nSharp move: {h['move']*100:+.1f} pts"
    if h.get("ctx"):
        body += f"\nContext: {h['ctx']}"
    if h.get("tags"):
        body += f"\nTags: {', '.join(h['tags'])}"
    backed = backtest_match(h, h["game"].split(" @ ")[-1])
    if backed:
        body += f"\nBacktest-backed: {backed}"
    notify(h["tier"], title, body + f"\nPaper stake: ${stake}")
    rows.append({"logged_at": now.isoformat(timespec="minutes"), "tier": h["tier"],
                 "sport": h["sport"], "event_id": h["eid"], "game": h["game"],
                 "commence": h["commence"], "market": k[0], "name": k[1],
                 "point": "" if k[2] is None else k[2], "player": k[3], "book": h["book"],
                 "odds": h["odds"], "fair_prob": f"{h['p']:.4f}",
                 "sharp": "Y" if h["sharp"] else "N", "ev": f"{h['ev']:.4f}", "stake": stake,
                 "close_fair_prob": f"{h['p']:.4f}", "clv": f"{h['ev']:.4f}",
                 "k_entry": f"{h['kprice']:.2f}" if h.get("kprice") else "",
                 "modeled": "Y" if h.get("modeled") else "N",
                 "tags": ";".join(h.get("tags") or [])})


DOG_SPREAD_MAX_P = 0.75   # +points bets safer than this aren't "dog" bets


def is_dog(k, p, fair=None):
    """Underdog side? Moneyline under 50% to win, or the moneyline underdog getting
    points on the spread / puck line (not huge cushions that win 80%+ of the time)."""
    mk, team, point, _ = k
    if p < DOG_MIN_P:
        return False
    if mk.startswith("h2h"):
        return p < 0.5 and team != "Draw"
    if mk.startswith("spreads"):
        if point is None or point <= 0 or p > DOG_SPREAD_MAX_P:
            return False
        ml = (fair or {}).get(("h2h", team, None, ""))
        return ml is None or ml[0] < 0.5
    return False


def dog_tag(h):
    """Title tag for underdog alerts."""
    if not DOG_ONLY:
        return ""
    if h["k"][0].startswith("h2h"):
        return "LONGSHOT DOG " if h["p"] < LONGSHOT_P else "DOG "
    return "DOG +PTS "


def build_combo(pool, state, rows, now):
    """Pick the best Kalshi leg from each of COMBO_LEGS different games (different games =
    independent, so the fair price is just the legs multiplied together) and say
    the most you should pay for that Combo."""
    if not COMBO_ON or not pool:
        return
    best = {}
    for c in pool:
        if c["start"] > now and (c["eid"] not in best or c["ev"] > best[c["eid"]]["ev"]):
            best[c["eid"]] = c
    day = now.astimezone().date().isoformat()
    sent = state.setdefault("combos", {})
    if len(sent.get(day, [])) >= COMBO_PER_DAY:
        return
    import itertools
    cands = sorted(best.values(), key=lambda c: -c["ev"])[:10]
    pick = None
    for legs in sorted(itertools.combinations(cands, COMBO_LEGS),
                       key=lambda ls: -sum(l["ev"] for l in ls)):
        if min(l["start"] for l in legs) - now > timedelta(hours=COMBO_HOURS):
            continue
        key = "|".join(sorted(f"{l['eid']}~{l['k']}" for l in legs))
        if any(key in v for v in sent.values()):
            continue
        p = 1.0
        for l in legs:
            p *= l["p"]
        target = p / (1 + COMBO_MIN_EV)           # most you should pay incl. fees
        a = target
        for _ in range(30):
            a = target - KALSHI_FEE * a * (1 - a)
        maxc = int(a * 100) / 100
        if maxc < 0.03:
            continue
        odds = to_american(kalshi_cost(maxc))
        if odds >= COMBO_MIN_ODDS:                # pays +250 or better
            pick = (legs, key, p, maxc, odds)
            break
    if not pick:
        return
    legs, key, p, maxc, odds = pick
    stake = stake_for(p, odds)
    lines = "\n".join(f"{i}) {l['lab']}  [{l['game']}, {l['when']}]"
                      for i, l in enumerate(legs, 1))
    notify("COMBO", f"{'DOG ' if DOG_ONLY else ''}{COMBO_LEGS}-LEG COMBO: fair {p:.1%} ({fmt(to_american(p))}) - pay {maxc*100:.0f}c or less",
           f"{lines}\n\nBuild this as a Combo on Kalshi. Only accept a quote of "
           f"{maxc*100:.0f}c or less (fair {p*100:.1f}c, {COMBO_MIN_EV:.0%} edge after fees). "
           f"Quoted higher? Skip it.\nHits about {p:.0%} of the time.\nPaper stake: ${stake}")
    sent.setdefault(day, []).append(key)
    for d in sorted(sent)[:-14]:
        del sent[d]
    rows.append({"logged_at": now.isoformat(timespec="minutes"), "tier": "COMBO",
                 "sport": "+".join(sorted({"tennis" if l["sport"].startswith("tennis")
                                           else l["sport"].split("_")[-1] for l in legs})),
                 "event_id": "combo", "game": " / ".join(l["game"] for l in legs),
                 "commence": max(l["commence"] for l in legs), "market": "combo",
                 "name": " + ".join(l["lab"] for l in legs), "point": "", "player": "",
                 "book": "kalshi", "odds": odds, "fair_prob": f"{p:.4f}", "sharp": "Y",
                 "ev": f"{COMBO_MIN_EV:.4f}", "stake": stake,
                 "legs": json.dumps([[l["sport"], l["eid"], *l["k"]] for l in legs])})


BOARD_HOUR = 12   # local time: send the daily markets board after this hour


def send_board(board, state, now):
    """Once a day: the Kalshi prices closest to (or better than) fair across every
    game today - including ones below your alert cutoff - so you can see the market."""
    local = now.astimezone()
    today = local.date().isoformat()
    if local.hour < BOARD_HOUR or state.get("board_day") == today:
        return
    soon = [b for b in board if b["start"] - now <= timedelta(hours=12)]
    if not soon:
        return
    soon.sort(key=lambda b: -b["ev"])
    picked, per_game = [], {}
    for b in soon:
        if per_game.get(b["game"], 0) >= 2:
            continue
        per_game[b["game"]] = per_game.get(b["game"], 0) + 1
        picked.append(b)
        if len(picked) == 8:
            break
    lines = [f"{'>> ' if b['hit'] else ''}{b['lab']} {b['a']*100:.0f}c | fair {b['p']*100:.1f}c"
             f"{' (model)' if b['modeled'] else ''} | {b['ev']:+.1%}\n   {b['game']}, {b['when']}"
             for b in picked]
    notify("BOARD", f"Markets board - {len(soon)} Kalshi prices checked",
           "Closest-to-value Kalshi prices today (>> = alert-worthy):\n\n" + "\n".join(lines)
           + "\n\nBelow-cutoff prices are info only, not bets.")
    state["board_day"] = today


def tag_table(rows):
    tags = {}
    for r in rows:
        s = row_score(r)
        if s is None:
            continue
        for t in (r.get("tags") or "").split(";"):
            if t:
                tags.setdefault(t, []).append(s)
    if not tags:
        return "By situation tag: no tagged bets measured yet."
    out = ["By situation tag (needs 25+ bets before it means much):"]
    for t, v in sorted(tags.items(), key=lambda x: -len(x[1])):
        out.append(f"  {t:<18} {len(v):>3} measured  avg CLV {sum(v)/len(v):+.2%}")
    return "\n".join(out)


def dashboard_html(rows, state, now):
    """One self-contained page: P/L curve + CLV by alert type, segment and situation."""
    import html as H
    graded = sorted([r for r in rows if r.get("result") in ("W", "L", "P")],
                    key=lambda r: r["commence"])
    pts, run = [0.0], 0.0
    for r in graded:
        run += float(r.get("profit") or 0)
        pts.append(run)
    w, h, pad = 640, 220, 30
    lo, hi = min(pts + [0]), max(pts + [0])
    span = (hi - lo) or 1
    xy = [(pad + i * (w - 2 * pad) / max(len(pts) - 1, 1),
           h - pad - (p - lo) * (h - 2 * pad) / span) for i, p in enumerate(pts)]
    zero_y = h - pad - (0 - lo) * (h - 2 * pad) / span
    color = "#2fbf71" if run >= 0 else "#e5484d"
    chart = (f'<svg viewBox="0 0 {w} {h}" width="100%"><line x1="{pad}" x2="{w-pad}" '
             f'y1="{zero_y:.1f}" y2="{zero_y:.1f}" stroke="#555" stroke-dasharray="4 4"/>'
             f'<polyline fill="none" stroke="{color}" stroke-width="3" points="'
             + " ".join(f"{x:.1f},{y:.1f}" for x, y in xy) + '"/>'
             f'<text x="{pad}" y="18" fill="#aaa" font-size="13">${hi:+.2f}</text>'
             f'<text x="{pad}" y="{h-8}" fill="#aaa" font-size="13">${lo:+.2f}</text></svg>')

    def group(keyf):
        g = {}
        for r in rows:
            for k in keyf(r):
                g.setdefault(k, []).append(r)
        out = []
        for k, rs in sorted(g.items(), key=lambda x: -len(x[1])):
            gr = [r for r in rs if r.get("result") in ("W", "L", "P")]
            sc = [s for s in (row_score(r) for r in rs) if s is not None]
            pl = sum(float(r.get("profit") or 0) for r in gr)
            out.append((k, len(rs), sum(r["result"] == "W" for r in gr),
                        sum(r["result"] == "L" for r in gr), pl,
                        (sum(sc) / len(sc)) if sc else None, len(sc)))
        return out

    def table(title, data):
        trs = "".join(
            f"<tr><td>{H.escape(k)}</td><td>{n}</td><td>{wn}-{ln}</td>"
            f"<td class='{'g' if pl >= 0 else 'r'}'>${pl:+.2f}</td>"
            f"<td class='{'g' if (c or 0) > 0 else 'r' if c is not None else ''}'>"
            f"{'' if c is None else f'{c:+.1%}'}</td><td>{m}</td></tr>"
            for k, n, wn, ln, pl, c, m in data)
        return (f"<h2>{title}</h2><table><tr><th></th><th>Alerts</th><th>W-L</th>"
                f"<th>P/L</th><th>Avg CLV</th><th>CLV n</th></tr>{trs}</table>")

    tot_pl = sum(float(r.get("profit") or 0) for r in graded)
    wins = sum(r["result"] == "W" for r in graded)
    losses = sum(r["result"] == "L" for r in graded)
    sc = [s for s in (row_score(r) for r in rows) if s is not None]
    clv = f"{sum(sc)/len(sc):+.2%}" if sc else "n/a"
    recent = "".join(
        f"<tr><td>{H.escape(r['commence'][5:10])}</td><td>{H.escape(r.get('tier',''))}</td>"
        f"<td>{H.escape((r.get('player','') + ' ' + r.get('name','')).strip()[:60])} "
        f"{H.escape(str(r.get('point','')))}</td>"
        f"<td>{H.escape(r.get('result') or '-')}</td></tr>"
        for r in sorted(rows, key=lambda r: r["logged_at"], reverse=True)[:15])
    learn_txt = H.escape(learn(rows, dict(state))).replace("\n", "<br>")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sports bot dashboard</title>
<style>body{{background:#0d1117;color:#e6edf3;font:15px -apple-system,system-ui,sans-serif;
margin:0;padding:16px;max-width:760px}}h1{{font-size:22px;margin:0 0 4px}}
h2{{font-size:16px;margin:22px 0 6px;color:#9da7b3}}.cards{{display:flex;gap:8px;flex-wrap:wrap}}
.card{{background:#161b22;border-radius:12px;padding:10px 14px;flex:1;min-width:120px}}
.card b{{display:block;font-size:20px}}table{{width:100%;border-collapse:collapse;font-size:13px}}
td,th{{padding:6px 4px;border-bottom:1px solid #222;text-align:left}}.g{{color:#2fbf71}}
.r{{color:#e5484d}}.muted{{color:#8b949e;font-size:12px}}</style></head><body>
<h1>Sports bot dashboard</h1><div class="muted">Updated {now.astimezone():%a %b %d, %I:%M %p} - paper results</div>
<div class="cards"><div class="card">Record<b>{wins}-{losses}</b></div>
<div class="card">Paper P/L<b class="{'g' if tot_pl >= 0 else 'r'}">${tot_pl:+.2f}</b></div>
<div class="card">Avg CLV<b>{clv}</b></div><div class="card">Alerts<b>{len(rows)}</b></div></div>
<h2>Paper profit over time</h2>{chart}
{table("By alert type", group(lambda r: [r.get("tier") or "-"]))}
{table("By segment", group(lambda r: [seg_row(r)]))}
{table("By situation tag", group(lambda r: [t for t in (r.get("tags") or "").split(";") if t]))}
<h2>What the bot learned</h2><p>{learn_txt}</p>
<h2>Latest alerts</h2><table><tr><th>Date</th><th>Type</th><th>Bet</th><th>Result</th></tr>{recent}</table>
<p class="muted">CLV = did the price move your way after you bet. It's the best early sign of a real edge;
W-L needs 100+ bets to mean much.</p></body></html>"""


def send_dashboard(rows, state, now):
    page = dashboard_html(rows, state, now).encode()
    if NTFY_TOPIC.startswith("PASTE"):
        with open("dashboard.html", "wb") as f:
            f.write(page)
        print("Dashboard saved to dashboard.html")
        return
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}", data=page, method="PUT",
        headers={"Title": "Sports bot dashboard", "Filename": "dashboard.html",
                 "Tags": TAGS["DASH"],
                 "Message": "Tap the attachment to open your results dashboard."})
    try:
        urllib.request.urlopen(req, timeout=20)
        print("Dashboard sent.")
    except Exception as e:
        print("dashboard send failed:", e)


def active_keys(prefix, state, now):
    """Odds API sport keys live right now that start with prefix (free call, hourly)."""
    c = state.setdefault("active_keys", {})
    hit = c.get(prefix)
    if hit and now.timestamp() - hit["t"] < 3600:
        return hit["keys"]
    try:
        data, _ = http_json(f"{ODDS}?apiKey={ODDS_API_KEY}")
        keys = [x["key"] for x in data if x.get("key", "").startswith(prefix)
                and x.get("active") and not x.get("has_outrights")]
    except Exception as e:
        print(f"  ({prefix} list unavailable: {e})")
        keys = (hit or {}).get("keys", [])
    c[prefix] = {"t": now.timestamp(), "keys": keys}
    return keys


SOON_HOURS = 6   # soccer/tennis: only buy odds when a match starts within this window


def starts_soon(sport, now):
    """Free check (the events list costs no credits): any match in the next SOON_HOURS?"""
    try:
        q = urllib.parse.urlencode({"apiKey": ODDS_API_KEY, "commenceTimeFrom": iso(now),
                                    "commenceTimeTo": iso(now + timedelta(hours=SOON_HOURS))})
        data, _ = http_json(f"{ODDS}/{sport}/events?{q}")
        return bool(data)
    except Exception as e:
        print(f"  {sport}: events list unavailable ({e})")
        return False


def sport_list(state, now):
    """(odds_api_key, cfg) pairs to check this pass. Soccer/tennis are checked at most
    every `every_min` minutes (they're many leagues/tournaments - saves credits)."""
    out, last = [], state.setdefault("last_fetch", {})
    for name, cfg in SPORTS.items():
        if cfg.get("every_min"):
            due = now.timestamp() - last.get(name, 0) >= cfg["every_min"] * 60 - 30
            if not due:
                continue
            last[name] = now.timestamp()
        if cfg.get("odds_prefix"):
            keys = active_keys(cfg["odds_prefix"], state, now)
        else:
            keys = cfg.get("odds_keys") or (name,)
        out += [(k, cfg) for k in keys]
    return out


def run_pass():
    state = load_state()
    alerted = set(state["alerted"])
    global SYSTEMS
    SYSTEMS = state.get("systems") if isinstance(state.get("systems"), dict) else {}
    rows = load_rows()
    now = datetime.now(timezone.utc)
    next_tip, left, burst, hits, pool, board = None, None, False, [], [], []
    print(f"\n######## {now.astimezone():%a %I:%M %p} ########")

    for sport, cfg in sport_list(state, now):
        if cfg.get("every_min") and not starts_soon(sport, now):
            continue          # no match in the next few hours: don't pay for odds
        try:
            games, left = fetch_games(sport, cfg["game"], now)
        except Exception as e:
            print(f"{sport}: skipped ({e})")
            continue
        games = [g for g in games if parse_t(g["commence_time"]) > now]
        if not games:
            continue
        kal, kc = load_kalshi(cfg, state)
        ctx = team_context(sport, state, now)
        print(f"\n===== {sport}: {len(games)} games | Kalshi {kc} | credits left {left} =====")
        if KALSHI_ONLY:   # only what Kalshi lists: team totals + player props
            parts = ["team_totals"] if "team_totals" in (cfg.get("period") or "") else []
            if cfg.get("kalshi_props") and kc.get("prop"):   # Kalshi has props today
                have = {mk for _, mk in prop_series(cfg["kalshi_props"], state)}
                # only pay for the sportsbook prop markets Kalshi actually lists
                parts += [m for m in cfg.get("props", "").split(",") if m in have]
            extra = ",".join(x for x in parts if x)
        else:
            extra = ",".join(x for x in (cfg.get("period"), cfg.get("props")) if x)
        if extra and over_budget(state, left, now):
            print(f"  (daily credit budget of {DAILY_BUDGET} reached: skipping props/team totals)")
            extra = ""
        for g in sorted(games, key=lambda g: g["commence_time"]):
            start = parse_t(g["commence_time"])
            next_tip = start if next_tip is None else min(next_tip, start)
            gextra = extra
            if ((cfg.get("kalshi_periods") or cfg.get("first_td")) and KALSHI_ONLY and start - now <= timedelta(hours=NEAR_TIP_HOURS)
                    and not over_budget(state, left, now)):
                # only buy quarter/half odds for markets Kalshi lists for this game
                allowed = cfg.get("kalshi_periods") or ()
                pm = sorted({k[0] for k, _, _ in kalshi_contracts(kal, g, start)
                             if (k[0].partition("_")[2] in allowed
                                 and period_tie(sport, k[0]) is not None)
                             or k[0] == "player_1st_td"})
                gextra = ",".join(x for x in [extra] + pm if x)
            if gextra and start - now <= timedelta(hours=NEAR_TIP_HOURS):
                try:
                    data, l2 = fetch_extra(sport, g["id"], gextra, now)
                    left = l2 or left
                    merge_books(g, data)
                except Exception as e:
                    print(f"  {g['away_team']} @ {g['home_team']}: no 1H/props yet ({e})")
            burst |= process_game(g, sport, cfg, kal, rows, state, now, hits, pool, ctx, board)
        if left is not None and int(float(left)) < MIN_CREDITS:
            record_credits(state, left, now)
            today = now.astimezone().date().isoformat()
            if state.get("low_warned") != today:
                notify("INFO", "Sports bot paused", f"Only {left} API credits left. "
                       "Upgrade the Odds API plan or wait for the monthly reset.")
                state["low_warned"] = today
            state["next_run"] = iso(now + timedelta(hours=6))
            save_rows(rows)
            save_state(state, alerted)
            sys.exit(0)

    # confirmation: alert only when an edge survives CONFIRM_PASSES checks
    pending, new_pending = state["pending"], {}
    suspect = [h for h in hits if h["ev"] > MAX_REAL_EDGE]
    if suspect:
        print(f"\n  ?? ignored {len(suspect)} 'edges' over {MAX_REAL_EDGE:.0%} (bad data, "
              f"not real value). Run --kalshi-debug and send a screenshot.")
    hits = [h for h in hits if h["ev"] <= MAX_REAL_EDGE]
    # ONE alert per game per bet type: Kalshi lists a ladder of lines (wins by
    # 1.5+, 2.5+, 3.5+...) that win or lose together, so keep only the best rung.
    best = {}
    for h in hits:
        mk, _, _, player = h["k"]
        if h["tier"] == "KALSHI":
            # one per game per bet type; props: one per player per stat
            h["gkey"] = (f"{h['eid']}|KALSHI|{mk}|"
                         f"{player if mk == 'team_totals' or mk.startswith('player') else ''}")
        else:
            h["gkey"] = f"{h['eid']}|{h['k']}|"
        if h["gkey"] not in best or h["ev"] > best[h["gkey"]]["ev"]:
            best[h["gkey"]] = h
    if len(best) < len(hits):
        print(f"  (kept best line per game: {len(hits)} -> {len(best)} candidates)")
    hits = list(best.values())
    for h in hits:
        key = h["gkey"]
        if key in alerted or key in new_pending:
            continue
        if h["tier"] == "KALSHI":   # already alerted a rung of this game earlier?
            mk = h["k"][0]
            if any(a.startswith(f"{h['eid']}|('{mk}',") and a.endswith("|kalshi")
                   for a in alerted):
                continue
        count = pending.get(key, 0) + 1
        soon = (h["start"] - now) <= timedelta(minutes=CONFIRM_SKIP_MIN)
        if count >= CONFIRM_PASSES or soon:
            alerted.add(key)
            fire(h, rows, now)
        else:
            new_pending[key] = count
            burst = True
            if h["extra"]:
                FORCE_REFRESH.add(h["eid"])
            print(f"  (pending confirm) {h['tier']} {label(h['k'])} edge {h['ev']:+.1%}")
    state["pending"] = new_pending

    build_combo(pool, state, rows, now)
    send_board(board, state, now)
    if left is not None:
        record_credits(state, left, now)
    recap(rows, state, now)
    save_rows(rows)
    save_state(state, alerted)
    return next_tip, burst


def sleep_minutes(next_tip, burst):
    if burst:
        return BURST_MIN
    if next_tip is None:
        return 120
    mins = (next_tip - datetime.now(timezone.utc)).total_seconds() / 60
    return 10 if mins <= 90 else 30 if mins <= 360 else 120


def report():
    rows = load_rows()
    now = datetime.now(timezone.utc)
    if not rows:
        print("No paper bets yet.")
        return
    settle(rows, now)
    save_rows(rows)
    print(summarize(rows, "ALL-TIME", now))
    for col in ("sport", "book"):
        groups = {}
        for r in rows:
            groups.setdefault(r.get(col) or "-", []).append(r)
        print(f"\nBy {col}:")
        for g, rs in sorted(groups.items(), key=lambda x: -len(x[1])):
            print("  " + summarize(rs, g, now).replace("\n", "\n  "))
    st = load_state()
    print("\n" + segment_table(rows))
    print("\n" + tag_table(rows))
    print("\n" + learn(rows, st))
    print("\n" + calibration(rows))
    save_state(st, set(st["alerted"]))
    print("\n" + credit_line(st, now))
    print("\nPositive avg CLV over 100+ bets = a real edge. Under 100 = still noise.")


# ---------------------------- BACKTESTER ("Systems") ----------------------------
# Tests situation ideas on past games against the SHARP line (Pinnacle):
# "did teams in this spot win more often than the sharp price said?"
# Uses historical odds (paid Odds API plans): ~30 credits per day tested.
BT_MAX_DAYS = 90
BT_PASS_N, BT_PASS_Z = 40, 2.0


def system_keys(k, p, tags, home):
    """Which 'systems' a bet belongs to, e.g. 'ML dog', 'ML dog & opp:B2B'."""
    mk, name, point, _ = k
    if mk == "h2h":
        base = f"ML {'fav' if p > 0.5 else 'dog'}"
    elif mk == "spreads":
        base = f"Spread {'fav' if (point or 0) < 0 else 'dog'}"
    elif mk == "totals":
        base = f"Total {name}"
    else:
        return []
    keys = [base]
    if mk in ("h2h", "spreads"):
        keys.append(f"{base} ({'home' if name == home else 'road'})")
    keys += [f"{base} & {t}" for t in tags]
    return keys


SYSTEMS = {}   # sport -> passing systems, loaded from state each pass


def backtest_match(h, home):
    """Name the passing backtest system this live bet belongs to, if any."""
    mine = SYSTEMS.get(h.get("sport"), [])
    if not mine:
        return ""
    keys = set(system_keys(h["k"], h["p"], h.get("tags") or [], home))
    hits = [s for s in mine if s["key"] in keys]
    if not hits:
        return ""
    s = max(hits, key=lambda s: s["z"])
    return f"{s['key']} ({s['edge']:+.1%} vs sharp over {s['n']} past bets)"


def backtest(sport, days):
    st = load_state()
    now = datetime.now(timezone.utc)
    today = (now - timedelta(hours=5)).date()
    nfl = sport == "americanfootball_nfl"
    dates = []
    for i in range(1, days + 1):
        d = today - timedelta(days=i)
        if nfl and d.weekday() not in (0, 3, 5, 6):   # NFL plays Mon/Thu/Sat/Sun
            continue
        dates.append(d)
    print(f"Backtesting {sport} over {len(dates)} game days "
          f"(~{len(dates) * 30} credits)...")
    bets, left, first_left = [], None, None
    diag = {"days_ok": 0, "errors": 0, "err": "", "games": 0, "scored": 0, "sharp": 0,
            "consensus": 0, "no_scores": 0}
    for n_day, d in enumerate(dates):
        try:
            finals = final_scores(sport, d.isoformat(), st)
        except Exception as e:
            print(f"  {d}: scores unavailable ({e})")
            finals = []
        if not finals:   # no final scores -> don't pay for that day's odds
            diag["no_score_days"] = diag.get("no_score_days", 0) + 1
            if n_day >= 2 and not diag["days_ok"]:
                print("  no final scores for 3 days - stopping before spending credits")
                break
            continue
        hour = 16 if ((nfl or sport == "icehockey_nhl") and d.weekday() in (5, 6)) else 22
        snap = datetime(d.year, d.month, d.day, hour, tzinfo=timezone.utc)
        q = urllib.parse.urlencode({
            "apiKey": ODDS_API_KEY, "bookmakers": BOOKMAKERS, "markets": "h2h,spreads,totals",
            "oddsFormat": "american", "date": iso(snap)})
        try:
            data, l2 = http_json(f"https://api.the-odds-api.com/v4/historical/sports/"
                                 f"{sport}/odds?{q}")
            left = l2 or left
            first_left = first_left if first_left is not None else l2
        except Exception as e:
            msg = str(e)
            try:
                msg += " " + e.read().decode()[:150]
            except Exception:
                pass
            print(f"  {d}: historical odds unavailable ({msg})")
            diag["errors"] += 1
            diag["err"] = diag["err"] or msg
            if diag["errors"] >= 3 and diag["days_ok"] == 0:
                break   # the endpoint is refusing us - stop before wasting time
            continue
        diag["days_ok"] += 1
        events = data.get("data", []) if isinstance(data, dict) else []
        ctx = team_context(sport, st, snap)
        for ev in events:
            start = parse_t(ev["commence_time"])
            if not (snap < start < snap + timedelta(hours=14)):
                continue
            diag["games"] += 1
            score = next(({ev["home_team"]: hs, ev["away_team"]: as_}
                          for h, a, hs, as_ in finals
                          if nick(h) == nick(ev["home_team"]) and nick(a) == nick(ev["away_team"])),
                         None)
            if not score:
                diag["no_scores"] += 1
                if not diag.get("ex"):
                    diag["ex"] = (f"odds: {ev['away_team']} @ {ev['home_team']}; ESPN: "
                                  + (f"{finals[0][1]} @ {finals[0][0]}" if finals else "none"))
                continue
            diag["scored"] += 1
            fair, _ = analyze(ev)
            has_sharp = any(fs for (mk, *_), (_, fs) in fair.items())
            diag["sharp" if has_sharp else "consensus"] += 1
            _, stt = game_context(ev, sport, ctx, start, snap)
            for k, (p, fs) in fair.items():
                if k[0] not in ("h2h", "spreads", "totals") or (has_sharp and not fs):
                    continue   # Pinnacle when it has the game, else the book average
                row = {"market": k[0], "name": k[1],
                       "point": "" if k[2] is None else k[2], "player": k[3]}
                res = grade_row(row, score, ev)
                if res == "P":
                    continue
                tags = bet_tags(k, stt, ev["home_team"], ev["away_team"])
                for sk in system_keys(k, p, tags, ev["home_team"]):
                    bets.append((sk, p, res == "W"))
        # safety: odds are coming back but nothing matches final scores -> stop paying
        if n_day >= 2 and diag["games"] and not diag["scored"]:
            print("  games found but none matched ESPN scores - stopping early")
            break
    try:
        used = int(float(first_left)) - int(float(left)) + 30 if first_left and left else None
    except (TypeError, ValueError):
        used = None
    diag_line = (f"\nCheck: {diag['days_ok']} days of odds, {diag['games']} games, "
                 f"{diag['scored']} matched to final scores ({diag['sharp']} Pinnacle, "
                 f"{diag['consensus']} book avg), {diag['no_scores']} missing scores"
                 + (f", {diag['errors']} odds errors: {diag['err'][:120]}" if diag['errors'] else "")
                 + f"\nScores: ESPN {ESPN_SEEN['events']} listed/{ESPN_SEEN['final']} final, "
                   f"NBA.com {ESPN_SEEN['nba_cdn']}, days with no scores {diag.get('no_score_days', 0)}"
                 + (f"\nScore error: {ESPN_SEEN['err'][:140]}" if ESPN_SEEN['err'] else "")
                 + (f" (e.g. {diag['ex']})" if diag.get("ex") else "")
                 + (f"\nCredits used: ~{used}, left: {left}" if used is not None else ""))
    print(diag_line)
    if left is not None:
        record_credits(st, left, now)
    systems = {}
    for sk, p, won in bets:
        systems.setdefault(sk, []).append((p, won))
    rows = []
    for sk, v in systems.items():
        n = len(v)
        exp = sum(p for p, _ in v)
        act = sum(1 for _, w in v if w)
        var = sum(p * (1 - p) for p, _ in v) or 1
        z = (act - exp) / var ** 0.5
        roi = sum(((1 - p) / p) if w else -1 for p, w in v) / n
        rows.append((sk, n, act / n, exp / n, z, roi))
    rows.sort(key=lambda r: -r[4])
    tested = len([r for r in rows if r[1] >= BT_PASS_N])
    passed = [r for r in rows if r[1] >= BT_PASS_N and r[4] >= BT_PASS_Z]
    lines = [f"{'PASS ' if r in passed else ''}{r[0]}: {r[1]} bets, won {r[2]:.0%} vs sharp "
             f"{r[3]:.0%} ({r[2]-r[3]:+.1%}), z {r[4]:+.1f}, ROI at fair {r[5]:+.1%}"
             for r in rows if r[1] >= 15]
    print("\n".join(lines) or "No systems with 15+ bets.")
    if not isinstance(st.get("systems"), dict):
        st["systems"] = {}
    st["systems"][sport] = [{"key": r[0], "n": r[1], "edge": r[2] - r[3], "z": r[4]}
                            for r in passed]
    st.setdefault("systems_info", {})[sport] = {"days": days, "when": now.isoformat(timespec="minutes"),
                          "tested": tested}
    save_state(st, set(st["alerted"]))
    top = [l for l in lines[:6]]
    warn = (f"\n{tested} systems had {BT_PASS_N}+ bets. By pure chance about "
            f"{max(1, round(tested * 0.023))} could pass, so treat PASS as 'worth watching live'.")
    notify("INFO", f"Backtest {sport.split('_')[-1].upper()} {days}d: {len(passed)} passed",
           ("Best systems vs the sharp line:\n" + "\n".join(top) if top
            else "Not enough games to judge.") + warn + diag_line)


def kalshi_debug():
    """Print raw Kalshi fields so we can see how contracts are worded/priced."""
    st = {}
    for sport, cfg in SPORTS.items():
        if cfg.get("kalshi_prefix"):
            pf = period_series(cfg["kalshi_prefix"], st)
            print(f"\n##### {sport} quarter/period/first-TD series found: "
                  f"{pf or 'NONE (checked inside game markets too)'}")
            for series, kind, per in pf[:3]:
                try:
                    evs = kalshi_events(series)
                    print(f"  {series} ({kind} {per}): {len(evs)} open events")
                    for ev in evs[:1]:
                        for m in (ev.get("markets") or [])[:2]:
                            print(f"    - {ev.get('title')} | yes_sub='{m.get('yes_sub_title')}'"
                                  f" title='{m.get('title')}'")
                except Exception as e:
                    print(f"  {series}: ERROR {e}")
        if cfg.get("kalshi_props"):
            found = prop_series(cfg["kalshi_props"], st)
            print(f"\n##### {sport} player-prop series found: {found or 'NONE'}")
            for series, mk in found[:4]:
                try:
                    evs = kalshi_events(series)
                except Exception as e:
                    print(f"  {series}: ERROR {e}")
                    continue
                print(f"  {series} ({mk}): {len(evs)} open events")
                for ev in evs[:1]:
                    print(f"   EVENT {ev.get('event_ticker')} | {ev.get('title')}")
                    for m in (ev.get("markets") or [])[:3]:
                        print(f"    - yes_sub='{m.get('yes_sub_title')}' title='{m.get('title')}'"
                              f" yes={m.get('yes_ask_dollars', m.get('yes_ask'))}"
                              f" no={m.get('no_ask_dollars', m.get('no_ask'))}")
    for sport, cfg in SPORTS.items():
        for kind, series in [(kd, se) for kd, sl in (cfg.get("kalshi") or {}).items()
                             for se in (sl if isinstance(sl, (tuple, list)) else (sl,))]:
            try:
                evs = kalshi_events(series)
            except Exception as e:
                print(f"{series}: ERROR {e}")
                continue
            print(f"\n##### {series} ({kind}): {len(evs)} open events")
            for ev in evs[:2]:
                print(f"EVENT {ev.get('event_ticker')} | {ev.get('title')} | {ev.get('sub_title')}")
                mk = ev.get("markets") or []
                kinds = {}
                for m in mk:
                    pre = (m.get("title") or "").split(":")[0]
                    kinds[pre] = kinds.get(pre, 0) + 1
                print(f"  {len(mk)} contracts, title types: {kinds}")
                print(f"  bot keeps {sum(full_game(m) for m in mk)} as full-game")
                show = [m for m in mk if 0.15 < ask(m, 'yes') < 0.85] or mk
                for m in show[:4]:
                    print(f"  - yes_sub='{m.get('yes_sub_title')}' no_sub='{m.get('no_sub_title')}'"
                          f" title='{m.get('title')}'\n    yes_ask={m.get('yes_ask_dollars', m.get('yes_ask'))}"
                          f" no_ask={m.get('no_ask_dollars', m.get('no_ask'))}"
                          f" yes_bid={m.get('yes_bid_dollars', m.get('yes_bid'))}"
                          f" exp={m.get('expected_expiration_time')}")


def cloud():
    """One step for GitHub Actions (it runs every 10 min). The bot still keeps
    its smart timing: if it isn't time to check yet, it exits without using
    any API credits."""
    state = load_state()
    now = datetime.now(timezone.utc)
    nxt = state.get("next_run")
    if nxt and now < parse_t(nxt) and parse_t(nxt) - now > timedelta(hours=3):
        # long pause = out of credits. The /sports list is FREE and reports the
        # balance, so check whether credits came back (new key, upgrade, reset).
        try:
            _, left = http_json(f"{ODDS}?apiKey={ODDS_API_KEY}")
            if left is not None and int(float(left)) >= 100:
                print(f"Credits are back ({left}). Resuming now.")
                notify("INFO", "Sports bot resumed", f"{int(float(left)):,} API credits available.")
                nxt = None
                state.pop("next_run", None)
                save_state(state, set(state["alerted"]))
        except Exception as e:
            print(f"credit check failed: {e}")
    if nxt and now < parse_t(nxt):
        rows = load_rows()
        recap(rows, state, now)          # sends once a day at RECAP_HOUR
        save_rows(rows)
        save_state(state, set(state["alerted"]))
        print(f"Not time yet. Next check after {parse_t(nxt).astimezone():%a %I:%M %p}.")
        return
    tip, burst = run_pass()
    state = load_state()
    state["bursts"] = state.get("bursts", 0) + 1 if burst else 0
    mins = sleep_minutes(tip, burst and state["bursts"] <= MAX_BURSTS)
    state["next_run"] = iso(now + timedelta(minutes=max(mins - 2, 1)))
    save_state(state, set(state["alerted"]))
    print(f"\nnext check in ~{mins} min")


if __name__ == "__main__":
    if "--test-alert" in sys.argv:
        if NTFY_TOPIC.startswith("PASTE"):
            sys.exit("NTFY_TOPIC secret is missing or misspelled - alerts can't be sent.")
        notify("INFO", "Cloud bot test", "If you see this, cloud alerts are working.")
        print(f"Test alert sent to topic: {NTFY_TOPIC[:4]}...")
        sys.exit(0)
    if "--cloud" in sys.argv:
        if ODDS_API_KEY.startswith("PASTE"):
            sys.exit("Missing ODDS_API_KEY secret in GitHub.")
        cloud()
        sys.exit(0)
    if "--kalshi-debug" in sys.argv:
        kalshi_debug()
        sys.exit(0)
    bt = next((a for a in sys.argv if a.startswith("--backtest")), None)
    if bt:   # --backtest, --backtest-nfl, --backtest-nba-60
        bits = bt.split("-")[3:]
        sp = ("americanfootball_nfl" if "nfl" in bits else
              "icehockey_nhl" if "nhl" in bits else "basketball_nba")
        nd = next((int(b) for b in bits if b.isdigit()), 30)
        if ODDS_API_KEY.startswith("PASTE"):
            sys.exit("Missing ODDS_API_KEY.")
        backtest(sp, max(1, min(nd, BT_MAX_DAYS)))
        sys.exit(0)
    if "--dashboard" in sys.argv:
        st, rws = load_state(), load_rows()
        settle(rws, datetime.now(timezone.utc))
        save_rows(rws)
        send_dashboard(rws, st, datetime.now(timezone.utc))
        sys.exit(0)
    if ODDS_API_KEY.startswith("PASTE") and "--report" not in sys.argv:
        sys.exit("No API key. Run:  echo YOUR_KEY > odds_key.txt")
    if "--report" in sys.argv:
        report()
    elif "--recap" in sys.argv:
        st, rws = load_state(), load_rows()
        recap(rws, st, datetime.now(timezone.utc), force=True)
        save_rows(rws)
        save_state(st, set(st["alerted"]))
    elif "--once" in sys.argv:
        run_pass()
    elif os.environ.get("GITHUB_ACTIONS"):
        # unknown mode typed in "Run workflow": never loop forever in the cloud
        print(f"Unknown mode {sys.argv[1:]} - running the normal cloud check instead. "
              "Valid modes: cloud, kalshi-debug, report, recap, dashboard, test-alert, "
              "backtest, backtest-nba-60, backtest-nfl-30, backtest-nhl-30")
        cloud()
    else:
        bursts = 0
        while True:
            tip, burst = run_pass()
            bursts = bursts + 1 if burst else 0
            mins = sleep_minutes(tip, burst and bursts <= MAX_BURSTS)
            print(f"\nnext check in {mins} min (keep a-Shell open)")
            time.sleep(mins * 60)
