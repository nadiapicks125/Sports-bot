#!/usr/bin/env python3
"""
SHARP SPORTS BOT v4 - NBA + NFL (PAPER MODE)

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
    "basketball_nba": {
        "game": "h2h,spreads,totals", "period": "h2h_h1,team_totals",
        "props": "player_points,player_rebounds,player_assists,player_threes,"
                 "player_points_rebounds_assists",
        "kalshi": {"h2h": "KXNBAGAME", "spread": "KXNBASPREAD",
                   "total": "KXNBATOTAL", "team_total": "KXNBATEAMTOTAL"},
        "sigma": {"spread": 12.5, "total": 18.0, "team_total": 11.5},
        "model_ev": 0.05},   # alt lines priced by model: demand 5%
    "americanfootball_nfl": {
        "game": "h2h,spreads,totals", "period": "h2h_h1,team_totals",
        "props": "player_pass_yds,player_rush_yds,player_reception_yds,player_receptions",
        "kalshi": {"h2h": "KXNFLGAME", "spread": "KXNFLSPREAD",
                   "total": "KXNFLTOTAL", "team_total": "KXNFLTEAMTOTAL"},
        # No model for NFL: final margins pile up on 3 and 7, so a smooth model
        # misprices alt lines badly. NFL Kalshi lines are only compared when
        # they exactly match a real sharp line.
        "sigma": {},
        "model_ev": 0.06},
    # Remove the # to turn college back on:
    # "basketball_ncaab": {"game": "h2h,spreads,totals"},
    # "americanfootball_ncaaf": {"game": "h2h,spreads,totals"},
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

# ---- 3-leg Kalshi Combos (parlays) ----
COMBO_ON        = True
COMBO_LEGS      = 3
COMBO_MIN_EV    = 0.05   # only take a combo quote 5%+ below its fair price
COMBO_LEG_MIN_P = 0.50   # each leg at least a coin flip...
COMBO_LEG_MAX_P = 0.80   # ...but not a heavy favorite (adds little payout)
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
EXTRA_REFRESH_MIN = 30
MIN_CREDITS       = 15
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
          "k_entry", "k_close", "k_close_at"]
STAT = {"player_points": "PTS", "player_rebounds": "REB", "player_assists": "AST",
        "player_threes": "3PM", "player_points_rebounds_assists": "PRA",
        "player_pass_yds": "Pass Yds", "player_rush_yds": "Rush Yds",
        "player_reception_yds": "Rec Yds", "player_receptions": "Rec"}
MLABEL = {"h2h": "ML", "h2h_h1": "1H ML"}
GRADABLE = {"h2h", "spreads", "totals", "team_totals"}
SIG_KEY = {"spreads": "spread", "totals": "total", "team_totals": "team_total"}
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
    req = urllib.request.Request(url, headers={"User-Agent": "sharp-bot/4"})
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


def load_kalshi(cfg):
    out, counts = [], {}
    for kind, series in (cfg.get("kalshi") or {}).items():
        try:
            evs = kalshi_events(series)
        except Exception as e:
            print(f"  Kalshi {series}: unavailable ({e})")
            continue
        counts[kind] = len(evs)
        for ev in evs:
            out.append({"kind": kind, "markets": ev.get("markets") or [],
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
            if not full_game(m):
                continue   # skip 1st-half / quarter contracts in the same event
            txt = (m.get("yes_sub_title") or m.get("title") or "").strip()
            low = txt.lower()
            yes, no = ask(m, "yes"), ask(m, "no")
            pairs = []
            if ev["kind"] == "h2h":
                t = which_team(txt, home, away)
                if t:
                    pairs = [(("h2h", t, None, ""), yes, f"{t} to win")]
            elif ev["kind"] == "spread":
                r = re.search(r"(.+?) wins? by over ([\d.]+)", low)
                t = r and which_team(r.group(1), home, away)
                if t:
                    x = float(r.group(2))
                    pairs = [(("spreads", t, -x, ""), yes, f"{t} wins by {x:g}+ (YES)"),
                             (("spreads", other[t], x, ""), no, f"{t} wins by {x:g}+ (NO)")]
            elif ev["kind"] == "total":
                r = re.search(r"over ([\d.]+) points", low)
                if r:
                    x = float(r.group(1))
                    pairs = [(("totals", "Over", x, ""), yes, f"Over {x:g} total (YES)"),
                             (("totals", "Under", x, ""), no, f"Over {x:g} total (NO)")]
            elif ev["kind"] == "team_total":
                r = re.search(r"(.+?) over ([\d.]+) points", low)
                t = r and which_team(r.group(1), home, away)
                if t:
                    x = float(r.group(2))
                    pairs = [(("team_totals", "Over", x, t), yes, f"{t} over {x:g} (YES)"),
                             (("team_totals", "Under", x, t), no, f"{t} over {x:g} (NO)")]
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
    if not mk.startswith("player"):
        return True
    return player in STAR_PLAYERS or (point is not None and point >= STAR_MIN_LINE.get(mk, 0))


def analyze(event):
    probs, sharp, prices = {}, {}, {}
    for bk in event.get("bookmakers", []):
        for m in bk.get("markets", []):
            mk = m["key"]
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
    s = (sig or {}).get(SIG_KEY.get(mk, ""))
    if point is None or not s:
        return None
    anchors = []
    for (m2, n2, p2, pl2), (p, fs) in fair.items():
        if m2 != mk or p2 is None:
            continue
        if mk == "spreads":
            mu = -p2 + s * N.inv_cdf(p)          # expected margin for team n2
            anchors.append((mu if n2 == name else -mu, fs))
        elif mk == "totals" or (mk == "team_totals" and pl2 == player):
            mu = p2 + s * N.inv_cdf(p) if n2 == "Over" else p2 - s * N.inv_cdf(p)
            anchors.append((mu, fs))
    if not anchors:
        return None
    if any(fs for _, fs in anchors):
        anchors = [a for a in anchors if a[1]]
    mu = sum(a[0] for a in anchors) / len(anchors)
    thr = -point if mk == "spreads" else point
    if abs(thr - mu) > LADDER_MAX_SIGMA * s:
        return None
    if mk == "spreads" or name == "Over":
        prob = 1 - N.cdf((thr - mu) / s)
    else:
        prob = N.cdf((thr - mu) / s)
    return prob, anchors[0][1], True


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
    if mk.startswith("player"):
        return f"{player} {name} {point:g} {STAT.get(mk, mk)}"
    if mk == "team_totals":
        return f"{player} Team Total {name} {point:g}"
    if mk.startswith("h2h"):
        return f"{name} {MLABEL.get(mk, mk)}"
    if mk.startswith("spreads"):
        return f"{name} {fmt(point)}"
    return f"{name} {point:g}"


# ---------------------------- alerts / log ----------------------------
TAGS = {"SOLID": "white_check_mark", "STEAL": "rotating_light", "SHARP DOG": "dog",
        "COMBO": "link",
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
    if mk == "h2h":
        d = sc[name] - sc[opp]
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


def recap(rows, state, now, force=False):
    local = now.astimezone()
    today = local.date().isoformat()
    if not force and (state.get("last_recap") == today or local.hour < RECAP_HOUR):
        return
    settle(rows, now)
    yday = (local - timedelta(days=1)).date()
    ylist = [r for r in rows if parse_t(r["commence"]).astimezone().date() == yday]
    msg = summarize(ylist, "Yesterday", now) + "\n\n" + summarize(rows, "All-time", now)
    msg += "\n\n" + credit_line(state, now)
    msg += "\n\n(1st-half + props are judged by CLV only.)"
    notify("RECAP", f"Daily recap - {yday:%a %b %d}", msg)
    print(msg)
    state["last_recap"] = today


# ---------------------------- main pass ----------------------------
def process_game(g, sport, cfg, kal, rows, state, now, hits, pool=None):
    start = parse_t(g["commence_time"])
    fair, prices = analyze(g)
    sig = cfg.get("sigma")
    game = f"{g['away_team']} @ {g['home_team']}"
    when = start.astimezone().strftime("%a %I:%M %p")
    print(f"\n  {game}  ({when})")
    if not fair:
        print("    no lines yet")
    burst = False

    props = []
    for k, (p, from_sharp) in sorted(fair.items(), key=lambda x: (x[0][0], x[0][3], -x[1][0])):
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
        mv = f"  move {move*100:+.1f}pt" if abs(move) >= 0.01 else ""
        line = (f"    {'>> ' + best['tier'] + ' ' if best['tier'] else ''}{label(k)}: "
                f"best {fmt(best['odds'])} @ {best['book']} | fair {fmt(to_american(p))}"
                f"{' (PIN)' if from_sharp else ''} | edge {best['ev']:+.1%}{mv}")
        if not KALSHI_ONLY:   # Kalshi-only: keep the screen to Kalshi lines
            (props.append((best["ev"], line)) if k[0].startswith("player") else print(line))
        if best["tier"] and not KALSHI_ONLY:
            hits.append(dict(best, eid=g["id"], game=game, when=when, start=start,
                             sport=sport, commence=g["commence_time"],
                             extra=k[0] not in ("h2h", "spreads", "totals")))
    if props:
        props.sort(reverse=True)
        print(f"    -- star props ({len(props)} lines) --")
        for i, (ev, line) in enumerate(props):
            if i < 5 or ">>" in line:
                print(line)

    # Kalshi: winners + spread/total/team-total ladders
    kshow, know = [], {}
    for k, a, lab in kalshi_contracts(kal, g, start):
        know[k] = a
        f = fair_for(k, fair, sig)
        if not f:
            continue
        p, from_sharp, modeled = f
        cost = kalshi_cost(a)
        ev = p / cost - 1
        need = (cfg.get("model_ev", 0.04) if modeled
                else KALSHI_MIN_EV + (0 if from_sharp else NO_SHARP_PENALTY))
        hit = ev >= need
        if (pool is not None and not modeled and k[0] in ("h2h", "spreads", "totals")
                and COMBO_LEG_MIN_P <= p <= COMBO_LEG_MAX_P and ev >= -0.06):
            pool.append(dict(k=k, p=p, ev=ev, lab=lab, eid=g["id"], game=game, when=when,
                             start=start, sport=sport, commence=g["commence_time"]))
        kshow.append((ev, f"    {'>> KALSHI ' if hit else ''}Kalshi {lab}: {a*100:.0f}c "
                          f"(+fee {cost*100:.1f}c) | fair {p*100:.1f}c"
                          f"{' (model)' if modeled else ''} | edge {ev:+.1%}"))
        if hit:
            hits.append(dict(tier="KALSHI", k=k, book="kalshi", odds=to_american(cost), p=p,
                             sharp=from_sharp, ev=ev, move=0.0, eid=g["id"], game=game,
                             when=when, start=start, sport=sport, commence=g["commence_time"],
                             extra=k[0] == "team_totals", klabel=lab, kprice=a))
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
        title = f"KALSHI: {h['klabel']} @ {h['kprice']*100:.0f}c ({h['ev']:+.1%})"
        body = (f"{h['game']} - {h['when']}\nBuy on Kalshi with a LIMIT order at "
                f"{h['kprice']*100:.0f}c or less.\n{why}\nFair: {h['p']*100:.1f}c via {src}")
    else:
        title = f"{h['tier']}: {label(k)} {fmt(h['odds'])} ({h['ev']:+.1%})"
        body = (f"{h['game']} - {h['when']}\nBet at: {h['book']}\n{why}\n"
                f"Fair: {fmt(to_american(h['p']))} ({h['p']:.1%}) via {src}")
    if abs(h["move"]) >= 0.01:
        body += f"\nSharp move: {h['move']*100:+.1f} pts"
    notify(h["tier"], title, body + f"\nPaper stake: ${stake}")
    rows.append({"logged_at": now.isoformat(timespec="minutes"), "tier": h["tier"],
                 "sport": h["sport"], "event_id": h["eid"], "game": h["game"],
                 "commence": h["commence"], "market": k[0], "name": k[1],
                 "point": "" if k[2] is None else k[2], "player": k[3], "book": h["book"],
                 "odds": h["odds"], "fair_prob": f"{h['p']:.4f}",
                 "sharp": "Y" if h["sharp"] else "N", "ev": f"{h['ev']:.4f}", "stake": stake,
                 "close_fair_prob": f"{h['p']:.4f}", "clv": f"{h['ev']:.4f}",
                 "k_entry": f"{h['kprice']:.2f}" if h.get("kprice") else ""})


def build_combo(pool, state, rows, now):
    """Pick the best Kalshi leg from each of 3 different games (different games =
    independent, so the fair price is just the legs multiplied together) and say
    the most you should pay for that Combo."""
    if not COMBO_ON or not pool:
        return
    best = {}
    for c in pool:
        if c["start"] > now and (c["eid"] not in best or c["ev"] > best[c["eid"]]["ev"]):
            best[c["eid"]] = c
    legs = sorted(best.values(), key=lambda c: -c["ev"])[:COMBO_LEGS]
    if len(legs) < COMBO_LEGS:
        return
    if min(l["start"] for l in legs) - now > timedelta(hours=COMBO_HOURS):
        return
    day = now.astimezone().date().isoformat()
    sent = state.setdefault("combos", {})
    if len(sent.get(day, [])) >= COMBO_PER_DAY:
        return
    key = "|".join(sorted(f"{l['eid']}~{l['k']}" for l in legs))
    if any(key in v for v in sent.values()):
        return
    p = 1.0
    for l in legs:
        p *= l["p"]
    target = p / (1 + COMBO_MIN_EV)           # most you should pay incl. fees
    a = target
    for _ in range(30):
        a = target - KALSHI_FEE * a * (1 - a)
    maxc = int(a * 100) / 100
    if maxc < 0.03:
        return
    odds = to_american(kalshi_cost(maxc))
    stake = stake_for(p, odds)
    lines = "\n".join(f"{i}) {l['lab']}  [{l['game']}, {l['when']}]"
                      for i, l in enumerate(legs, 1))
    notify("COMBO", f"3-LEG COMBO: fair {p:.1%} ({fmt(to_american(p))}) - pay {maxc*100:.0f}c or less",
           f"{lines}\n\nBuild this as a Combo on Kalshi. Only accept a quote of "
           f"{maxc*100:.0f}c or less (fair {p*100:.1f}c, {COMBO_MIN_EV:.0%} edge after fees). "
           f"Quoted higher? Skip it.\nHits about {p:.0%} of the time.\nPaper stake: ${stake}")
    sent.setdefault(day, []).append(key)
    for d in sorted(sent)[:-14]:
        del sent[d]
    rows.append({"logged_at": now.isoformat(timespec="minutes"), "tier": "COMBO",
                 "sport": "+".join(sorted({l["sport"].split("_")[-1] for l in legs})),
                 "event_id": "combo", "game": " / ".join(l["game"] for l in legs),
                 "commence": max(l["commence"] for l in legs), "market": "combo",
                 "name": " + ".join(l["lab"] for l in legs), "point": "", "player": "",
                 "book": "kalshi", "odds": odds, "fair_prob": f"{p:.4f}", "sharp": "Y",
                 "ev": f"{COMBO_MIN_EV:.4f}", "stake": stake,
                 "legs": json.dumps([[l["sport"], l["eid"], *l["k"]] for l in legs])})


def run_pass():
    state = load_state()
    alerted = set(state["alerted"])
    rows = load_rows()
    now = datetime.now(timezone.utc)
    next_tip, left, burst, hits, pool = None, None, False, [], []
    print(f"\n######## {now.astimezone():%a %I:%M %p} ########")

    for sport, cfg in SPORTS.items():
        try:
            games, left = fetch_games(sport, cfg["game"], now)
        except Exception as e:
            print(f"{sport}: skipped ({e})")
            continue
        games = [g for g in games if parse_t(g["commence_time"]) > now]
        if not games:
            continue
        kal, kc = load_kalshi(cfg)
        print(f"\n===== {sport}: {len(games)} games | Kalshi {kc} | credits left {left} =====")
        if KALSHI_ONLY:   # Kalshi has team totals but no props/1H here: save credits
            extra = "team_totals" if "team_totals" in (cfg.get("period") or "") else ""
        else:
            extra = ",".join(x for x in (cfg.get("period"), cfg.get("props")) if x)
        for g in sorted(games, key=lambda g: g["commence_time"]):
            start = parse_t(g["commence_time"])
            next_tip = start if next_tip is None else min(next_tip, start)
            if extra and start - now <= timedelta(hours=NEAR_TIP_HOURS):
                try:
                    data, l2 = fetch_extra(sport, g["id"], extra, now)
                    left = l2 or left
                    merge_books(g, data)
                except Exception as e:
                    print(f"  {g['away_team']} @ {g['home_team']}: no 1H/props yet ({e})")
            burst |= process_game(g, sport, cfg, kal, rows, state, now, hits, pool)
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
    for h in hits:
        key = f"{h['eid']}|{h['k']}|{'kalshi' if h['tier'] == 'KALSHI' else ''}"
        if key in alerted or key in new_pending:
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
    print("\n" + credit_line(load_state(), now))
    print("\nPositive avg CLV over 100+ bets = a real edge. Under 100 = still noise.")


def kalshi_debug():
    """Print raw Kalshi fields so we can see how contracts are worded/priced."""
    for sport, cfg in SPORTS.items():
        for kind, series in (cfg.get("kalshi") or {}).items():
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
    else:
        bursts = 0
        while True:
            tip, burst = run_pass()
            bursts = bursts + 1 if burst else 0
            mins = sleep_minutes(tip, burst and bursts <= MAX_BURSTS)
            print(f"\nnext check in {mins} min (keep a-Shell open)")
            time.sleep(mins * 60)
