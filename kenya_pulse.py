#!/usr/bin/env python3
"""
KENYA PULSE · collector v3

Pulls Kenyan and global macro data, reconciles sources that disagree, computes
the three signal layers, and writes one JSON the app renders.

    python3 kenya_pulse.py            full sweep, about 3 minutes
    python3 kenya_pulse.py --fast     rates, markets, currency only, ~15 seconds
    python3 kenya_pulse.py --dry      print, write nothing, send nothing
    python3 kenya_pulse.py --health   source reachability, no writes
    python3 kenya_pulse.py --sources  what each source actually parsed, no writes
    python3 kenya_pulse.py --tables URL   print every table on a page, no writes
    python3 kenya_pulse.py --remind   Telegram nudge listing what needs typing
    python3 kenya_pulse.py --remind   nudge about figures that need typing
    python3 kenya_pulse.py --compact  roll the log up

Dependencies, pinned. A virtualenv, because Debian marks its system Python
externally managed and `pip3 install --user` fails there outright:
    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
On the VM every call runs as ~/kenya-pulse/.venv/bin/python, cron included.

The four layers, computed here rather than in the browser so the app stays a
renderer and this file stays the single place logic can be wrong:

  LADDER    after-tax real return on every instrument, ranked
  CHAIN     the transmission from policy rate to GDP, with lags
  LEADING   signals that typically run ahead of a target reading, with lags
  BREAKS    long-running relationships that have come apart

Author: Brian Gachichio · gachichio.org
"""

import csv, gzip, hashlib, io, json, os, re, shutil, statistics as st, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

import requests
from bs4 import BeautifulSoup

# Code and data live apart on the VM: the package is replaced whole on every
# update, the readings must not be. KP_HOME names the data directory.
HERE    = os.environ.get("KP_HOME") or os.path.dirname(os.path.abspath(__file__))
PUBLIC  = os.path.join(HERE, "public")
OUT     = os.path.join(PUBLIC, "data.json")
SPINE   = os.path.join(PUBLIC, "spine.json")
LOG     = os.path.join(HERE, "history.jsonl")
ARCHIVE = os.path.join(HERE, "archive")
MANUAL  = os.path.join(HERE, "manual.json")
STATE   = os.path.join(HERE, "state.json")
CYTONN  = os.path.join(HERE, "cytonn.json")

FAST    = "--fast"    in sys.argv
REMIND  = "--remind"  in sys.argv
DRY     = "--dry"     in sys.argv
HEALTH  = "--health"  in sys.argv
SOURCES = "--sources" in sys.argv
TABLES  = "--tables"  in sys.argv
COMPACT = "--compact" in sys.argv

TG_TOKEN = os.environ.get("KP_TG_TOKEN", "")
TG_CHAT  = os.environ.get("KP_TG_CHAT", "")
Z_ALERT  = float(os.environ.get("KP_Z", "1.5"))

# Two header profiles. The HTML sites drop requests without a browser
# user-agent; the IMF returns 403 to one. Sending the same headers everywhere
# silently kills half the sources.
UA_BROWSER = {"User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"),
              "Accept": "text/html,application/xhtml+xml,*/*",
              "Accept-Language": "en-GB,en;q=0.9"}
UA_PLAIN = {"Accept": "application/json, text/csv, */*"}


def log(*a):
    print(f"[{datetime.now().strftime('%H:%M:%S')}]", *a, flush=True)


def _atomic_write_json(path, obj, mode=0o644, **kw) -> None:
    """data.json is served live by the same box that writes it. open(path,"w")
    truncates before a single byte lands, so a GET mid-write can read a
    partial or empty file. Write beside it and rename, which POSIX makes a
    single atomic step: a reader always sees either the old file or the
    new one, never a page half of each.

    mkstemp() creates its file at 0600, owner-only - fine for STATE, which
    is never served, but data.json and spine.json are read by Caddy running
    as a different user, so they need an explicit chmod back to world-
    readable or the live site 403s on every request (found 2026-12-19, this
    exact helper's first day in production)."""
    import tempfile
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(obj, fh, **kw)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _redact(e) -> str:
    """requests' own exception text routinely embeds the request URL - a
    MaxRetryError or ConnectionError's str() quotes the path it was trying,
    token included for a Telegram call. A leak is a leak whether or not the
    outage that caused it was anyone's fault, so this runs on every exception
    before it reaches a log line, not only ones already believed to be safe."""
    s = str(e)
    return s.replace(TG_TOKEN, "***") if TG_TOKEN else s


def get(url, tries=3, timeout=30, plain=False):
    """Every network call goes through here. Retries, and on a 403
    specifically swaps header profile - some sites block one profile and not
    the other. A timeout, a DNS failure or a 500 is not fixed by a different
    header, so those retry with the same profile rather than doubling every
    round's cost on a host that was never going to answer either way."""
    first, second = ([UA_PLAIN, UA_BROWSER] if plain else [UA_BROWSER, UA_PLAIN])
    last = None
    for n in range(tries):
        try:
            r = requests.get(url, headers=first, timeout=timeout)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
            if r.status_code == 403:
                r2 = requests.get(url, headers=second, timeout=timeout)
                if r2.status_code == 200:
                    return r2
                last = f"HTTP {r2.status_code}"
        except Exception as e:
            last = str(e)[:80]
        time.sleep(1.2 * (n + 1))
    raise RuntimeError(last or "unreachable")


# ===========================================================================
# REGISTER
# ===========================================================================
# dir: +1 rising is good for the economy, -1 rising is bad, 0 neutral
REGISTER = {
    "cbr":       ("Central Bank Rate",            "Policy",   "%",       0, "bi-monthly"),
    "kesonia":   ("KESONIA overnight",            "Policy",   "%",       0, "daily"),
    "discount":  ("Discount window",              "Policy",   "%",       0, "bi-monthly"),
    "tbill":     ("91-day Treasury bill",         "Policy",   "%",       0, "weekly"),
    "tbill182":  ("182-day Treasury bill",        "Policy",   "%",       0, "weekly"),
    "tbill364":  ("364-day Treasury bill",        "Policy",   "%",       0, "monthly"),
    "bond10":    ("10-year bond",                 "Policy",   "%",       0, "monthly"),
    # Keyed everywhere else (PRECEDENCE, PLAUSIBLE, TAX, MANUAL_CADENCE,
    # RELEASES, _RUNG_SHORT) but missing here until now, which meant a single
    # failed src_serrari_bonds() run dropped it to None with no carry-forward
    # safety net - the one ladder rung every other rung gets - and it could
    # never appear in signals/score() output (no z-score, no sparkline, no
    # staleness flag), both because carry_forward() and score() only ever
    # walk REGISTER.
    "infra":     ("Infrastructure bond",          "Policy",   "%",       0, "monthly"),

    "inflation": ("Headline inflation",           "Prices",   "%",      -1, "monthly"),

    "lending":   ("Average lending rate",         "Banking",  "%",      -1, "monthly"),
    "savings":   ("Average savings rate",         "Banking",  "%",      +1, "monthly"),
    "deposit":   ("Average deposit rate",         "Banking",  "%",      +1, "monthly"),
    "npl":       ("Non-performing loans",         "Banking",  "%",      -1, "monthly"),

    "kes_usd":   ("KES per USD",                  "External", "",       -1, "daily"),
    "kes_eur":   ("KES per EUR",                  "External", "",       -1, "daily"),
    "kes_gbp":   ("KES per GBP",                  "External", "",       -1, "daily"),
    # CBK restates this as a rolling 12-month % of GDP in every bi-monthly MPC
    # press release, not on a slower quarterly BOP cycle - see MANUAL_CADENCE.
    "cab":       ("Current account",              "External", "% GDP",  +1, "bi-monthly"),

    "gdp":       ("GDP growth",                   "Activity", "%",      +1, "quarterly"),
    "pmi":       ("Stanbic PMI",                  "Activity", "",       +1, "monthly"),

    "nasi":      ("NSE All Share",                "Markets",  "",       +1, "daily"),
    "nse20":     ("NSE 20 Share",                 "Markets",  "",       +1, "daily"),
    "nse25":     ("NSE 25 Share",                 "Markets",  "",       +1, "daily"),
    "bank_idx":  ("NSE Banking Sector",           "Markets",  "",       +1, "daily"),
    "mktcap":    ("NSE market cap",               "Markets",  " KES bn",+1, "daily"),

    "debt":      ("Public debt stock",            "Fiscal",   " KES tn",-1, "monthly"),
    "debt_gdp":  ("Public debt to GDP",           "Fiscal",   "%",      -1, "monthly"),

    "fed_funds": ("US Fed funds",                 "Global",   "%",       0, "daily"),
    "us10y":     ("US 10-year",                   "Global",   "%",       0, "daily"),
    "brent":     ("Brent crude",                  "Global",   "$/bbl",  -1, "daily"),
    "world_gdp": ("World growth",                 "Global",   "%",      +1, "annual"),
    "ssa_gdp":   ("Sub-Saharan Africa growth",    "Global",   "%",      +1, "annual"),
}

STALE_DAYS = {"daily": 5, "weekly": 12, "monthly": 45,
              "bi-monthly": 75, "quarterly": 130, "annual": 400}

PRECEDENCE = {
    # CBK's firewall refuses this VM (and GitHub's runners), so each CBK figure
    # that somebody else republishes has that second publisher behind it.
    # KESONIA is the overnight interbank average, which is what TE's interbank
    # rate is. The discount window, savings and deposit rates have no second
    # publisher: they carry forward and say how old they are.
    "inflation": ["cbk", "te", "manual"],
    "cbr": ["cbk", "te", "manual"], "kesonia": ["cbk", "te", "manual"], "discount": ["cbk"],
    # CBK runs the auction, so CBK is asked first and Serrari is the second
    # opinion. Two independent sources is the point: when one goes quiet the
    # other keeps the rate moving, and the disagreement check sees the gap.
    # The offer panel is the auction figure to four decimals and carries its own
    # date; the homepage prints the same number rounded and undated. So the
    # panel leads, the homepage backs it up, Serrari is third.
    "tbill": ["cbkbills", "cbk", "sbills", "cytonn", "manual"],
    "tbill182": ["cbkbills", "sbills", "cytonn", "manual"],
    "tbill364": ["cbkbills", "sbills", "cytonn", "manual"],
    # Serrari bands across 77 issues, which is the better reading when it
    # works; Trading Economics' own quoted benchmark is the live second
    # opinion when that band comes back empty, so a scrape failure drops to
    # another live source before it ever drops to a typed figure.
    "bond10": ["sbonds", "te", "manual"],
    "infra": ["sbonds", "manual"],
    "lending": ["cbk", "te", "manual"], "savings": ["cbk", "manual"], "deposit": ["cbk", "manual"],
    "mmf_top": ["serrari", "cytonn", "manual"], "mmf_avg": ["serrari", "cytonn", "manual"],
    "npl": ["cytonn", "manual"],
    "pmi": ["te", "manual"], "debt": ["te", "manual"], "gdp": ["te", "manual", "imf"],
    "kes_usd": ["cbk", "fx"], "kes_eur": ["cbk", "fx"], "kes_gbp": ["cbk", "fx"],
    "cab": ["cytonn", "manual", "imf"],
    "nasi": ["nse"], "nse20": ["nse"], "nse25": ["nse"],
    "bank_idx": ["nse"], "mktcap": ["nse"],
    "debt_gdp": ["manual", "imf"],
    "fed_funds": ["fred"], "us10y": ["fred"], "brent": ["fred"],
    "world_gdp": ["imf"], "ssa_gdp": ["imf"],
}

TOLERANCE = {"gdp": 0.08, "cab": 0.15, "debt_gdp": 0.03, "kes_usd": 0.01,
             "inflation": 0.05, "_default": 0.05}

# Annual World Bank series used only as fallbacks when a typed figure goes
# stale. It is one to two years behind, which is why it never overrides a
# current typed value.
# key: (code, caveat, relabel)
WB_FALLBACK = {
    "npl": ("FB.AST.NPER.ZS", "World Bank annual, same measure", None),
}

WB_CODES = {"gdp_growth": "NY.GDP.MKTP.KD.ZG", "inflation": "FP.CPI.TOTL.ZG",
            "gdp_usd": "NY.GDP.MKTP.CD", "gdp_pc": "NY.GDP.PCAP.CD",
            "exports": "NE.EXP.GNFS.ZS", "imports": "NE.IMP.GNFS.ZS",
            "cab": "BN.CAB.XOKA.GD.ZS", "credit": "FS.AST.PRVT.GD.ZS",
            "remit": "BX.TRF.PWKR.CD.DT"}

IMF_KENYA = {"gdp_growth": "NGDP_RPCH", "inflation": "PCPIPCH",
             "debt_gdp": "GGXWDG_NGDP", "cab": "BCA_NGDPD",
             "fiscal_bal": "GGXCNL_NGDP", "gdp_pc": "NGDPDPC"}
IMF_WORLD = {"world": "WEOWORLD", "ssa": "SSA", "us": "USA"}


# ===========================================================================
# SOURCES
# ===========================================================================
def src_cbk():
    """
    One request to the CBK homepage yields the whole Key Rates block plus the
    official indicative currency rates. Eight policy and banking rates from a
    single fetch, which is why the Kenya Bankers Association is not in this
    list: KBRR already sits in this block.

    Dates are captured alongside values because they are not uniform. KBRR in
    particular still carries a 2016 date, and a rate frozen for a decade should
    be labelled, not quietly treated as current.

    Each rate carries a list of label spellings, tried in order, because CBK
    has already renamed two of these on this exact page once ("Central Bank
    Rate" to "CBR", "Discount Window" to "SLF (Disc Window)", found
    19-12-2026 after 'cbr' and 'discount' sat silently carried forward) -
    one spelling per field is a label this page has already shown it will
    change without notice. REPO disappeared from the block entirely the same
    day, with no replacement label found anywhere on the page; dropped from
    REGISTER rather than left to carry forward with no fallback, the same
    call made for debt service, reserves and import cover in September for
    the identical reason.
    """
    out, dates = {}, {}
    try:
        txt = BeautifulSoup(get("https://www.centralbank.go.ke/").text,
                            "lxml").get_text(" ", strip=True)
        m = re.search(r"Key Rates(.{0,700})", txt)
        block = m.group(1) if m else txt

        # CBK has moved from slash dates ("11/08/2026") to "11 Aug 2026" and
        # bare "Aug 2026"; matching all three keeps whichever it uses next.
        date = r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{4}|\d{1,2}/\d{1,2}/\d{4})"
        rate_labels = {
            "cbr":       [r"Central Bank Rate", r"\bCBR\b"],
            "kesonia":   [r"KESONIA"],
            "discount":  [r"Discount Window", r"SLF\s*\(Disc(?:ount)?\s*Window\)"],
            "tbill":     [r"91-Day T-Bill"],
            "inflation": [r"Inflation Rate"],
            "lending":   [r"Lending Rate"],
            "savings":   [r"Savings Rate"],
            "deposit":   [r"Deposit Rate"],
        }
        missing = []
        for k, labels in rate_labels.items():
            mm = next((x for x in
                       (re.search(rf"{lbl}\s+([\d.]+)\s*%\s*{date}?", block)
                        for lbl in labels) if x), None)
            if mm:
                out[k] = float(mm.group(1))
                if mm.group(2):
                    dates[k] = mm.group(2)
            else:
                missing.append(k)
        if missing:
            # Named here, not just left to go quiet and surface weeks later as
            # a carried-forward staleness alert with no clue which label broke.
            log(f"    cbk: no match for {', '.join(missing)} - "
                f"label likely renamed or removed, check the live page")

        fxm = re.search(r"(US DOLLAR.{0,140})", txt)
        if fxm:
            # "STG POUND" became "STERLING POUND" the same day as the Key
            # Rates renames above - same fix, same reason.
            for k, labels in (("kes_usd", [r"US DOLLAR"]),
                               ("kes_gbp", [r"STG POUND", r"STERLING POUND"]),
                               ("kes_eur", [r"EURO"])):
                mm = next((x for x in
                           (re.search(rf"{lbl}\s+([\d.]+)", fxm.group(1))
                            for lbl in labels) if x), None)
                if mm:
                    out[k] = float(mm.group(1))
        out["_dates"] = dates
        log(f"    cbk: {len(out)-1} values in one request")
    except Exception as e:
        log(f"    cbk FAILED: {type(e).__name__}: {e}")
    return out


def src_nse():
    """The exchange's own statistics table. Primary source, refreshed daily."""
    out = {}
    try:
        txt = BeautifulSoup(get("https://www.nse.co.ke/dataservices/market-statistics/").text,
                            "lxml").get_text(" | ", strip=True)
        for k, pat in (("nasi",     r"NSE ALL SHARE INDEX \| ([\d,]+\.?\d*)"),
                       ("nse20",    r"NSE 20 SHARE INDEX \| ([\d,]+\.?\d*)"),
                       ("nse25",    r"NSE 25 SHARE INDEX \| ([\d,]+\.?\d*)"),
                       ("bank_idx", r"BANKING SECTOR INDEX \| ([\d,]+\.?\d*)"),
                       ("mktcap",   r"MARKET CAPITALIZATION \(Billions\) \| ([\d,]+\.?\d*)")):
            mm = re.search(pat, txt, re.I)
            if mm:
                out[k] = float(mm.group(1).replace(",", ""))
        mm = re.search(r"Statistics as of ([\d]{1,2}-\w{3}-[\d]{4})", txt)
        if mm:
            out["_asof"] = mm.group(1)
        log(f"    nse: {len(out)-1} values, as of {out.get('_asof','?')}")
    except Exception as e:
        log(f"    nse FAILED: {type(e).__name__}: {e}")
    return out


def src_fred():
    """
    US policy rate, the 10-year, and Brent crude. The first two matter to
    Kenya through the sovereign spread and the carry that decides whether
    foreign money stays in Kenyan paper. Brent matters because Kenya imports
    all its fuel: landed cost feeds pump prices, which feed the transport
    line of CPI, a few weeks out rather than immediately.
    Date-limited so the download is 68 KB rather than 420 KB.
    """
    out = {}
    for key, sid in (("fed_funds", "DFF"), ("us10y", "DGS10"), ("brent", "DCOILBRENTEU")):
        try:
            r = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv"
                    f"?id={sid}&cosd=2015-01-01", plain=True)
            rows = [x for x in csv.reader(io.StringIO(r.text))][1:]
            vals = [(d, float(v)) for d, v in rows if v not in (".", "")]
            if vals:
                out[key] = vals[-1][1]
                out[f"_{key}_asof"] = vals[-1][0]
        except Exception as e:
            log(f"    fred {key} FAILED: {type(e).__name__}: {e}")
    log(f"    fred: fed {out.get('fed_funds')}, us10y {out.get('us10y')}, "
        f"brent {out.get('brent')}")
    return out


def src_imf():
    """
    IMF WEO. Kenya's own series plus world, Sub-Saharan Africa and US growth.
    The only free source with forecasts, running to 2031.
    """
    out, spine = {}, {}

    def pull(job):
        key, code, region = job
        try:
            d = get(f"https://www.imf.org/external/datamapper/api/v1/{code}/{region}",
                    plain=True).json()
            ser = d.get("values", {}).get(code, {}).get(region, {})
            ser = {int(y): v for y, v in ser.items() if v is not None}
            return key, dict(sorted(ser.items())) if ser else None
        except Exception as e:
            log(f"    imf {key} FAILED: {type(e).__name__}: {e}")
            return key, None

    jobs = [(k, c, "KEN") for k, c in IMF_KENYA.items()]
    jobs += [(f"{k}_gdp", "NGDP_RPCH", r) for k, r in IMF_WORLD.items()]
    # Each call takes about ten seconds and they do not depend on one another.
    # Four at a time keeps the run short without leaning on the API.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for key, ser in pool.map(pull, jobs):
            if ser:
                spine[key] = ser

    yr = datetime.now().year
    for skey, ind in (("gdp_growth", "gdp"), ("debt_gdp", "debt_gdp"), ("cab", "cab")):
        if skey in spine and (yr - 1) in spine[skey]:
            out[ind] = spine[skey][yr - 1]
    for skey, ind in (("world_gdp", "world_gdp"), ("ssa_gdp", "ssa_gdp")):
        if skey in spine and yr in spine[skey]:
            out[ind] = spine[skey][yr]

    horizon = max((max(v) for v in spine.values()), default="none")
    log(f"    imf: {len(spine)} series, forecasts to {horizon}")
    return out, spine


def src_worldbank():
    """Annual spine back to 2002. The long memory the app compares against."""
    out, spine = {}, {}

    def pull(item):
        key, code = item
        try:
            rows = get(f"https://api.worldbank.org/v2/country/KEN/indicator/{code}"
                       f"?format=json&per_page=90&date=2002:{datetime.now().year}",
                       plain=True).json()[1] or []
            ser = {int(r["date"]): r["value"] for r in rows if r["value"] is not None}
            return key, dict(sorted(ser.items())) if ser else None
        except Exception as e:
            log(f"    worldbank {key} FAILED: {type(e).__name__}: {e}")
            return key, None

    jobs = list(WB_CODES.items()) + [(f"fb_{k}", t[0]) for k, t in WB_FALLBACK.items()]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for key, ser in pool.map(pull, jobs):
            if ser:
                spine[key] = ser
    if "gdp_growth" in spine:
        out["gdp"] = list(spine["gdp_growth"].values())[-1]
    log(f"    worldbank: {len(spine)} series")
    return out, spine


def src_serrari():
    """
    Money market fund rates, from Serrari's daily comparison table.

    This closes the last big hole in the ladder. Fund rates were typed by hand
    and went stale fastest of anything: the figure this replaced was 142 days
    old and overstated the best fund by a full percentage point.

    Their published net yields match 15% withholding tax on every fund in the
    table, which independently confirms the tax assumption used here.

    `mmf_top` is the mean of the top quartile rather than the single best fund,
    because one outlier is not an investable strategy and a quartile is.
    """
    out = {}
    try:
        soup = BeautifulSoup(get("https://serrarigroup.com/ke/mmf").text, "lxml")
        table = soup.find("table")
        if table is None:
            raise RuntimeError("comparison table not found")
        rows = table.find_all("tr")
        head = [c.get_text(" ", strip=True).replace("↕", "").replace("↓", "").strip().lower()
                for c in rows[0].find_all(["th", "td"])]

        funds = []
        for r in rows[1:]:
            cells = [c.get_text(" ", strip=True) for c in r.find_all(["td", "th"])]
            if len(cells) < 7:
                continue
            d = dict(zip(head, cells))
            m = re.search(r"([\d.]+)", d.get("annual yield", "") or "")
            if not m:
                continue
            gross = float(m.group(1))
            if not (0 < gross < 40):          # a fund yielding 40% is a parse error
                continue
            funds.append({"name": d.get("fund name") or d.get("company", ""),
                          "gross": gross, "min": d.get("min. investment", "")})

        if len(funds) < 5:
            raise RuntimeError(f"only {len(funds)} funds parsed, table shape may have changed")

        funds.sort(key=lambda f: -f["gross"])
        quartile = funds[:max(1, len(funds) // 4)]
        out["mmf_top"] = round(st.mean(f["gross"] for f in quartile), 2)
        out["mmf_avg"] = round(st.mean(f["gross"] for f in funds), 2)
        log(f"    serrari: {len(funds)} funds · top quartile {out['mmf_top']}% · "
            f"average {out['mmf_avg']}% · best {funds[0]['name'][:28]} {funds[0]['gross']}%")
    except Exception as e:
        log(f"    serrari FAILED: {type(e).__name__}: {e}")
    return out


# Trading Economics republishes several Kenyan series and, usefully, puts the
# current figure in the page's meta description as plain prose. No JavaScript,
# no key, one request each.
#
# Only three are taken. The others on that site look tempting and are not:
# their FX reserves are gross official reserves including gold and SDRs, which
# is a different quantity from the CBK usable figure this app tracks, and their
# debt-to-GDP and current account are annual where this app wants the latest
# monthly or quarterly reading. Adopting a number because it shares a name with
# the one you want is how a dashboard starts lying quietly.
TE = {
    "pmi": ("manufacturing-pmi",
            r"Manufacturing PMI in Kenya[^\d]{0,40}([\d.]+)\s*points in (\w+)"
            r".*?of (\d{4})", 1.0),
    "debt": ("government-debt",
             r"Government Debt in Kenya[^\d]{0,40}([\d,.]+)\s*KES Billion in (\w+)"
             r".*?of (\d{4})", 0.001),          # billions → trillions
    "gdp": ("gdp-growth-annual",
            r"Gross Domestic Product \(GDP\) in Kenya\s+\w+\s+([\d.]+)\s*percent"
            r" in the (\w+) quarter of (\d{4})", 1.0),
}
MONTH_NUM = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"], 1)}
QUARTER_END = {"first": "03-31", "second": "06-30", "third": "09-30", "fourth": "12-31"}


def _find_table(soup, *required):
    """
    Locate a table by what its header says rather than by position. Tables get
    added and reordered; a header called 'YTM %' means the same thing wherever
    it sits on the page.

    Returns the first match only - correct where a page carries exactly one
    table of the kind asked for. A page that splits one listing across
    several identically-headed tables needs _find_tables (plural) instead,
    or this silently starves every row outside whichever one happens first.
    """
    for head, rows in _find_tables(soup, *required):
        return head, rows
    return None, []


def _find_tables(soup, *required):
    """Every table whose header matches, not just the first.

    Serrari's bond page splits its full listing across several tables that
    share one header shape - short, medium and long maturities each in their
    own <table>, all with the same ISIN/Type/.../Matures columns. Reading
    only the first one (what _find_table does) silently starved both the
    8-12 and the widened 5-15 year band of every bond outside it.
    """
    out = []
    for t in soup.find_all("table"):
        rows = t.find_all("tr")
        if len(rows) < 3:
            continue
        head = [c.get_text(" ", strip=True).replace("↕", "").replace("↓", "")
                .strip().lower() for c in rows[0].find_all(["th", "td"])]
        if all(any(r in h for h in head) for r in required):
            out.append((head, rows[1:]))
    return out


def _cell(d, *fragments):
    """The value of the first column whose (already-lowercased) header
    contains every fragment given, or "" if none matches.

    Serrari decorates every header with a sort arrow and an info icon
    ('YTM % ↕ i'), and has renamed columns before ('Maturity' -> 'Matures'),
    so an exact key lookup like d['ytm %'] breaks the moment the page's own
    markup changes even though the data underneath has not. Matching on a
    fragment survives both; it is the same reason _find_table locates a
    table by its header text rather than by position.
    """
    for k, v in d.items():
        if all(f in k for f in fragments):
            return v
    return ""


def src_serrari_bonds():
    """
    Treasury bond yields, from Serrari's live comparison of 77 issues.

    The `Type` column separates government paper ('T-Bond') from
    infrastructure paper ('Infrastructure Bond'), which is the distinction
    that matters here: infrastructure bonds are tax-exempt and sit at the top
    of the ladder because of it. The same page also lists corporate paper
    (Kenya Mortgage Refinance, LINZI and similar); that is neither, and is
    left out of both buckets rather than silently counted as government debt.

    A ten-year yield is taken as the median of everything maturing eight to
    twelve years out, rather than a single issue. One bond can be illiquid or
    oddly priced; a bucket cannot. The listing is split across several
    tables of identical shape - short, medium and long maturities each in
    their own <table> - so every one of them is read, not just the first.
    """
    out = {}
    try:
        soup = BeautifulSoup(get("https://serrarigroup.com/ke/bonds").text, "lxml")
        tables = _find_tables(soup, "ytm", "matures", "type")
        if not tables:
            raise RuntimeError("yield table not found")
        today = datetime.now(timezone.utc).date()
        bonds = []
        for head, rows in tables:
            for r in rows:
                cells = [c.get_text(" ", strip=True) for c in r.find_all(["td", "th"])]
                if len(cells) < len(head):
                    continue
                d = dict(zip(head, cells))
                m = re.search(r"([\d.]+)", _cell(d, "ytm"))
                try:
                    mat = datetime.strptime(_cell(d, "matures"), "%d %b %Y").date()
                except ValueError:
                    continue
                if not m:
                    continue
                ytm = float(m.group(1))
                if not (0 < ytm < 40):
                    continue
                t = _cell(d, "type").lower()
                if "infrastructure" in t:
                    kind = "infra"
                elif "t-bond" in t:
                    kind = "gov"
                else:
                    continue                    # corporate paper: neither bucket
                bonds.append({"ytm": ytm, "type": kind,
                              "years": (mat - today).days / 365.25})
        if len(bonds) < 10:
            raise RuntimeError(f"only {len(bonds)} bonds parsed")

        def tenyear(kind):
            band = [b["ytm"] for b in bonds if b["type"] == kind and 8 <= b["years"] <= 12]
            if len(band) < 2:                       # widen once rather than guess
                band = [b["ytm"] for b in bonds if b["type"] == kind and 5 <= b["years"] <= 15]
            return round(st.median(band), 2) if band else None

        for key, kind in (("bond10", "gov"), ("infra", "infra")):
            v = tenyear(kind)
            if v is not None:
                out[key] = v
        log(f"    serrari bonds: {len(bonds)} issues · 10yr gov {out.get('bond10')}% "
            f"· infra {out.get('infra')}%")
    except Exception as e:
        # Nothing, not the half of it that parsed before the failure. A partly
        # read table hands back numbers from the wrong columns, and a plausible
        # wrong number beats a missing one straight into the ladder.
        log(f"    serrari bonds FAILED: {type(e).__name__}: {e}")
        return {}
    return out


CBK_BILLS = "https://centralbank.go.ke/treasury-bills-on-offer/"


def _parse_date(raw):
    """A date in whatever shape the page felt like. ISO out, or None.

    CBK writes dates several ways across its own pages, and a wrong guess here
    is worse than no date: it would make a stale auction look fresh."""
    if not raw:
        return None
    raw = re.sub(r"\s+", " ", str(raw)).strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", raw)
    if m:
        try:
            return datetime(*(int(x) for x in m.groups())).date().isoformat()
        except ValueError:
            return None
    # 16/07/2026 or 16-07-2026, day first, which is how Kenya writes them
    m = re.search(r"(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})", raw)
    if m:
        d, mo, y = (int(x) for x in m.groups())
        y = y + 2000 if y < 100 else y
        try:
            return datetime(y, mo, d).date().isoformat()
        except ValueError:
            return None
    # 16 Jul 2026 / 16 July 2026 / 3rd September 2026
    raw = re.sub(r"(\d{1,2})(st|nd|rd|th)\b", r"\1", raw, flags=re.I)
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})", raw)
    if m:
        months = {mn: i for i, mn in enumerate(
            ["jan", "feb", "mar", "apr", "may", "jun",
             "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
        mo = months.get(m.group(2)[:3].lower())
        if mo:
            try:
                return datetime(int(m.group(3)), mo, int(m.group(1))).date().isoformat()
            except ValueError:
                return None
    return None


def _rate(raw):
    """A percentage out of a cell, or None. Rejects anything outside the range a
    Treasury bill can plausibly pay, because a mis-read column is far more
    likely than a 300% bill."""
    if raw is None:
        return None
    # The whole number, then a range check. Matching only the first digit or
    # two would read "300" as 30 and wave a nonsense rate straight through -
    # silently wrong is the one outcome this file exists to prevent.
    m = re.search(r"(\d+(?:\.\d+)?)", str(raw).replace(",", ""))
    if not m:
        return None
    v = float(m.group(1))
    return v if 0 < v < 40 else None


def src_cbk_bills():
    """
    Treasury bill rates, from the "Treasury Bills on Offer" panel.

    CBK split this out of its old bills-bonds/treasury-bills/ page into its own
    URL (found 19-12-2026, after 182-day sat carried forward and alerting
    stale for two weeks): that old page is now a general how-to-invest guide
    that only links to the panel, and no longer carries it at all.

    The page also carries this same heading as a plain page title, ahead of a
    cookie-consent banner, before the real panel - matching on the heading
    text alone silently grabbed that banner as "the panel" the day the new
    page's title happened to repeat it. The anchor below is whichever tenor
    heading appears first, immediately followed by "Issue Number:", which only
    the real data carries - the nav/title copy repeats the heading but never
    that pairing. Anchored on any tenor, not hardcoded to 91-DAY specifically:
    an earlier version of this fix anchored on 91-DAY alone, so a week with
    only 182 and 364 on offer (91-DAY genuinely absent some weeks) lost all
    three tenors instead of the two that were actually there - caught by the
    critic review of this same fix, before it shipped.

    Not from a table either. The page carries eight of them and none holds the
    current rates: there is an offer/maturity calendar, three enormous auction
    result archives keyed by issue number, a twelve-row sample of 91-day
    results from 2016, a 4,500-row OTC deal blotter, and two re-discount
    calculators. The first version of this function searched for a table with
    a tenor column and a rate column, found the 2016 sample, and reported a
    ten-year-old rate as current.

    The figures are in a text panel instead, one column per tenor:

        91-DAY
        Issue Number: 2698/091
        Auction Date: 3rd September 2026
        Value Dated: 7th September 2026
        Previous Average Interest Rate: 8.7692%

    which is read by regular expression over the page's text, anchored on the
    tenor headings.

    One honesty note carried into the date. The rate shown is the *previous*
    auction's average, while the date shown is the auction now on offer. Bills
    auction weekly, so the reading is dated a week before the offer rather than
    on it. Overstating freshness by a week is exactly the error that let a
    frozen 182-day rate sit unnoticed.
    """
    out = {}
    TENORS = (("91", "tbill"), ("182", "tbill182"), ("364", "tbill364"))
    try:
        txt = BeautifulSoup(get(CBK_BILLS).text, "lxml").get_text(" ", strip=True)
        m = re.search(r"\b(?:91|182|364)\s*-?\s*DAY\b(?=\s*Issue Number\s*:)", txt, re.I)
        if not m:
            raise RuntimeError("the 'Treasury Bills on Offer' panel is not on the page")
        block = txt[m.start():m.start() + 1600]

        offers = []
        for days, key in TENORS:
            # from this tenor's heading up to the next one, so a rate can never
            # be read out of a neighbouring column
            seg = re.search(rf"\b{days}\s*-?\s*DAY\b(.*?)(?=\b(?:91|182|364)\s*-?\s*DAY\b|$)",
                            block, re.I | re.S)
            if not seg:
                continue
            body = seg.group(1)
            rate = re.search(r"Average\s+Interest\s+Rate\s*:?\s*([\d.]+)\s*%", body, re.I)
            if not rate:
                continue
            v = _rate(rate.group(1))
            if v is None:
                continue
            out[key] = v
            auc = re.search(r"Auction\s+Date\s*:?\s*([0-9]{1,2}[a-z]{0,2}\s+[A-Za-z]+\s+[0-9]{4})",
                            body, re.I)
            when = _parse_date(auc.group(1)) if auc else None
            if when:
                offers.append(when)

        if not out:
            raise RuntimeError(
                "found the panel but no rates in it; first 200 characters: "
                + re.sub(r"\s+", " ", block[:200]))

        if offers:
            # the rate belongs to the auction before the one on offer
            newest = max(offers)
            out["_asof"] = (datetime.fromisoformat(newest).date()
                            - timedelta(days=7)).isoformat()
        else:
            raise RuntimeError(
                "read rates but no auction date, so their age cannot be judged: "
                + ", ".join(f"{k}={v}" for k, v in out.items()))

        # Found something is not the same as found the right thing. A bill
        # auctions weekly, so a date a year out proves the match is wrong, and
        # the parse is discarded rather than trusted.
        age = (datetime.now(timezone.utc).date()
               - datetime.fromisoformat(out["_asof"]).date()).days
        if age > 400 or age < -9:
            raise RuntimeError(
                f"panel dated {out['_asof']} ({age} days) cannot be a current auction. "
                "Values discarded: "
                + ", ".join(f"{k}={v}" for k, v in out.items() if k != "_asof"))

        missing = [d for d, k in TENORS if k not in out]
        if missing:
            log(f"    cbk bills: {', '.join(missing)}-day not in the offer panel")
        log(f"    cbk bills: 91d {out.get('tbill')}% · 182d {out.get('tbill182')}% "
            f"· 364d {out.get('tbill364')}% · auction {out.get('_asof', '?')}")
    except Exception as e:
        # Nothing, not the half that parsed before the failure.
        log(f"    cbk bills FAILED: {type(e).__name__}: {e}")
        return {}
    return out


def src_serrari_bills():
    """Treasury bill auction results: the 182 and 364-day tenors, which the
    CBK front page does not carry. The 91-day comes from CBK, which is fresher."""
    out = {}
    try:
        soup = BeautifulSoup(get("https://serrarigroup.com/ke/tbills").text, "lxml")
        head, rows = _find_table(soup, "tenor", "avg rate")
        if not rows:
            raise RuntimeError("auction table not found")
        for r in rows:
            cells = [c.get_text(" ", strip=True) for c in r.find_all(["td", "th"])]
            if len(cells) < len(head):
                continue
            d = dict(zip(head, cells))
            tenor = re.search(r"(91|182|364)", d.get("tenor", "") or "")
            rate = re.search(r"([\d.]+)", d.get("avg rate", "") or "")
            if not (tenor and rate):
                continue
            v = float(rate.group(1))
            if not (0 < v < 40):
                continue
            key = {"91": "tbill", "182": "tbill182", "364": "tbill364"}[tenor.group(1)]
            out[key] = v
            date_m = re.search(r"(\d{4}-\d{2}-\d{2})", d.get("auction date", "") or "")
            if date_m:
                out["_asof"] = date_m.group(1)
        log(f"    serrari bills: 182d {out.get('tbill182')}% · 364d {out.get('tbill364')}% "
            f"· auction {out.get('_asof', '?')}")
    except Exception as e:
        # Nothing, not the half of it that parsed before the failure. A partly
        # read table hands back numbers from the wrong columns, and a plausible
        # wrong number beats a missing one straight into the ladder.
        log(f"    serrari bills FAILED: {type(e).__name__}: {e}")
        return {}
    return out


def te_description(slug):
    html = get(f"https://tradingeconomics.com/kenya/{slug}").text
    m = re.search(r'<meta[^>]+name=["\']description["\'][^>]*content=["\']([^"\']+)', html)
    if not m:
        raise RuntimeError("no description on the page")
    return m.group(1)


def te_year(desc, month):
    """The year of the reading, when the sentence only dates the one before it.

    "increased to 7.60 percent in January from 7.40 percent in December of
    2026" is a January 2027 reading. Taking "of 2026" at its word dates every
    January figure a year early, which marks it stale the day it arrives.
    """
    prior = re.search(r"from [\d.,]+[^.]*? in (\w+) of (\d{4})", desc)
    if prior and prior.group(1).lower() in MONTH_NUM:
        return int(prior.group(2)) + (month < MONTH_NUM[prior.group(1).lower()])
    named = re.search(r"\b(20\d{2})\b", desc)
    if named:
        return int(named.group(1))
    today = datetime.now(timezone.utc).date()
    return today.year - (month > today.month)


def past_date(raw):
    """An ISO date that is not in the future, or None."""
    try:
        d = datetime.fromisoformat(str(raw)[:10]).date()
    except ValueError:
        return None
    return d.isoformat() if d <= datetime.now(timezone.utc).date() else None


def month_end(year, month):
    nxt = datetime(year + (month == 12), (month % 12) + 1, 1)
    return (nxt - timedelta(days=1)).date().isoformat()


# CBK's own rates, as Trading Economics republishes them.
TE_RATES = {"cbr": "interest-rate", "kesonia": "interbank-rate",
            "inflation": "inflation-cpi", "lending": "bank-lending-rate"}


def parse_te_rate(key, desc):
    """(value, iso date) from one description sentence. Raises if unreadable."""
    today = datetime.now(timezone.utc).date()
    if key == "cbr":
        # The sentence gives no date, so none is claimed for it.
        m = re.search(r"benchmark interest rate in Kenya was last recorded at ([\d.]+) percent", desc)
        when = None
    else:
        m = re.search(r"in Kenya [a-z ]*?(?:to|at) ([\d.]+) percent (?:in|on)"
                      r"(?: \w+day)? ([A-Z][a-z]+)(?: (\d{1,2})\b)?", desc)
        month = MONTH_NUM.get(m.group(2).lower()) if m else None
        if not month:
            raise RuntimeError("figure not found in the description")
        year = te_year(desc, month)
        when = (datetime(year, month, int(m.group(3))).date().isoformat()
                if m.group(3) else month_end(year, month))
    if not m:
        raise RuntimeError("figure not found in the description")
    if when and when > today.isoformat():
        raise RuntimeError(f"dated in the future: {when}")
    value, problem = parse_number(m.group(1), key)
    if problem:
        raise RuntimeError(problem)
    return value, when


def src_te_rates():
    out, dates = {}, {}
    for key, slug in TE_RATES.items():
        try:
            out[key], when = parse_te_rate(key, te_description(slug))
            if when:
                dates[key] = when
        except Exception as e:
            log(f"    te {key} FAILED: {type(e).__name__}: {e}")
    log(f"    trading economics rates: {out}")
    return out, dates


# ---------------------------------------------------------------------------
# Cytonn's weekly report restates the CBK auction, the MPC's bad-loan ratio and
# current account, and the money market table. Public page, robots.txt open.
# The report is fetched once, when a new one appears, and its readings are kept
# with the dates they belong to: the bad-loan ratio is only restated in the
# weeks after an MPC meeting, and in between the last one stands.
CYTONN_INDEX = "https://cytonn.com/researches"
CYTONN_REPORT = re.compile(
    r'<a href="(https://cytonnreport\.com/research/[\w-]+)"[^>]*>([^<]*Cytonn (?:Weekly|Monthly)[^<]*)</a>'
    r'.{0,600}?class="media-date">\s*(\d{1,2} \w+,? \d{4})', re.S)


def _day(raw):
    """'11 th December 2026', '20 December, 2026', '27/11/2026' -> date."""
    t = re.sub(r"(?<=\d)\s*(?:st|nd|rd|th)\b", "", raw).replace(",", "").strip()
    for fmt in ("%d %B %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(re.sub(r"\s+", " ", t), fmt).date()
        except ValueError:
            pass
    return None


class Rounded(float):
    """A yield the report printed to one decimal place or none."""


def parse_cytonn_bills(text):
    """All three yields from one passage, or none. The order and the pairing
    change weekly, so each figure is tied to the papers named before it, and
    only the level moved *to* counts, never the size of the move or the level
    moved from."""
    m = re.search(r"The yields on the government papers(.{40,700})", text)
    if not m:
        return {}
    passage = re.split(r"The chart below|T he chart below|;|The yields on the government papers",
                       m.group(1))[0]
    names = {"91": "tbill", "182": "tbill182", "364": "tbill364"}
    parts = re.split(r"((?:(?:91|182|364)-day(?:,? and |, )?)+)(?:\s*papers?)?", passage)
    rate = r"(\d{1,2}(?:\.\d+)?)%(?!\s*points)"
    out = {}
    for label, clause in zip(parts[1::2], parts[2::2]):
        days = re.findall(r"(\d+)-day", label)
        if re.search(r"\bhad\b", clause):
            return {}   # tells an older story as well; not worth guessing which is which
        if len(days) == 1:
            m = (re.search(rf"\b(?:to|at) {rate}", clause)
                 or re.search(rf"unchanged from {rate}", clause))
        elif len(days) == 2:
            m = re.search(rf"\b(?:to|at) {rate} and (?:to |at )?{rate},? respectively", clause)
        else:
            m = None
        if not m:
            return {}
        for d, raw in zip(days, m.groups()):
            value, problem = parse_number(raw, names[d])
            if problem:
                return {}
            fine = len(raw.partition(".")[2]) >= 2
            out.setdefault(names[d], value if fine else Rounded(value))
    return out if len(out) == 3 else {}


def parse_cytonn(text, published):
    """{key: (value, iso date)} from a report's text."""
    out = {}
    # The auction is on the Thursday before the report.
    auction = published - timedelta(days=(published.weekday() - 3) % 7)
    for k, v in parse_cytonn_bills(text).items():
        out[k] = (v, auction.isoformat())

    def monthly(key, m, sign=1):
        if not m or m.group(2).lower() not in MONTH_NUM:
            return
        when = month_end(int(m.group(3)), MONTH_NUM[m.group(2).lower()])
        value, problem = parse_number(m.group(1), key)
        if not problem and when <= published.isoformat():
            out[key] = (sign * value, when)
    monthly("npl", re.search(r"NPLs?\)? to gross loans (?:(?!from)[a-z ]){2,30}?([\d.]+)% in ([A-Z][a-z]+)\s*(\d{4})", text))
    monthly("cab", re.search(r"current account deficit[^.%]{0,60}? to ([\d.]+)% of GDP in the 12 months to "
                             r"([A-Z][a-z]+)\s*(\d{4})", text), sign=-1)

    m = re.search(r"Money Market Fund Yield for Fund Managers as published on "
                  r"(\d{1,2}(?:/\d{1,2}/|\s*(?:st|nd|rd|th)? [A-Z][a-z]+ )\d{4})(.{0,5000})", text)
    when = _day(m.group(1)) if m else None
    if when and when <= published:
        rows = re.findall(r"\b(\d{1,2}) [A-Z][^%]{3,120}? (\d{1,2}(?:\.\d{1,2})?)%", m.group(2))
        rates = []
        for rank, rate in rows:
            if int(rank) != len(rates) + 1:
                break
            rates.append(float(rate))
        # A later rank still in the text means a row was missed, and a table
        # cut short is the best funds only.
        cut = any(int(rank) == len(rates) + 2 for rank, _ in rows[len(rates):])
        if len(rates) >= 10 and not cut and all(0 < r < 40 for r in rates):
            top = sorted(rates, reverse=True)[:len(rates) // 4]
            out["mmf_top"] = (round(st.mean(top), 2), when.isoformat())
            out["mmf_avg"] = (round(st.mean(rates), 2), when.isoformat())
    return out


def keep_readings(kept, new, doubts=None):
    """Fold a report's readings into the kept ones, newest date winning. A yield
    printed to one decimal that only repeats the finer one already held leaves
    it in place and moves its date on. A jump of over two points in a week is a
    misreading until the next report agrees with it."""
    doubts = {} if doubts is None else doubts
    for k, (v, d) in new.items():
        old, since = kept.get(k, (None, ""))
        if d < since:
            continue
        if old is not None and k.startswith("tbill"):
            if abs(v - old) > 2:
                before = doubts.get(k)
                if not (before and before[1] < d and abs(v - before[0]) <= 2):
                    doubts[k] = [v, d]
                    log(f"    cytonn {k}: {v:g} after {old:g} needs a second report, kept {old:g}")
                    continue
            elif isinstance(v, Rounded) and abs(v - old) <= 0.051:
                v = old
        doubts.pop(k, None)
        kept[k] = [v, d]


def load_cytonn():
    """The kept readings. Anything malformed is dropped, never fatal, and the
    newest report is then read again."""
    memo = {"url": None, "readings": {}, "doubts": {}}
    try:
        with open(CYTONN) as f:
            raw = json.load(f)
        sound = True
        for part in ("readings", "doubts"):
            for k, pair in raw.get(part, {}).items():
                pair = pair if isinstance(pair, list) and len(pair) == 2 else [None, None]
                value, problem = parse_number(str(pair[0]), k)
                if problem or k not in REGISTER or not past_date(pair[1]):
                    sound = False
                    continue
                memo[part][k] = [value, past_date(pair[1])]
        memo["url"] = raw.get("url") if sound and memo["readings"] else None
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, IndexError, AttributeError, TypeError) as e:
        log(f"    cytonn.json unreadable, starting again: {type(e).__name__}")
    return memo


def read_cytonn_report(memo, url, raw_date):
    published = _day(raw_date)
    if not published or published > datetime.now(timezone.utc).date() + timedelta(days=1):
        raise RuntimeError(f"unreadable report date {raw_date!r}")
    text = BeautifulSoup(get(url, tries=2).text, "lxml").get_text(" ", strip=True)
    new = parse_cytonn(re.sub(r"\s+", " ", text), published)
    keep_readings(memo["readings"], new, memo["doubts"])
    if "tbill" in new:
        memo["url"] = url
    else:
        # Not marked as read, so a parser fix picks it up on the next run.
        log(f"    cytonn: no bill yields read from {url}, wording may have changed")
    # Saved page by page: the site drops connections when read quickly.
    if not (DRY or SOURCES):
        _atomic_write_json(CYTONN, memo, mode=0o600)


def src_cytonn():
    """Readings and their dates. A failure returns the last ones, marked cached
    so a dead network is never mistaken for a live source."""
    memo = load_cytonn()
    cached = True
    try:
        reports = CYTONN_REPORT.findall(get(CYTONN_INDEX, tries=2).text)
        if not reports:
            raise RuntimeError("no weekly report on the index, page may have changed")
        # One page when a new report is out; three on the very first run, so
        # the figures a single week leaves out are there from the start.
        if not memo["readings"]:
            for url, _, raw in reversed(reports[1:3]):
                try:
                    read_cytonn_report(memo, url, raw)
                except Exception as e:
                    log(f"    cytonn: older report skipped: {type(e).__name__}: {e}")
                time.sleep(5)
        if reports[0][0] != memo["url"]:
            read_cytonn_report(memo, reports[0][0], reports[0][2])
        cached = False
    except Exception as e:
        log(f"    cytonn FAILED: {type(e).__name__}: {e}")
    out = {k: v for k, (v, _) in memo["readings"].items()}
    log(f"    cytonn{' (kept from last report)' if cached else ''}: {out}")
    if cached:
        out["_cached"] = True
    return out, {k: d for k, (_, d) in memo["readings"].items()}


def src_te():
    """PMI, the debt stock and quarterly GDP, from Trading Economics."""
    out, dates = {}, {}
    for key, (slug, pattern, scale) in TE.items():
        try:
            desc = te_description(slug)
            mm = re.search(pattern, desc)
            if not mm:
                raise RuntimeError("figure not found in the description")
            value = float(mm.group(1).replace(",", "")) * scale
            period, year = mm.group(2).lower(), mm.group(3)
            if period in QUARTER_END:
                dates[key] = f"{year}-{QUARTER_END[period]}"
            elif period in MONTH_NUM:
                mnum = MONTH_NUM[period]
                dates[key] = month_end(te_year(desc, mnum), mnum)
            value, problem = parse_number(str(round(value, 4)), key)
            if problem:
                log(f"    te {key}: {problem}")
                continue
            out[key] = value
        except Exception as e:
            log(f"    te {key} FAILED: {type(e).__name__}: {e}")
    log(f"    trading economics: {len(out)} values {dict(out)}")
    return out, dates


def src_te_bond10():
    """The 10-year government bond, Trading Economics' own quoted benchmark.

    A second live rung for bond10, between Serrari's band-averaged scrape and
    the typed figure in manual.json: this page carries one issue dated to the
    day, not a band across many, so it is parsed separately from the rest of
    `TE` rather than forced through src_te()'s month/quarter-end dating, which
    would misdate it exactly the way a late-pasted report once misdated a
    month-end close elsewhere in this project.
    """
    out, dates = {}, {}
    try:
        desc = te_description("government-bond-yield")
        mm = re.search(r"Kenya 10Y Bond Yield (?:eased|rose|increased|decreased|"
                       r"fell|climbed|dropped|held steady|was steady|"
                       r"remained steady|closed)\s+(?:to|at)?\s*([\d.]+)%\s+on\s+"
                       r"(\w+)\s+(\d{1,2}),\s*(\d{4})",
                       desc)
        if not mm:
            raise RuntimeError("figure not found in the description")
        month = MONTH_NUM.get(mm.group(2).lower())
        if not month:
            raise RuntimeError(f"unrecognised month {mm.group(2)!r}")
        value, problem = parse_number(mm.group(1), "bond10")
        if problem:
            raise RuntimeError(problem)
        dates["bond10"] = f"{mm.group(4)}-{month:02d}-{int(mm.group(3)):02d}"
        out["bond10"] = value
    except Exception as e:
        log(f"    te bond10 FAILED: {type(e).__name__}: {e}")
    log(f"    trading economics bond10: {out.get('bond10')}")
    return out, dates


def src_fx():
    """Fallback currency crosses for the pairs CBK does not post."""
    out = {}
    try:
        d = get("https://open.er-api.com/v6/latest/USD", plain=True).json()
        kes = d["rates"]["KES"]
        out["kes_usd"] = round(kes, 2)
        for cur, key in (("EUR", "kes_eur"), ("GBP", "kes_gbp"),
                         ("CHF", "kes_chf"), ("CNY", "kes_cny")):
            if d["rates"].get(cur):
                out[key] = round(kes / d["rates"][cur], 2)
    except Exception as e:
        log(f"    fx FAILED: {type(e).__name__}: {e}")
    return out


# How old a typed figure may be before it stops being current. A rate you last
# checked in March is not a rate, it is a memory.
MANUAL_CADENCE = {
    # inflation is scraped from CBK and mmf_* from Serrari, so neither appears here
    # Cycle PLUS publication lag, not cycle alone. Quarterly GDP is not
    # published the day the quarter ends - KNBS releases it about three months
    # later - so a 155-day-old GDP reading is a normal one, and flagging it
    # taught the reader to ignore the flag. The threshold is what "overdue"
    # actually means for each series: how long after which a figure of this
    # kind genuinely should have been replaced.
    "pmi": 45,            # monthly, out in the first week of the next month
    "npl": 90,            # monthly, CBK bank supervision runs a month or two behind
    # The 182-day auctions weekly. Letting a typed one stand for three weeks
    # meant three missed auctions could pass without the app saying a word.
    "tbill182": 10, "tbill364": 45, "bond10": 45, "infra": 45,
    "debt": 120,          # monthly, Treasury publishes a couple of months back
    "debt_gdp": 200,      # quarterly in practice, and lags the debt stock
    "gdp": 200,           # quarterly, KNBS about three months behind the quarter
    # Not quarterly BOP statistics, which do lag like debt_gdp above. CBK
    # restates this as a rolling 12-month % of GDP in every MPC press release
    # (bi-monthly, ~60 days apart: -3.0% as of 30-06-2026 in the August
    # release, -3.1% as of 31-08-2026 by the October one), so a reading held
    # for 200 days was already a full MPC cycle behind and nothing said so.
    "cab": 75,
}


# A published Google Sheet, read as CSV. No key, no OAuth, no service account:
# publishing to the web makes it readable by anyone with the link, which is fine
# for figures the government already published.
#
# Set KP_SHEET to the sheet id, or leave it blank to use manual.json instead.
SHEET_ID = os.environ.get("KP_SHEET", "").strip()
SHEET_TAB = os.environ.get("KP_SHEET_TAB", "").strip()   # optional gid

# What each figure could plausibly be. A typed number outside its range is far
# more likely a slip than a real reading, and a wrong rate here corrupts the
# ladder silently, which is worse than a missing one.
PLAUSIBLE = {
    "npl": (0, 60), "pmi": (20, 80),
    "lending": (0, 40), "cbr": (0, 40), "kesonia": (0, 40), "inflation": (-5, 60),
    "cab": (-30, 20), "gdp": (-20, 25), "debt": (0, 100), "debt_gdp": (0, 250),
    "tbill": (0, 40), "tbill182": (0, 40), "tbill364": (0, 40),
    "bond10": (0, 40), "infra": (0, 40), "mmf_top": (0, 40), "mmf_avg": (0, 40),
}


def parse_number(raw, key):
    """
    Turn a typed cell into a number, or say why it cannot.

    Commas are the trap. '4,047' is four thousand; '12,80' is somebody typing a
    decimal comma. Stripping both gives 1280, and a bond at 1280% would sail
    through every other check in this file. So a comma is only removed when it
    genuinely separates groups of three.
    """
    t = raw.replace("%", "").replace(" ", "").strip()
    if "," in t:
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", t):
            t = t.replace(",", "")                      # 4,047.48 → 4047.48
        else:
            return None, f"{key}: '{raw}' is ambiguous (use a full stop, not a comma)"
    try:
        v = float(t)
    except ValueError:
        return None, f"{key}: '{raw}' is not a number"
    lo, hi = PLAUSIBLE.get(key, (float("-inf"), float("inf")))
    if not (lo <= v <= hi):
        return None, f"{key}: {v:g} is outside the plausible range {lo}–{hi}"
    return v, None


def src_sheet():
    """
    Twelve numbers a month is tabular data, so it belongs in a table rather than
    in hand-edited JSON over SSH. Edit it in the Sheets app on the phone; the
    collector reads it on the next run.

    Expected columns, header row required, order and case unimportant:

        key        value    asOf          notes
        mmf_top    12.10    2026-08-01    ICEA LION Money Market
        inflation  6.49     2026-07-31    KNBS release

    Unknown keys are ignored, so notes rows and blank lines cost nothing. A row
    with a bad number or an unreadable date is skipped and reported rather than
    silently poisoning the ladder.
    """
    if not SHEET_ID:
        return {}, {}, []
    url = (f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv"
           + (f"&gid={SHEET_TAB}" if SHEET_TAB else ""))
    try:
        text = get(url, plain=True).text
    except Exception as e:
        log(f"    sheet unreachable: {e}")
        return {}, {}, [f"sheet unreachable: {e}"]

    out, dates, problems = {}, {}, []
    try:
        rows = list(csv.DictReader(io.StringIO(text)))
    except Exception as e:
        return {}, {}, [f"sheet unparseable: {e}"]

    for row in rows:
        clean = {(k or "").strip().lower(): (v or "").strip()
                 for k, v in row.items() if k}
        key = clean.get("key", "")
        if not key or key.startswith("#"):
            continue
        raw = clean.get("value", "")
        if raw == "":
            continue
        value, problem = parse_number(raw, key)
        if problem:
            problems.append(problem)
            continue
        out[key] = value
        d = clean.get("asof") or clean.get("as of") or clean.get("date") or ""
        if d:
            try:
                dates[key] = datetime.fromisoformat(d[:10]).date().isoformat()
            except ValueError:
                problems.append(f"{key}: date '{d}' unreadable")
    log(f"    sheet: {len(out)} values, {len(dates)} dated"
        + (f", {len(problems)} problems" if problems else ""))
    for p in problems:
        log(f"      ! {p}")
    return out, dates, problems


def src_manual():
    """
    The last resort once every live source for a key has failed. NPLs have no
    live source at all, so they live here permanently. Everything else typed
    in (the longer bills, the 10-year bond, the Stanbic PMI, the debt stock,
    quarterly GDP, your own money market rate) carries at least one live
    source ahead of it; a healthy run should rarely, if ever, actually read
    one of these figures.

    Each entry may carry the date it was published:

        "mmf_top": {"value": 12.10, "asOf": "2026-08-01"}

    A bare number still works but counts as undated, and undated is treated as
    stale. Six of the ten rungs on the ladder come from this file, and a
    confidently wrong ladder is worse than no ladder at all.
    """
    if not os.path.exists(MANUAL):
        return {}, {}
    try:
        raw = json.load(open(MANUAL))
        out, dates = {}, {}
        for k, v in raw.items():
            if k.startswith("_"):
                continue
            raw = v["value"] if isinstance(v, dict) and "value" in v else v
            value, problem = parse_number(str(raw), k)
            if problem:
                log(f"      ! {problem}")
                continue
            out[k] = value
            if isinstance(v, dict) and v.get("asOf"):
                dates[k] = v["asOf"]
        undated = [k for k in out if k not in dates]
        log(f"    manual: {len(out)} typed values, {len(undated)} undated")
        return out, dates
    except Exception as e:
        log(f"    manual.json unreadable: {e}")
        return {}, {}


def manual_freshness(dates):
    """
    Age each figure against its own publication cadence.

    Anything outside MANUAL_CADENCE has a live source (inflation from CBK,
    money market rates from Serrari), so it carries its date but can never be
    stale. It refreshes itself.
    """
    today = datetime.now(timezone.utc).date()
    out = {}
    for k, d in dates.items():
        if k in MANUAL_CADENCE:
            continue
        try:
            age = (today - datetime.fromisoformat(d[:10]).date()).days
        except Exception:
            age = None
        out[k] = {"asOf": d, "ageDays": age, "stale": False, "why": "live source"}
    for k, cadence in MANUAL_CADENCE.items():
        d = dates.get(k)
        if not d:
            out[k] = {"asOf": None, "ageDays": None, "stale": True,
                      "why": "no date recorded"}
            continue
        try:
            age = (today - datetime.fromisoformat(d).date()).days
        except Exception:
            out[k] = {"asOf": d, "ageDays": None, "stale": True,
                      "why": "date unreadable"}
            continue
        out[k] = {"asOf": d, "ageDays": age, "stale": age > cadence,
                  "why": f"{age} days old, expected within {cadence}"}
    return out


# ===========================================================================
# RECONCILIATION
# ===========================================================================
# When a typed figure has gone past its own release cycle, an automatic source,
# even an annual one, is more honest than a number nobody has touched in
# months. The substitution is only ever made in that direction, and the app is
# told, so a lagging annual figure is never dressed up as this month's reading.
def apply_fallbacks(values, prov, fresh, spine):
    used = []
    for key, (code, caveat, relabel) in WB_FALLBACK.items():
        series = spine.get(f"fb_{key}")
        if not series:
            continue
        f = fresh.get(key, {})
        typed_ok = values.get(key) is not None and not f.get("stale", True)
        if typed_ok:
            continue
        year = max(series)
        # Old beats older: a late reading keeps its place, flagged, unless the
        # annual figure is actually newer.
        if values.get(key) is not None and (
                f["asOf"] > f"{year}-12-31" if f.get("asOf") else prov.get(key) == "carried"):
            continue
        v = series[year]
        values[key] = round(v, 3)
        prov[key] = "worldbank"
        fresh[key] = {"asOf": f"{year}-12-31", "ageDays": None, "stale": False,
                      "why": f"fell back to {caveat}"}
        used.append({"id": key, "year": year, "value": round(v, 3),
                     "caveat": caveat, "relabel": relabel})
    return used


def reconcile(by_source):
    """
    Highest-ranked source that holds the number wins. The loser is recorded,
    not discarded. Nothing is averaged: averaging two vintages produces a third
    figure nobody published, which is worse than either.
    """
    values, prov, disagree = {}, {}, []
    ids = {k for d in by_source.values() for k in d if not k.startswith("_")}
    for ind in ids:
        order = PRECEDENCE.get(ind, sorted(by_source))
        have = [(s, by_source[s][ind]) for s in order
                if isinstance(by_source.get(s, {}).get(ind), (int, float))]
        have += [(s, d[ind]) for s, d in by_source.items()
                 if s not in order and isinstance(d.get(ind), (int, float))]
        if not have:
            continue
        win_src, win_val = have[0]
        values[ind], prov[ind] = win_val, win_src
        tol = TOLERANCE.get(ind, TOLERANCE["_default"])
        for s, v in have[1:]:
            gap = abs(v - win_val) / (abs(win_val) or 1)
            if gap > tol:
                disagree.append({"id": ind, "label": REGISTER.get(ind, (ind,))[0],
                                 "kept": win_src, "keptValue": round(win_val, 3),
                                 "other": s, "otherValue": round(v, 3),
                                 "gapPct": round(gap * 100, 1)})
    return values, prov, disagree


def load_state():
    state = {}
    if os.path.exists(STATE):
        try:
            with open(STATE) as f:
                state = json.load(f)
        except (OSError, ValueError) as e:
            log(f"  state file unreadable, starting fresh: {e}")
    if not isinstance(state, dict):
        state = {}
    for k in ("lastGood", "seenAt", "asOf", "from", "alerted", "teSince"):
        if not isinstance(state.get(k), dict):
            state[k] = {}
    return state


# Figures a live source normally supplies. Typed, they only fill a gap, and age
# from their published date instead of counting as seen today on every run.
STANDINS = ("kesonia", "tbill", "cbr", "discount", "inflation", "lending",
            "savings", "deposit")


def take_standins(man_vals, man_dates):
    """Lift the typed stand-ins out of the ordinary typed lane, dated.

    Left there they would reach reconcile() as a live reading, count as seen
    today on every run, and never go stale however old they got. One with no
    usable date, or a future one, is refused for the same reason.
    """
    out = {}
    for k in STANDINS:
        v, d = man_vals.pop(k, None), man_dates.pop(k, None)
        if v is None:
            continue
        when = past_date(d)
        if not when:
            log(f"    typed {k} ignored: it needs a past asOf date, got {d!r}")
            continue
        out[k] = (v, when)
    return out


def release_limit(ind, freq):
    """Days after a period ends before its figure is late: the release cycle,
    never less than the plain frequency."""
    return max(STALE_DAYS.get(freq, 60), BACKUP_DAYS.get(ind, MANUAL_CADENCE.get(ind, 0)))


def carry_forward(values, prov, state, standins=None, fresh=None):
    """A source going down must never blank an indicator. Carry the last good
    reading and label its age. A gap in a chart is a lie.

    Age runs from the day a figure was published wherever that is known, not
    from the day it was last fetched: October's lending rate does not become
    new because a page repeated it in February. A typed stand-in replaces the
    carried reading only when it is at least as recent."""
    today = datetime.now(timezone.utc).date()
    carried = []
    standins, fresh = standins or {}, fresh or {}
    state.setdefault("from", {})
    published = state.setdefault("asOf", {})
    for ind, (label, group, unit, direction, freq) in REGISTER.items():
        when = past_date(fresh.get(ind, {}).get("asOf"))
        # When the best source is away for a day, the next one may only have an
        # older figure. The newer one we already hold stands. CBK is taken at
        # its word, and a typed figure may correct an earlier typed one.
        if (values.get(ind) is not None and when and (published.get(ind) or "") > when
                and prov.get(ind) not in ("cbk", "cbkbills")
                and not (prov.get(ind) == "manual" and state["from"].get(ind) == "manual")):
            values.pop(ind)
        if values.get(ind) is not None:
            state["lastGood"][ind] = values[ind]
            state["seenAt"][ind] = today.isoformat()
            state["from"][ind] = prov.get(ind)
            published[ind] = when
            continue
        source = "carried"
        if ind in standins and standins[ind][1] >= (published.get(ind) or state["seenAt"].get(ind) or ""):
            state["lastGood"][ind], published[ind] = standins[ind]
            state["seenAt"][ind] = published[ind]
            state["from"][ind] = source = "manual"
        lg = state["lastGood"].get(ind)
        if lg is None:
            continue
        known = published.get(ind)
        since = known or state["seenAt"].get(ind)
        age = (today - datetime.fromisoformat(since).date()).days if since else 999
        # A period's figure is already weeks old when it comes out, so a
        # published date is held to the release cycle, a fetch date to the
        # plain frequency.
        limit = release_limit(ind, freq) if known else STALE_DAYS.get(freq, 60)
        values[ind], prov[ind] = lg, source
        carried.append({"id": ind, "label": label, "ageDays": age, "asOf": known,
                        "stale": age > limit})
    return carried


# ===========================================================================
# LAYER 1 · THE LADDER
# ===========================================================================
# Kenyan withholding tax on interest, resident individuals. These are defaults;
# the app lets you override all three, so the ladder you see is computed there. The tax firms
# (EY, Cliffe Dekker, FNJ) agree on 15% for bills and short bonds, 10% for
# bonds of ten years or more, and full exemption for infrastructure bonds.
# One retail aggregator claims bills are exempt for individuals; no tax
# practice corroborates it, so 15% is used and the claim is surfaced in the
# app as a disagreement rather than silently resolved.
TAX = {"tbill": 0.15, "tbill182": 0.15, "tbill364": 0.15, "bond10": 0.10,
       "infra": 0.00, "mmf": 0.15, "deposit": 0.15, "savings": 0.15,
       "dividend": 0.05, "cash": 0.0}


def build_ladder(v, fresh=None):
    """
    After-tax real return on everything you could hold. Nominal yield is the
    energy, inflation is the entropy, what survives is the bar.

    Every rung carries the age of the rate behind it. Six of the ten come from
    a file you type by hand, so a rung with no date, or a date two months old,
    is marked rather than quietly ranked alongside a rate scraped this morning.
    Nothing here is a recommendation: it is arithmetic on published rates.
    """
    tax, fresh = TAX, fresh or {}
    infl = v.get("inflation")
    if infl is None:
        return []

    rows = [
        ("infra",    "Infrastructure bond",  v.get("infra"),    tax["infra"],    "tax-exempt"),
        ("bond10",   "10-year bond",         v.get("bond10"),   tax["bond10"],   "10% WHT"),
        ("mmf_top",  "Top-quartile MMF",     v.get("mmf_top"),  tax["mmf"],      "15% WHT"),
        ("mmf_avg",  "MMF industry average", v.get("mmf_avg"),  tax["mmf"],      "15% WHT"),
        ("tbill364", "364-day bill",         v.get("tbill364"), tax["tbill364"], "15% WHT"),
        ("tbill182", "182-day bill",         v.get("tbill182"), tax["tbill182"], "15% WHT"),
        ("tbill",    "91-day bill",          v.get("tbill"),    tax["tbill"],    "15% WHT"),
        ("deposit",  "Bank fixed deposit",   v.get("deposit"),  tax["deposit"],  "15% WHT"),
        ("savings",  "Bank savings account", v.get("savings"),  tax["savings"],  "15% WHT"),
        ("cash",     "Cash",                 0.0,               0.0,             "no tax, no yield"),
    ]
    out = []
    for rid, label, gross, t, note in rows:
        if gross is None:
            continue
        net = gross * (1 - t)
        real = net - infl
        f = fresh.get(rid, {})
        # The 0.05 floor on "real" stops a division near zero, but a real
        # return just above it (say 0.06%) still produces "1,200.0 years" -
        # arithmetically correct and useless as a figure a reader would act
        # on. Cap the output itself rather than chase the right floor for
        # "real": past 100 years nothing is being communicated except that
        # the return is thin, which "real" already says on its own.
        doubling = round(72 / real, 1) if real > 0.05 else None
        out.append({"id": rid, "label": label, "gross": round(gross, 2),
                    "taxPct": round(t * 100), "net": round(net, 2),
                    "real": round(real, 2), "note": note,
                    "doublingYears": doubling if doubling and doubling < 100 else None,
                    "asOf": f.get("asOf"), "ageDays": f.get("ageDays"),
                    "stale": bool(f.get("stale")) if rid != "cash" else False,
                    "typed": rid in MANUAL_CADENCE})
    out.sort(key=lambda r: -r["real"])
    return out


# ===========================================================================
# LAYER 2 · THE CHAIN
# ===========================================================================
# Kenya's monetary transmission, with the lags the CBK's own research puts on
# each link. The point is not precision. It is that a move already visible at
# one end has not yet shown up at the other, and that gap is knowable.
CHAIN = [
    ("cbr",       "Policy rate",      0,  "The MPC decides"),
    ("kesonia",   "Overnight money",  0,  "Follows the policy rate within days"),
    ("tbill",     "91-day bill",      1,  "The market's first opinion on policy"),
    ("lending",   "Lending rate",     5,  "Banks reprice slowly and downward last"),
    ("gdp",       "GDP growth",      11,  "Activity follows the cost of borrowing, at a long remove"),
]


def build_chain(v, hist):
    """
    Walk the chain and mark, at each link, whether it has already moved in
    response to the link before it. A link that has not yet moved is the part
    of the story that has not been priced.

    On a fresh install there is no log to compare against. That is reported as
    'waiting', not as 'has not moved': an absence of evidence dressed up as a
    signal is the single easiest way to make a dashboard lie.
    """
    out = []
    for ind, label, lag, why in CHAIN:
        cur = v.get(ind)
        if cur is None:
            continue
        past = [h["values"][ind] for h in hist
                if isinstance(h.get("values", {}).get(ind), (int, float))]
        trend, status = None, "waiting"
        if len(past) >= 3:
            trend = round(past[-1] - past[max(0, len(past) - 6)], 2)
            status = "moved" if abs(trend) > 0.05 else "still"
        out.append({"id": ind, "label": label, "lagMonths": lag, "why": why,
                    "value": round(cur, 2), "move": trend, "status": status,
                    "readings": len(past)})
    return out


# ===========================================================================
# LAYER 3 · LEADING INDICATORS
# ===========================================================================
# Each pair is one signal that typically moves before its target, with the
# lag published research gives it - the same honesty as CHAIN's own lags:
# stated from outside research, not regressed from the few months of history
# this system has logged so far. Brent and KES/USD both feed inflation
# through the same channel - landed fuel cost - so both are kept, because the
# reader who watches one and not the other misses half the pressure.
LEADING = [
    ("brent", "Brent crude", "inflation", "Headline inflation", "4 to 8 weeks",
     "Landed fuel cost sets pump prices, and pump prices move the transport line of CPI"),
    ("kes_usd", "KES/USD", "inflation", "Headline inflation", "4 to 8 weeks",
     "A weaker shilling raises the cost of everything bought in dollars, fuel included"),
    ("inflation", "Headline inflation", "cbr", "Central Bank Rate", "about one MPC cycle",
     "The MPC's own target is inflation, so a sustained move here is what the next decision responds to"),
    ("pmi", "Stanbic PMI", "gdp", "GDP growth", "about a quarter",
     "New orders and output lead actual production, which is what a PMI survey is built to measure"),
    ("fed_funds", "US Fed funds", "kes_usd", "KES/USD", "4 to 6 weeks",
     "Tighter dollar policy pulls capital out of frontier markets, and the shilling absorbs it"),
]


def build_leading(sig):
    """
    For each pair, the indicator's own recent direction and how many readings
    it has held that direction - a streak, not a probability. 'sig' already
    carries a distinct-level history per indicator (score() built it for the
    same reason CHAIN needs one: so a series read daily and one read monthly
    say the same thing). Three distinct levels is the floor for saying
    anything about direction at all; short of that this reports 'waiting',
    same as CHAIN does on a fresh install rather than guessing.
    """
    g = {s["id"]: s for s in sig}
    out = []
    for lid, llabel, tid, tlabel, lag, why in LEADING:
        s = g.get(lid)
        if s is None:
            continue
        levels = s["hist"]
        streak, direction = 0, 0
        for i in range(len(levels) - 1, 0, -1):
            step = levels[i] - levels[i - 1]
            if step == 0:
                break
            d = 1 if step > 0 else -1
            if direction == 0:
                direction, streak = d, 1
            elif d == direction:
                streak += 1
            else:
                break
        ready = len(levels) >= 3
        out.append({"id": lid, "label": llabel, "value": s["value"], "unit": s["unit"],
                    "target": tid, "targetLabel": tlabel, "lag": lag, "why": why,
                    "state": s["state"] if ready else "waiting",
                    "dir": direction if ready else 0,
                    "streak": streak if ready else 0})
    return out


# ===========================================================================
# LAYER 4 · THE BREAKS
# ===========================================================================
# Each relationship is defined once: how to compute it, a fallback range taken
# from published Kenyan history, and what a reading outside that range means.
# The fallback is a judgement. Once the log holds enough observations the range
# is computed from the data instead, and the app says which it is showing.
BREAK_SPECS = [
    {
        "name": "Bank margin over policy", "unit": "pp", "fallback": (3.5, 5.5),
        "calc": lambda v, s: (v["lending"] - v["cbr"])
            if v.get("lending") is not None and v.get("cbr") is not None else None,
        "why": "Average lending rate less the Central Bank Rate.",
        "hi": "Banks are holding spreads wide while policy eases. Transmission is "
              "incomplete, so more of the cut has yet to reach borrowers, and more "
              "of the fall in lending rates is still to come.",
        "lo": "Spreads are unusually thin. Bank margins are being squeezed.",
    },
    {
        "name": "91-day over policy", "unit": "pp", "fallback": (-1.0, 0.75),
        "calc": lambda v, s: (v["tbill"] - v["cbr"])
            if v.get("tbill") is not None and v.get("cbr") is not None else None,
        "why": "91-day bill less the Central Bank Rate.",
        "hi": "The market is demanding more than policy to fund the state. Either "
              "supply pressure or a view that the easing cycle is finished.",
        "lo": "Bills are trading below policy. The market expects further cuts.",
    },
    {
        "name": "Sovereign spread", "unit": "pp", "fallback": (7.0, 11.0),
        "calc": lambda v, s: (v["bond10"] - v["us10y"])
            if v.get("bond10") is not None and v.get("us10y") is not None else None,
        "why": "Kenya 10-year less the US 10-year.",
        "hi": "Kenya is paying an unusually large premium over the risk-free world. "
              "Foreign money is being paid well to stay, and the state is paying "
              "dearly to borrow.",
        "lo": "The premium is thin by Kenyan standards. Foreign appetite is strong, "
              "which is pleasant while it lasts and reverses quickly when it does not.",
    },
    {
        "name": "Real deposit rate", "unit": "pp", "fallback": (-1.0, 2.0),
        "calc": lambda v, s: (v["deposit"] - v["inflation"])
            if v.get("deposit") is not None and v.get("inflation") is not None else None,
        "why": "Average deposit rate less headline inflation.",
        "hi": "Banks are paying savers well above inflation, which is rare and does "
              "not usually last.",
        "lo": "Bank deposits are losing purchasing power. Money sitting in a bank is "
              "being taxed by inflation.",
    },
    {
        "name": "Market cap to GDP", "unit": "%", "fallback": (15.0, 30.0),
        "calc": lambda v, s: (v["mktcap"] / (list(s["gdp_usd"].values())[-1] / 1e9
                              * v["kes_usd"]) * 100)
            if v.get("mktcap") and v.get("kes_usd") and s.get("gdp_usd") else None,
        "why": "NSE market capitalisation as a share of GDP.",
        "hi": "The market is large against the economy behind it. Re-ratings from "
              "here have historically needed earnings to arrive.",
        "lo": "The market is small against the economy. Historically where the good "
              "entry points have been.",
    },
    {
        "name": "Overnight against policy", "unit": "pp", "fallback": (-0.5, 0.5),
        "calc": lambda v, s: (v["kesonia"] - v["cbr"])
            if v.get("kesonia") is not None and v.get("cbr") is not None else None,
        "why": "KESONIA less the Central Bank Rate.",
        "hi": "Overnight money is trading above policy. Liquidity is tight.",
        "lo": "Overnight money is below policy. The system is flush.",
    },
]

DERIVE_MIN = 24          # observations before a computed range is trustworthy


def percentile(sorted_vals, p):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def build_breaks(v, spine, hist):
    """
    Relationships that normally hold, and where they sit now. A ratio inside its
    usual range tells you nothing. One outside it is either a mispricing or a
    regime change, and both are worth knowing before everyone else.

    The range is computed from this system's own logged history once there are
    enough observations: the 10th to 90th percentile of what has actually been
    seen. Until then it falls back to a range read off published Kenyan history,
    and says so. An app whose headline claim is "this is mispriced" owes you the
    provenance of the yardstick.
    """
    out = []
    for spec in BREAK_SPECS:
        try:
            value = spec["calc"](v, spine)
        except Exception:
            value = None
        if value is None:
            continue

        # A historical row missing an input simply has no value for this
        # relationship. Expected as the log fills in, not an error.
        # The log takes a snapshot every run, but a monthly series (the lending
        # rate) or a bi-monthly one (the CBR) repeats the same print for weeks.
        # Counting each repeat as a reading made 39 snapshots of two prints look
        # like history and collapsed the range to 5.63-5.64. Only a change is a
        # new observation, so runs of the same value count once.
        past, prev = [], None
        for h in hist:
            try:
                x = spec["calc"](h.get("values", {}), spine)
            except (KeyError, TypeError, ZeroDivisionError):
                continue
            if x is None:
                continue
            key = round(x, 6)
            if key == prev:
                continue
            past.append(x)
            prev = key

        if len(past) >= DERIVE_MIN:
            sp = sorted(past)
            lo, hi = percentile(sp, 0.10), percentile(sp, 0.90)
            basis, n = "derived", len(past)
        else:
            lo, hi = spec["fallback"]
            basis, n = "judgement", len(past)

        if value > hi:
            state, reading = "high", spec["hi"]
        elif value < lo:
            state, reading = "low", spec["lo"]
        else:
            state, reading = "normal", "Inside its usual range."

        out.append({"name": spec["name"], "value": round(value, 2),
                    "unit": spec["unit"], "normalLo": round(lo, 2),
                    "normalHi": round(hi, 2), "state": state, "reading": reading,
                    "why": spec["why"], "basis": basis, "n": n,
                    "basisNote": (f"Range is the 10th to 90th percentile of {n} "
                                  f"distinct readings this system has logged.")
                                 if basis == "derived" else
                                 (f"Range read off published Kenyan history, not yet "
                                  f"computed. {n} of {DERIVE_MIN} distinct readings logged.")})
    return out


def build_call(ladder, chain, breaks):
    """
    One paragraph tying the three layers together. The thing to read first.

    There is deliberately no single score. A composite that weights the currency
    the same as debt service is not measuring anything; it just feels like it is.
    """
    L = []
    if ladder:
        top = ladder[0]
        pos = [r for r in ladder if r["real"] > 0]
        L.append(f"Real yields are {'positive' if len(pos) > len(ladder)/2 else 'thin'}: "
                 f"{len(pos)} of {len(ladder)} instruments beat inflation after tax. "
                 f"{top['label']} leads at {top['real']:+.2f}% real.")
        losing = [r for r in ladder if r["real"] < 0]
        if losing:
            L.append(f"{len(losing)} lose purchasing power, worst being "
                     f"{losing[-1]['label'].lower()} at {losing[-1]['real']:+.2f}%.")
    still = [c for c in chain if c["status"] == "still"]
    waiting = [c for c in chain if c["status"] == "waiting"]
    if still:
        L.append("Holding still in the chain: " +
                 ", ".join(c["label"].lower() for c in still) +
                 "; that is the part not yet priced.")
    elif waiting:
        L.append(f"The chain needs {3 - max((c['readings'] for c in waiting), default=0)} "
                 f"more readings before it can show movement.")
    off = [b for b in breaks if b["state"] != "normal"]
    if off:
        L.append("Outside their usual range: " +
                 ", ".join(f"{b['name'].lower()} at {b['value']}{b['unit']}"
                           for b in off[:3]) + ".")
    return " ".join(L)


# ===========================================================================
# SCORING
# ===========================================================================
def read_log(limit=400):
    if not os.path.exists(LOG):
        return []
    rows, skipped = [], 0
    with open(LOG) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    skipped += 1
    if skipped:
        log(f"  history: skipped {skipped} malformed lines")
    return rows[-limit:]


def distinct_levels(seq):
    """Collapse runs of identical readings.

    History is kept one row per collection run, so how often the collector runs
    decides how many points a sparkline has. At twice a month, twenty-four
    points of inflation was two years of monthly prints. Run it daily and the
    same twenty-four points become three and a half weeks of a figure that only
    moves monthly - a dead flat line about a series that moves all the time.

    Collapsing repeats makes the line mean "the levels this has taken" rather
    than "the times we happened to look", which is both more useful and immune
    to the schedule.
    """
    out = []
    for v in seq:
        if not out or abs(out[-1] - v) > 1e-9:
            out.append(v)
    return out


def score(values, prov, hist, carried):
    stale = {c["id"] for c in carried if c["stale"]}
    ages = {c["id"]: c["ageDays"] for c in carried}
    out = []
    for ind, (label, group, unit, direction, freq) in REGISTER.items():
        v = values.get(ind)
        if v is None:
            continue
        past = [h["values"][ind] for h in hist
                if isinstance(h.get("values", {}).get(ind), (int, float))]
        prior = past[-1] if past else None
        delta = (v - prior) if prior is not None else None
        z = None
        if len(past) >= 6:
            mu, sd = st.mean(past), st.pstdev(past)
            if sd > 0:
                z = round((v - mu) / sd, 2)
        state = "steady"
        if delta is not None and prior and direction:
            move = delta / abs(prior)
            if abs(move) > 0.01:
                state = "good" if (move > 0) == (direction > 0) else "stress"
        out.append({"id": ind, "label": label, "group": group, "unit": unit,
                    "value": round(v, 4), "prior": prior,
                    "delta": None if delta is None else round(delta, 4),
                    "z": z, "state": state, "freq": freq, "dir": direction,
                    "source": prov.get(ind, "?"), "stale": ind in stale,
                    "ageDays": ages.get(ind, 0),
                    "anomaly": bool(z is not None and abs(z) >= Z_ALERT),
                    # prior stays the previous *run*, so "unchanged" is still
                    # sayable; the line shows the levels, so it stays readable
                    # however often this runs.
                    "hist": [round(x, 4)
                             for x in distinct_levels(past + [v])[-24:]]})
    return out


def _esc(text):
    """Telegram's HTML parse mode rejects the whole message on a stray
    unescaped '<', '>' or '&' - a hand-typed row in the input sheet is the
    one piece of this message that is not written by us, so it is the one
    piece that gets escaped before it can silently kill the alert."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _trend(entry):
    """One glyph after a reading: which way it moved since the last check,
    against the *previous run*, not a fixed calendar period - so on a weekly
    collection cadence this is a genuine week-over-week signal. Silent when
    nothing moved, so a page of arrows does not bury the two that matter."""
    delta = entry.get("delta") if entry else None
    if not delta:
        return ""
    return " ▲" if delta > 0 else " ▼"


_RUNG_SHORT = {"infra": "Infra", "bond10": "10yr", "mmf_top": "MMF top",
               "mmf_avg": "MMF avg", "tbill364": "364d", "tbill182": "182d",
               "tbill": "91d", "deposit": "Deposit", "savings": "Savings",
               "cash": "Cash"}

# BREAK_SPECS names are written for the app's own detail panel ("Bank margin
# over policy"); the alert only has room for the noun, since "over policy"
# is already implied by sitting next to the Policy rate.
_BREAK_SHORT = {"Bank margin over policy": "bank margin",
                "91-day over policy": "91-day bill",
                "Overnight against policy": "overnight rate",
                "Sovereign spread": "sovereign spread",
                "Real deposit rate": "deposit rate",
                "Market cap to GDP": "market cap/GDP"}

# BREAK_SPECS' own hi/lo text is written for the app's detail panel and runs
# long on purpose - it is read once, not every morning. The alert gets its
# own sentence per break and direction, a third the length, saying the same
# thing; if a break or a direction is missing here (should not happen, since
# every spec in BREAK_SPECS has both), it falls back to the app's own first
# sentence rather than printing nothing.
_BREAK_ALERT = {
    "Bank margin over policy": {
        "high": "lending hasn't followed the cut",
        "low": "margins are being squeezed"},
    "91-day over policy": {
        "high": "market wants more than policy gives",
        "low": "bills price in further cuts"},
    "Sovereign spread": {
        "high": "Kenya pays a steep premium",
        "low": "premium over the US is thin"},
    "Real deposit rate": {
        "high": "savers are beating inflation",
        "low": "deposits are losing to inflation"},
    "Market cap to GDP": {
        "high": "market looks rich against GDP",
        "low": "market looks cheap against GDP"},
    "Overnight against policy": {
        "high": "overnight money is tight",
        "low": "system is flush with cash"},
}

# LEADING's own target labels are written for the app ("Headline inflation",
# "Central Bank Rate"); the alert just needs the thing itself.
_TARGET_SHORT = {"Headline inflation": "inflation", "Central Bank Rate": "CBR",
                  "GDP growth": "GDP", "KES/USD": "KES/USD"}


def _short_lag(lag):
    """LEADING's lag strings are written in full for the app ('4 to 8
    weeks'); the alert only has room for the number."""
    return (lag.replace(" to ", "-").replace(" weeks", "wks")
               .replace(" months", "mo").replace("about ", "~"))


def briefing(sig, ladder, breaks, chain, leading, asof):
    """The Telegram alert. Leads with the one sentence worth reading - what
    the lead break or the lagging link in the chain means - then one line on
    what is building, then a compact strip of the numbers behind both. Every
    figure still here feeds the ladder, the lead break, or a LEADING pair;
    market cap and the SSA growth benchmark carry no transmission signal of
    their own and are dropped from the alert (both stay in the app).

    Halves the word count of the version it replaced (114 words on a typical
    day, down to ~56) by cutting restated context, not cutting a reading:
    'Off range' and 'Outlook' used to run as two paragraphs even though on
    most days they describe the same stuck link, so this picks the one that
    actually has a reading behind it (a break if one is out of range, the
    chain's lagging link otherwise) and states it once."""
    g = {s["id"]: s for s in sig}

    def f(i):
        s = g.get(i)
        return f"{s['value']:g}{s['unit']}{_trend(s)}" if s else "-"

    L = [f"<b>KENYA PULSE · {asof}</b>", ""]

    off = [b for b in breaks if b["state"] != "normal"]
    if off:
        lead = off[0]
        short = _BREAK_SHORT.get(lead["name"], lead["name"].lower())
        why = _BREAK_ALERT.get(lead["name"], {}).get(
            lead["state"], lead["reading"].split(". ")[0].rstrip("."))
        # str.capitalize() lowercases the rest of the string too, which would
        # turn "market cap/GDP" into "market cap/gdp" - only the first letter
        # changes, acronyms in the short label stay as written.
        L.append(f"\U0001F511 {short[:1].upper()}{short[1:]} "
                  f"{lead['value']}{lead['unit']}: {why}.")
    else:
        still = [c for c in chain if c["status"] == "still"]
        if still:
            lead = still[0]
            L.append(f"\U0001F511 {lead['label']} hasn't passed the policy move "
                      f"through yet (~{lead['lagMonths']}mo typical lag).")
        else:
            waiting = [c for c in chain if c["status"] == "waiting"]
            if waiting:
                need = 3 - max((c["readings"] for c in waiting), default=0)
                L.append(f"\U0001F511 Transmission chain needs {need} more reading"
                          f"{'s' if need != 1 else ''} to show movement.")

    # A leading indicator three or more reads into one direction is worth a
    # line; fewer than that is noise a reader cannot act on either way.
    active = [x for x in leading if x["state"] != "waiting" and x["streak"] >= 2]
    if active:
        lead = max(active, key=lambda x: x["streak"])
        arrow = "up" if lead["dir"] > 0 else "down"
        target = _TARGET_SHORT.get(lead["targetLabel"], lead["targetLabel"].lower())
        L.append(f"\U0001F4C8 {lead['label']} {arrow} {lead['streak'] + 1} "
                  f"→ {target} in {_short_lag(lead['lag'])}.")

    # "· " joins rows without a leading space, so the divider rides on the
    # value before it instead of costing its own word - the same figures as
    # the version this replaced, read as a strip instead of seven bold labels.
    L.append("")
    row1 = [f"CBR {f('cbr')}", f"KESONIA {f('kesonia')}", f"91d {f('tbill')}",
            f"Infl {f('inflation')}", f"Lending {f('lending')}",
            f"Deposit {f('deposit')}", f"NPL {f('npl')}"]
    L.append("· ".join(row1))
    row2 = [f"KES/USD {f('kes_usd')}", f"NASI {f('nasi')}",
            f"Debt/GDP {f('debt_gdp')}", f"Fed {f('fed_funds')}",
            f"US10y {f('us10y')}"]
    L.append("· ".join(row2))

    if ladder:
        beating = sum(1 for r in ladder if r["real"] > 0)
        top3 = "· ".join(
            f"{_RUNG_SHORT.get(r.get('id'), r['label'].split()[0])} {r['real']:+.2f}%"
            for r in ladder[:3])
        L.append("")
        L.append(f"Returns: {top3} ({beating}/{len(ladder)} beat CPI)")

    return "\n".join(L)


# ===========================================================================
# HOUSEKEEPING
# ===========================================================================
def compact_log():
    """Two years at full resolution, the rest gzipped by year. Measured at about
    48 KB a year raw and 9 KB gzipped, so this is tidiness rather than need."""
    if not os.path.exists(LOG):
        log("compact: no log yet"); return
    rows = read_log(limit=10 ** 7)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=730)).date().isoformat()
    keep = [r for r in rows if r.get("asOf", "") >= cutoff]
    old = [r for r in rows if r.get("asOf", "") < cutoff]
    if not old:
        log(f"compact: nothing older than {cutoff}, {len(keep)} rows held"); return
    os.makedirs(ARCHIVE, exist_ok=True)
    byyear = {}
    for r in old:
        byyear.setdefault(r["asOf"][:4], []).append(r)
    for yr, rs in byyear.items():
        with gzip.open(os.path.join(ARCHIVE, f"{yr}.jsonl.gz"), "at") as f:
            for r in rs:
                f.write(json.dumps(r) + "\n")
        log(f"compact: archived {len(rs)} rows to {yr}.jsonl.gz")
    shutil.copy(LOG, LOG + ".bak")
    with open(LOG, "w") as f:
        for r in keep:
            f.write(json.dumps(r) + "\n")
    log(f"compact: kept {len(keep)}, archived {len(old)}")


# What is still typed by hand, who publishes it, and when it lands. Anything not
# on this list is fetched automatically and needs nothing from you.
RELEASES = {
    "pmi":      ("Stanbic PMI",           "S&P Global", "first working day"),
    "npl":      ("Non-performing loans",  "CBK",      "monthly bulletin"),
    "tbill182": ("182-day bill",          "CBK",      "weekly auction"),
    "tbill364": ("364-day bill",          "CBK",      "monthly auction"),
    "bond10":   ("10-year bond",          "CBK",      "monthly"),
    "infra":    ("Infrastructure bond",   "CBK",      "when issued"),
    "debt":     ("Public debt stock",     "Treasury", "mid-month"),
    "debt_gdp": ("Debt to GDP",           "Treasury", "mid-month"),
    "gdp":      ("Quarterly GDP",         "KNBS",     "~10 weeks after quarter end"),
    "cab":      ("Current account",       "CBK",      "every MPC statement, ~bi-monthly"),
}


def remind():
    """
    A reminder worth reading names what is actually overdue, so it can be acted
    on in one sitting. A generic monthly nudge gets ignored by the third month.

    Money market rates and inflation are no longer on this list: both are
    fetched now.
    """
    _, man_dates = src_manual()
    sheet_vals, sheet_dates, _ = src_sheet()
    man_dates.update(sheet_dates)
    fresh = manual_freshness(man_dates)

    overdue, undated, fine = [], [], 0
    for key, (label, who, when) in RELEASES.items():
        f = fresh.get(key, {})
        if f.get("asOf") is None:
            undated.append(f"{label}: no date recorded")
        elif f.get("stale"):
            overdue.append(f"{label}: {f['ageDays']} days old ({who}, {when})")
        else:
            fine += 1

    where = (f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit"
             if SHEET_ID else "manual.json on the VM")

    if not overdue and not undated:
        msg = (f"Kenya Pulse: everything current.\n{fine} typed figures all within "
               f"their release cycle. Nothing to do.")
    else:
        lines = ["Kenya Pulse: time to update the sheet.", ""]
        if overdue:
            lines += ["Overdue:"] + [f"  · {x}" for x in overdue] + [""]
        if undated:
            lines += ["Undated, so treated as stale:"] + [f"  · {x}" for x in undated] + [""]
        lines += [f"{fine} others are current.", "", where]
        msg = "\n".join(lines)

    print(msg)
    notify(msg)
    return len(overdue) + len(undated)


# How long a second publisher's figure may stand before it is overdue: the
# release cycle plus its lag. Lending runs two months behind.
BACKUP_DAYS = {"kesonia": 7, "cbr": 7, "inflation": 45, "lending": 100,
               "tbill": 17, "tbill182": 17, "tbill364": 17,
               "mmf_top": 25, "mmf_avg": 25, "npl": 110, "cab": 110}


def winner(by_source, key):
    """The source reconcile() will take this figure from."""
    return next((s for s in PRECEDENCE.get(key, [])
                 if isinstance(by_source.get(s, {}).get(key), (int, float))), None)


def overdue_ids(prov, fresh):
    """Figures still being published to us, but past their own release cycle.
    carry_forward() cannot see these: the source answered."""
    return sorted(k for k, f in fresh.items()
                  if f.get("stale") and k in REGISTER and prov.get(k) in ("te", "cytonn", "manual"))


def settle_typed(by_source, man_vals, man_dates, state):
    """Decide, by published date, which readings stand before reconcile() ranks
    them. Used by the real run and by --sources, so the two cannot disagree.
    Returns the typed stand-ins, which carry_forward() uses to fill gaps."""
    for k, d in list(man_dates.items()):
        if past_date(d):
            man_dates[k] = past_date(d)
        elif k in man_vals:
            log(f"    typed {k}: asOf {d!r} is not a past date, treated as undated")
            man_dates.pop(k)

    # The IMF only answers on the weekly run; carry_forward() holds it between.
    typed = manual_freshness(man_dates)
    for k in ("cab", "debt_gdp"):
        if k in man_vals and typed[k]["ageDays"] is not None and typed[k]["stale"]:
            log(f"    typed {k} is {typed[k]['why']}: using the automatic figure instead")
            man_vals.pop(k)
            man_dates.pop(k)

    standins = take_standins(man_vals, man_dates)
    bills = ("tbill", "tbill182", "tbill364")
    for k in REGISTER:
        dated = {src: by_source[f"_{src}_dates"][k] for src in ("te", "cytonn")
                 if k in by_source.get(src, {}) and k in by_source.get(f"_{src}_dates", {})}
        if k in bills and k in by_source.get("sbills", {}) and by_source["sbills"].get("_asof"):
            dated["sbills"] = by_source["sbills"]["_asof"]
        typed = standins[k][1] if k in standins else (man_dates.get(k) if k in man_vals else None)
        # The policy rate comes with no date, so its value counts from the day
        # it first appeared, and a rate typed after that day wins until it moves.
        undated = k == "cbr" and "cbr" in by_source.get("te", {})
        if undated:
            now, was = by_source["te"][k], state["teSince"].get(k)
            if not (isinstance(was, list) and len(was) == 2 and was[0] == now):
                state["teSince"][k] = was = [now, datetime.now(timezone.utc).date().isoformat()]
            dated["te"] = was[1]
        if not dated:
            continue
        newest = max(dated.values())
        if typed and (typed > newest if undated else typed >= newest):
            for src in dated:
                by_source[src].pop(k)
            if k in standins:
                man_vals[k], man_dates[k] = standins.pop(k)
        else:
            # Serrari once served one auction for six weeks. An old auction does
            # not outrank a newer one because its publisher does.
            for src, d in dated.items():
                if d < newest:
                    by_source[src].pop(k)
    return standins


def new_or_weekly(state, name, ids, weekly):
    """Say a standing problem when it appears and once a week after that. The
    same line every evening is a line nobody reads, and so is one that comes
    and goes with a source that answers every other day."""
    today = datetime.now(timezone.utc).date()
    said = state["alerted"].get(name)
    said = {k: d for k, d in (said if isinstance(said, dict) else {}).items()
            if past_date(d) and (today - datetime.fromisoformat(d).date()).days <= 7}
    speak = bool(ids) and (weekly or any(k not in said for k in ids))
    if speak:
        said.update({k: today.isoformat() for k in ids})
    state["alerted"][name] = said
    return speak


def freshness(by_source, man_dates):
    """How old each reading really is.

    Not when it was fetched - when it was published. A bill auction from
    six weeks ago is six weeks old however many times it is downloaded, and
    that difference is the whole point: a source can answer, parse cleanly,
    and still be handing back a figure nobody has refreshed. Both the live
    run and --sources read this, so they cannot disagree.
    """
    _today = datetime.now(timezone.utc).date().isoformat()
    fresh = manual_freshness(man_dates)
    # A rate fetched this morning is current whatever the typed lane thinks.
    # Without this the MMF rungs inherit a stale date from the typed file and
    # get marked OLD despite being the freshest figures in the run.
    for _k in ("mmf_top", "mmf_avg"):
        if isinstance(by_source.get("serrari", {}).get(_k), (int, float)):
            fresh[_k] = {"asOf": _today, "ageDays": 0, "stale": False,
                         "why": "fetched live"}
    for _k in ("bond10", "infra"):
        if isinstance(by_source.get("sbonds", {}).get(_k), (int, float)):
            fresh[_k] = {"asOf": _today, "ageDays": 0, "stale": False,
                         "why": "fetched live"}
    # Bills carry the auction date, which is the reading's real age. The date
    # must come from whichever source will actually supply the rate, so this
    # walks the same precedence the reconciler will: the first source holding
    # a value decides the date. Dating a CBK figure by Serrari's stale auction
    # would hide precisely the fault this exists to expose - and hard-coding
    # the order the other way round left the 91-day with no date at all once
    # the auction panel overtook the homepage, which is the same blind spot
    # that let the 182-day sit frozen for six weeks.
    for _k in ("tbill", "tbill182", "tbill364"):
        for _src in PRECEDENCE.get(_k, []):
            if not isinstance(by_source.get(_src, {}).get(_k), (int, float)):
                continue
            _auc = (by_source.get(_src, {}).get("_asof")
                    or (by_source.get("_cytonn_dates", {}).get(_k) if _src == "cytonn" else None))
            if not _auc:
                # This source has the rate but publishes no date for it - the
                # homepage prints a bare number. Say nothing rather than
                # inventing a date, or lending it a typed figure's.
                if _src != "manual":
                    fresh.pop(_k, None)
                break
            _age = (datetime.now(timezone.utc).date()
                    - datetime.fromisoformat(_auc).date()).days
            fresh[_k] = {"asOf": _auc, "ageDays": _age,
                         "stale": _age > BACKUP_DAYS[_k],
                         "why": f"last auction ({_src})"}
            break
    # Trading Economics reports the period it belongs to, so use that date
    # rather than today: a July PMI is a July reading whenever it was fetched.
    # Only where that source is the one the reconciler will use.
    for _src in ("te", "cytonn"):
        for _k, _d in by_source.get(f"_{_src}_dates", {}).items():
            if winner(by_source, _k) != _src:
                continue
            _age = (datetime.now(timezone.utc).date()
                    - datetime.fromisoformat(_d).date()).days
            fresh[_k] = {"asOf": _d, "ageDays": _age,
                         "stale": _age > BACKUP_DAYS.get(_k, MANUAL_CADENCE.get(_k, 60)),
                         "why": f"published figure ({_src})"}
    # NSE prints its own "Statistics as of" date on every pull - the trading
    # day the index closed on, not the day the page happened to be fetched.
    # Without this the five NSE rows never carried a real date at all, which
    # is how a five-week freeze went unnoticed until someone checked by eye.
    _nse_asof = by_source.get("nse", {}).get("_asof")
    if _nse_asof:
        try:
            _d = datetime.strptime(_nse_asof, "%d-%b-%Y").date().isoformat()
            _age = (datetime.now(timezone.utc).date()
                    - datetime.fromisoformat(_d).date()).days
            for _k in ("nasi", "nse20", "nse25", "bank_idx", "mktcap"):
                if isinstance(by_source.get("nse", {}).get(_k), (int, float)):
                    fresh[_k] = {"asOf": _d, "ageDays": _age,
                                 "stale": _age > STALE_DAYS.get("daily", 5),
                                 "why": "NSE statistics"}
        except ValueError:
            pass
    # FRED's own CSV already carries the real observation date per series.
    for _k in ("fed_funds", "us10y", "brent"):
        _d = by_source.get("fred", {}).get(f"_{_k}_asof")
        if _d and isinstance(by_source.get("fred", {}).get(_k), (int, float)):
            _age = (datetime.now(timezone.utc).date()
                    - datetime.fromisoformat(_d).date()).days
            fresh[_k] = {"asOf": _d, "ageDays": _age,
                         "stale": _age > STALE_DAYS.get("daily", 5), "why": "FRED"}
    # CBK's indicative FX panel prints no date of its own, but it is refreshed
    # daily - the same "fetched live" convention already used for the MMF and
    # bond rungs above.
    for _k in ("kes_usd", "kes_eur", "kes_gbp"):
        if isinstance(by_source.get("cbk", {}).get(_k), (int, float)):
            fresh[_k] = {"asOf": _today, "ageDays": 0, "stale": False,
                         "why": "fetched live"}

    return fresh


def tables_report(url):
    """Print every table on a page: its headers, its first rows, its size.

    Written after a scraper matched the wrong table on CBK's bills page and
    reported a 2016 rate as current. Guessing at markup from a distance is how
    that happens, and asking someone to paste HTML is a poor substitute for
    looking. This is the looking, and it is repeatable.
    """
    soup = BeautifulSoup(get(url).text, "lxml")
    tables = soup.find_all("table")
    print(f"\n  {url}")
    print(f"  {len(tables)} table(s)\n")
    if not tables:
        text = soup.get_text(" ", strip=True)
        print("  No tables. The page may build them in the browser, in which")
        print("  case there is nothing here to scrape. First 400 characters:\n")
        print("    " + text[:400])
        return 0
    for n, t in enumerate(tables):
        rows = t.find_all("tr")
        print(f"  ── table {n}: {len(rows)} rows"
              + (f", caption {t.caption.get_text(' ', strip=True)!r}" if t.caption else ""))
        for r in rows[:4]:
            cells = [c.get_text(" ", strip=True) for c in r.find_all(["th", "td"])]
            if not cells:
                continue
            print("     | " + " | ".join(c[:22] for c in cells[:9])
                  + (" | ..." if len(cells) > 9 else ""))
        if len(rows) > 4:
            print(f"     ... {len(rows) - 4} more rows")
        print()
    # links worth knowing about: a page that offers a spreadsheet is easier to
    # read than one that hides its numbers in markup
    files = [(a.get_text(" ", strip=True)[:44], a["href"])
             for a in soup.find_all("a", href=True)
             if re.search(r"\.(csv|xlsx?|xls)(\?|$)", a["href"], re.I)]
    if files:
        print("  downloadable data on this page:")
        for label, href in files[:10]:
            print(f"    {label or '(no text)'} -> {href}")
    return 0


def fallback_alert_line(fallbacks):
    """A typed figure that has gone stale degrades gracefully to a World Bank
    annual series - apply_fallbacks() marks that substitution "not stale",
    since the substituted value is itself current, and carry_forward() never
    sees a gap either, since values[key] stays populated throughout. Both
    staleness layers go quiet exactly when they should be loudest. Reserves
    sat on a 13 August typed reading for five weeks, quietly wearing a World
    Bank annual figure the whole time, and nothing said so until a LinkedIn
    post pointed at the dashboard. The substitution itself is the signal this
    alert exists to speak for."""
    if not fallbacks:
        return None
    names = [f.get("relabel") or REGISTER.get(f["id"], (f["id"],))[0] for f in fallbacks]
    return "Degraded to an annual fallback, needs a fresh typed figure: " + ", ".join(names)


def stale_alert_line(signals):
    """score()'s own "stale" flag only fires for a signal that was carried
    forward this run AND has sat that way past its cadence - the collector
    answering fine but one publisher going quiet for weeks, which nothing
    upstream of this used to say out loud. A five-week NSE freeze found only
    by a phone review is exactly the failure this closes."""
    stale_signals = [s for s in signals if s.get("stale")]
    if not stale_signals:
        return None
    return "Stale past their own cadence: " + ", ".join(
        f"{s['label']} ({s['ageDays']}d)" for s in stale_signals)


def source_health(by_source):
    """Which of gather()'s named sources returned an actual reading this run,
    not just an entry in the dict. Shared by --sources and the immediate
    outage check in main() so the two definitions of "live" can't drift
    apart and disagree with each other. The != "manual" guard only has
    anything to exclude at the --sources call site, where by_source already
    carries a "manual" entry: main()'s own call happens deliberately before
    by_source["manual"] is set, so that this outage check reflects the
    network sources alone and a working manual.json can't mask every real
    source being down."""
    named = [n for n in by_source if not n.startswith("_") and n != "manual"]
    live = [n for n in named
            if not by_source[n].get("_cached")
            and any(not k.startswith("_") and isinstance(v, (int, float))
                    for k, v in by_source[n].items())]
    dead = [n for n in named if n not in live]
    return live, dead


def sources_report():
    """What every source actually returned, not merely whether it answered.

    --health asks whether a site is up. That is the wrong question: a site can
    answer perfectly while its markup has moved and the scraper quietly returns
    nothing, and the app then carries the last good figure forward for weeks
    wearing a fresh date. This runs the real extractors and prints what came
    back, so a silently broken parse is visible in one pass.
    """
    by_source, _ = gather()
    man_vals, man_dates = src_manual()
    sheet_vals, sheet_dates, _ = src_sheet()
    man_vals.update(sheet_vals)
    man_dates.update(sheet_dates)
    man_dates.update(by_source.get("serrari", {}).get("_asOf", {}))
    standins = settle_typed(by_source, man_vals, man_dates, load_state())
    by_source["manual"] = man_vals
    fresh = freshness(by_source, man_dates)

    print(f"\n  {'SOURCE':12} {'PARSED':>6}  KEYS")
    print("  " + "-" * 68)
    for name in sorted(k for k in by_source if not k.startswith("_")):
        got = {k: v for k, v in by_source[name].items()
               if not k.startswith("_") and isinstance(v, (int, float))}
        keys = ", ".join(f"{k}={v:g}" for k, v in sorted(got.items())[:6])
        if len(got) > 6:
            keys += f", +{len(got) - 6} more"
        flag = "" if got else "   <- returned nothing"
        print(f"  {name:12} {len(got):>6}  {keys or '(none)'}{flag}")

    values, prov, _ = reconcile(by_source)
    for k, (v, d) in standins.items():
        if k not in values:
            values[k], prov[k] = v, "manual"
            age = (datetime.now(timezone.utc).date() - datetime.fromisoformat(d).date()).days
            fresh[k] = {"asOf": d, "ageDays": age, "why": "typed stand-in",
                        "stale": age > release_limit(k, REGISTER[k][4])}
    live, dead = source_health(by_source)
    live, dead = sorted(live), sorted(dead)
    print(f"\n  connection: {len(live)} of {len(live) + len(dead)} live sources answered"
          + (f"; SILENT: {', '.join(dead)}" if dead else "; none silent"))

    print(f"\n  {'INDICATOR':12} {'VALUE':>12}  {'FROM':9} {'AS OF':11} {'AGE':>5}  EXPECTED")
    print("  " + "-" * 78)
    missing, offlist, stale_at_source, undated = [], [], [], []
    fell_to_annual = []
    for ind, (label, group, unit, direction, freq) in REGISTER.items():
        want = PRECEDENCE.get(ind, ["any"])
        got_from = prov.get(ind)
        v = values.get(ind)
        f = fresh.get(ind) or {}
        asof = f.get("asOf") or "-"
        age = f.get("ageDays")
        age_s = "-" if age is None else str(age)
        if v is None:
            # A real run applies the World Bank annual fallbacks after this
            # point, so a key with one is not actually missing from the app -
            # it arrives relabelled and caveated. Saying MISSING flatly sent
            # someone hunting for a figure that was already there.
            if ind in WB_FALLBACK:
                print(f"  {ind:12} {'-':>12}  {'-':9} {'-':11} {'-':>5}  "
                      f"{'/'.join(want)}   <- none live; annual fallback fills it")
                fell_to_annual.append(ind)
            else:
                missing.append(ind)
                print(f"  {ind:12} {'-':>12}  {'-':9} {'-':11} {'-':>5}  "
                      f"{'/'.join(want)}   <- MISSING")
            continue
        # A figure that arrived from a lower-ranked source than it should have
        # is the quiet failure: it is present, it is just not from the place
        # that keeps it fresh. "Lower-ranked", not "typed" - manual is the
        # first choice for several of these and is not a fallback there.
        stale_src = bool(want) and want[0] != "any" and got_from != want[0]
        if stale_src:
            offlist.append(ind)
        # The third failure mode, and the one that hides. The site answered, the
        # scrape parsed, a number came back - and nobody upstream has published
        # a new one for weeks. Neither reachability nor a parse check sees this.
        # Three different problems, kept apart. A figure with no date at all was
        # typed and never dated - that is a housekeeping job. A figure with a
        # date older than its own cycle means the publisher has stopped, which
        # no amount of collecting will fix.
        no_date = bool(f.get("stale")) and age is None and not stale_src
        # Independent, not exclusive. Today's 182-day is both: the first-choice
        # source gave nothing AND the one that answered is weeks behind. Showing
        # only the first of those hides half the problem.
        old_at_source = bool(f.get("stale")) and age is not None
        if no_date:
            undated.append(ind)
        if old_at_source:
            stale_at_source.append(f"{ind} ({age}d)")
        flags = []
        if stale_src:
            flags.append("fell back")
        if old_at_source:
            flags.append("SOURCE IS STALE")
        if no_date:
            flags.append("no date")
        note = ("   <- " + ", ".join(flags)) if flags else ""
        print(f"  {ind:12} {v:>12g}  {got_from or '?':9} {asof:11} {age_s:>5}  "
              f"{'/'.join(want)}{note}")

    filled = [k for k in REGISTER if k in values]
    print(f"\n  {len(filled)} of {len(REGISTER)} indicators have a figure.")
    extra = sorted(set(values) - set(REGISTER))
    if extra:
        print(f"  collected but not registered: {', '.join(extra)}")
    if missing:
        print(f"  missing entirely: {', '.join(missing)}")
    if fell_to_annual:
        print(f"  filled by a World Bank annual series, relabelled and caveated"
              f" in the app: {', '.join(fell_to_annual)}")
    if offlist:
        print(f"  came from a fallback, not their live source: {', '.join(offlist)}")
    if stale_at_source:
        print(f"  past its own publication cycle: {', '.join(stale_at_source)}")
        print("  These are old by the standard of how often that figure is published,")
        print("  so collecting more often will not move them. Either the publisher has")
        print("  stopped, or the scraper is reading a row that no longer updates.")
        print("  An annual or quarterly figure being months old is normal and is not")
        print("  listed here; the thresholds allow for each series' publication lag.")
    if undated:
        print(f"  typed but carrying no date, so age cannot be judged: {', '.join(undated)}")
    if not missing and not offlist and not stale_at_source and not undated:
        print("  every indicator came from the source it is supposed to come from,")
        print("  and none of them is older than its own publication cycle.")
    return 0 if not missing else 1


def health_report():
    checks = [
        ("CBK key rates",  "https://www.centralbank.go.ke/", False),
        ("NSE statistics", "https://www.nse.co.ke/dataservices/market-statistics/", False),
        ("FRED", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFF&cosd=2026-01-01", True),
        ("IMF DataMapper", "https://www.imf.org/external/datamapper/api/v1/NGDP_RPCH/KEN", True),
        ("World Bank", "https://api.worldbank.org/v2/country/KEN/indicator/NY.GDP.MKTP.KD.ZG?format=json&per_page=2", True),
        ("Currency fallback", "https://open.er-api.com/v6/latest/USD", True),
        ("Serrari MMF table", "https://serrarigroup.com/ke/mmf", False),
        ("Trading Economics", "https://tradingeconomics.com/kenya/manufacturing-pmi", False),
        ("Trading Economics bonds", "https://tradingeconomics.com/kenya/government-bond-yield", False),
        ("Cytonn weekly", CYTONN_INDEX, False),
        ("Serrari bonds", "https://serrarigroup.com/ke/bonds", False),
        ("CBK T-bills", CBK_BILLS, False),
        ("Serrari bills", "https://serrarigroup.com/ke/tbills", False),
    ] + ([("Input sheet",
           f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv", True)]
         if SHEET_ID else [])
    # Not a data source, but it fails the same way for the same reason - the
    # box losing its outbound path takes both down together, and a run that
    # cannot alert about a run that cannot fetch is the worst of the two to
    # miss silently. getMe costs nothing and proves both the route and the
    # token; with no token set, the bare domain still proves the route.
    tg_check = (("Telegram API", f"https://api.telegram.org/bot{TG_TOKEN}/getMe", True)
                if TG_TOKEN else ("Telegram API", "https://api.telegram.org/", True))
    checks = checks + [tg_check]
    print(f"\n  {'SOURCE':22} {'STATUS':11} NOTE")
    print("  " + "-" * 58)
    ok = 0
    for name, url, plain in checks:
        t = time.time()
        try:
            r = get(url, tries=1, timeout=25, plain=plain)
            print(f"  {name:22} {'reachable':11} {len(r.content)//1024} KB "
                  f"in {time.time()-t:.1f}s")
            ok += 1
        except Exception as e:
            print(f"  {name:22} {'DOWN':11} {_redact(e)}")
    print(f"\n  {ok} of {len(checks)} reachable. A data source being down does not break "
          f"the app - the last good reading is carried forward and labelled with its age.\n"
          f"  Telegram being down means alerts go silent instead, including this one.")
    return ok


def watchdog(values, state):
    """
    A dead man's switch. If every reading is identical to the last run for days
    on end, something upstream has quietly stopped and the app is showing old
    figures wearing today's date. Silence is the failure mode nobody notices.
    """
    today = datetime.now(timezone.utc).date()
    sig = json.dumps({k: values[k] for k in sorted(values)}, sort_keys=True)
    prev = state.get("lastSig")
    if prev != sig:
        state["lastSig"] = sig
        state["lastChange"] = today.isoformat()
        return None
    since = state.get("lastChange")
    if not since:
        state["lastChange"] = today.isoformat()
        return None
    days = (today - datetime.fromisoformat(since).date()).days
    return days if days >= 8 else None


SHEET_URL = os.environ.get("KP_SHEET_URL", "").strip()


def already_sent_today(text, state, asof):
    """Mondays run --fast at 15:20 UTC and the full weekly pass at 15:40. A
    stale-rate alert that has sat unrefreshed for days trips both, so without
    this the same message reaches Telegram twice, 20 minutes apart. Compare
    against what was actually sent today, not the run type, so a second run
    with something genuinely new - a value that changed between the two
    passes - still notifies."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    last = state.get("lastNotify") or {}
    if last.get("date") == asof and last.get("digest") == digest:
        return True
    state["lastNotify"] = {"date": asof, "digest": digest}
    return False


def notify(text):
    """HTML parse mode for the bold section labels in briefing(); Telegram
    rejects the whole message on malformed markup, so a bad send falls back
    to plain text once rather than losing the alert outright. Returns False
    only when a send was tried and Telegram did not take it."""
    if DRY or not (TG_TOKEN and TG_CHAT):
        log("  telegram skipped"); return True
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    try:
        r = requests.post(url, json={"chat_id": TG_CHAT, "text": text,
                                      "parse_mode": "HTML",
                                      "disable_web_page_preview": True}, timeout=15)
        if r.status_code == 400:
            plain = re.sub(r"<[^>]+>", "", text)
            r = requests.post(url, json={"chat_id": TG_CHAT, "text": plain,
                                          "disable_web_page_preview": True}, timeout=15)
            log("  telegram: HTML rejected, sent as plain text")
        if r.status_code >= 300:
            log(f"  telegram refused: HTTP {r.status_code}")
            return False
        log("  telegram sent")
        return True
    except Exception as e:
        log(f"  telegram FAILED: {_redact(e)}")
        return False


# ===========================================================================
def gather():
    """
    Every network call, in one place. Returns the raw per-source readings and
    the annual spine, and interprets nothing. Keeping I/O in one function is
    what makes the rest of the pipeline testable without a network.
    """
    by_source, spine = {}, {}

    log("rates, markets, currency")
    by_source["cbk"] = src_cbk()
    by_source["nse"] = src_nse()
    by_source["fred"] = src_fred()
    by_source["serrari"] = src_serrari()
    by_source["sbonds"] = src_serrari_bonds()
    by_source["cbkbills"] = src_cbk_bills()
    by_source["sbills"] = src_serrari_bills()
    te_vals, te_dates = src_te()
    bond10_val, bond10_date = src_te_bond10()
    rate_vals, rate_dates = src_te_rates()
    by_source["te"] = {**te_vals, **bond10_val, **rate_vals}
    by_source["_te_dates"] = {**te_dates, **bond10_date, **rate_dates}
    by_source["cytonn"], by_source["_cytonn_dates"] = src_cytonn()
    if "kes_usd" not in by_source["cbk"]:
        by_source["fx"] = src_fx()

    if not FAST:
        log("forecasts and long history")
        im_now, im_spine = src_imf()
        wb_now, wb_spine = src_worldbank()
        by_source["imf"], by_source["worldbank"] = im_now, wb_now
        spine = {**wb_spine, **{f"imf_{k}": v for k, v in im_spine.items()},
                 "_pulled": datetime.now(timezone.utc).date().isoformat()}
    elif os.path.exists(SPINE):
        spine = json.load(open(SPINE))

    return by_source, spine


def main():
    if REMIND:
        remind(); return
    if COMPACT:
        compact_log(); return
    if HEALTH:
        health_report(); return
    if SOURCES:
        sources_report(); return
    if TABLES:
        i = sys.argv.index("--tables")
        if i + 1 >= len(sys.argv):
            print("usage: kenya_pulse.py --tables <url>"); return
        tables_report(sys.argv[i + 1]); return

    t0 = time.time()
    log(f"Kenya Pulse{' (fast)' if FAST else ''}")
    by_source, spine = gather()
    live_sources, dead_sources = source_health(by_source)
    if not live_sources:
        log(f"  ⚠ every source came back empty ({len(dead_sources)} tried) - "
            f"this looks like a network problem on the box, not one publisher going quiet")

    log("typed figures")
    man_vals, man_dates = src_manual()
    sheet_vals, sheet_dates, sheet_problems = src_sheet()
    # The sheet wins where it has a value; the file remains as a fallback so a
    # Google outage cannot blank the ladder.
    man_vals.update(sheet_vals)
    man_dates.update(sheet_dates)
    man_dates.update(by_source.get("serrari", {}).get("_asOf", {}))
    state = load_state()
    standins = settle_typed(by_source, man_vals, man_dates, state)
    by_source["manual"] = man_vals
    fresh = freshness(by_source, man_dates)

    values, prov, disagree = reconcile(by_source)
    carried = carry_forward(values, prov, state, standins, fresh)
    for c in carried:
        if c["asOf"]:
            fresh[c["id"]] = {"asOf": c["asOf"], "ageDays": c["ageDays"],
                              "stale": c["stale"], "why": "carried forward"}
    hist = read_log()
    fallbacks = apply_fallbacks(values, prov, fresh, spine) if spine else []
    if fallbacks:
        log("    fell back to annual data for "
            + ", ".join(f["id"] for f in fallbacks))
    signals = score(values, prov, hist, carried)
    # a substituted measure gets a substituted name
    _fb = {f["id"]: f for f in fallbacks}
    for sig in signals:
        f = _fb.get(sig["id"])
        if not f:
            continue
        sig["fallback"] = f["caveat"]
        if f["relabel"]:
            sig["label"] = f["relabel"]
            sig["band"] = None

    ladder = build_ladder(values, fresh)
    chain = build_chain(values, hist)
    leading = build_leading(signals)
    breaks = build_breaks(values, spine, hist)
    call = build_call(ladder, chain, breaks)
    frozen = watchdog(values, state)
    asof = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Every indicator with a knowable publication date, not just the CBK
    # panel. CBK's own inline dates come first because they are the more
    # specific reading for a handful of ids (the key-rates block); fresh's
    # entries then win where both exist, since freshness() already resolves
    # which source is actually winning that indicator (the 91-day bill's
    # auction date, not CBK's own homepage text, once cbkbills is live).
    signal_dates = dict(by_source.get("cbk", {}).get("_dates", {}))
    signal_dates.update({k: v["asOf"] for k, v in fresh.items() if v.get("asOf")})

    payload = {"asOf": asof,
               "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "frozenDays": frozen,
               "inputProblems": sheet_problems,
               "fallbacks": fallbacks,
               "staleRates": [r["label"] for r in ladder if r.get("stale")],
               "signals": signals, "ladder": ladder, "chain": chain,
               "leading": leading, "breaks": breaks, "call": call,
               "disagreements": disagree, "carried": carried,
               "sourcesLive": sorted(live_sources),
               "signalDates": signal_dates,
               "briefing": briefing(signals, ladder, breaks, chain, leading, asof),
               "runSeconds": round(time.time() - t0, 1)}

    if DRY:
        print(f"\n{'='*64}\n{payload['briefing']}\n{'='*64}")
        print(f"\nLADDER ({len(ladder)} instruments, best real return first)")
        for r in ladder:
            print(f"  {r['label']:24} gross {r['gross']:>6.2f}%  net {r['net']:>6.2f}%  "
                  f"real {r['real']:>+6.2f}%")
        print("\nCHAIN")
        for c in chain:
            mv = "-" if c["move"] is None else f"{c['move']:+.2f}"
            print(f"  +{c['lagMonths']:>2}m {c['label']:20} {c['value']:>7.2f}  "
                  f"6-run move {mv:>7}  [{c['status']}]")
        print("\nBREAKS")
        for b in breaks:
            print(f"  {b['name']:26} {b['value']:>7.2f}{b['unit']:<3} "
                  f"usual {b['normalLo']}–{b['normalHi']} ({b['basis']}, n={b['n']})"
                  f"  [{b['state'].upper()}]")
        derived = [b for b in breaks if b["basis"] == "derived"]
        if sheet_problems:
            print("\n  SHEET PROBLEMS")
            for p in sheet_problems:
                print(f"    {p}")
        print(f"\n{len(signals)} indicators · {len(disagree)} disagreements · "
              f"{len(carried)} carried · {len(derived)}/{len(breaks)} ranges derived "
              f"· {payload['runSeconds']}s")
        stale = [r for r in ladder if r.get("stale")]
        if stale:
            print("  STALE RATES (refresh manual.json):")
            for r in stale:
                age = f"{r['ageDays']}d old" if r["ageDays"] is not None else "undated"
                print(f"    {r['label']:24} {age}")
        if frozen:
            print(f"  ⚠ readings unchanged for {frozen} days, check the collector")
        for d in disagree:
            print(f"  DISAGREE {d['id']}: {d['kept']}={d['keptValue']} over "
                  f"{d['other']}={d['otherValue']} ({d['gapPct']}%)")
        return

    os.makedirs(PUBLIC, exist_ok=True)
    _atomic_write_json(OUT, payload, separators=(",", ":"))
    if spine:
        _atomic_write_json(SPINE, spine, separators=(",", ":"))
    with open(LOG, "a") as f:
        f.write(json.dumps({"asOf": asof, "run": "fast" if FAST else "full",
                            "values": {k: round(v, 4) for k, v in values.items()},
                            "src": prov}, separators=(",", ":")) + "\n")

    log(f"wrote {OUT} ({os.path.getsize(OUT)/1024:.1f} KB) · {len(signals)} indicators "
        f"· {len(ladder)} instruments · {len([b for b in breaks if b['state']!='normal'])} "
        f"breaks · {payload['runSeconds']}s")

    alerts = []
    said = json.loads(json.dumps({k: state.get(k) for k in ("alerted", "lastNotify")}))
    if not live_sources:
        # The watchdog below only fires after 8 days of identical readings, which
        # is fine for one quiet publisher but far too slow for the box itself
        # losing its network path - every source failing in the same run is the
        # signature of that, and it deserves a same-day alert, not a week's wait.
        alerts.append(f"⚠ No source reachable this run ({len(dead_sources)} tried, "
                      f"0 answered). Likely DNS or outbound network on the VM, not "
                      f"a publisher going quiet - run --health to see which calls fail "
                      f"and why.")
    if new_or_weekly(state, "sheet", sheet_problems, not FAST):
        # Free text someone typed into a cell, not a label this file wrote -
        # the one thing in this message that has to be escaped, since HTML
        # parse mode drops the whole alert on an unescaped "<" or "&".
        alerts.append("Problems in the input sheet: "
                      + "; ".join(_esc(p) for p in sheet_problems))
    if new_or_weekly(state, "frozen", ["all"] if frozen else [], not FAST):
        alerts.append(f"⚠ Readings have not changed in {frozen} days. The collector may "
                      f"have stopped, or a source has gone quiet.")
    # Each late figure is named once, in the line that says why it is late.
    quiet = [x for x in signals if x.get("stale")]
    named = {x["id"] for x in quiet}
    stale = [r for r in ladder if r.get("stale") and r["id"] not in named]
    named |= {r["id"] for r in stale}
    overdue = [k for k in overdue_ids(prov, fresh) if k not in named]
    if new_or_weekly(state, "late", named | set(overdue), not FAST):
        if stale:
            alerts.append("Rates past their release date, every source tried: " +
                          ", ".join(r["label"] for r in stale))
        if quiet:
            alerts.append(stale_alert_line(quiet))
        if overdue:
            alerts.append("Published, but overdue a new release: " +
                          ", ".join(REGISTER[k][0] for k in overdue))
    if new_or_weekly(state, "fallback", [f["id"] for f in fallbacks], not FAST):
        alerts.append(fallback_alert_line(fallbacks))
    if alerts:
        text = "\n".join(alerts) + "\n\n" + payload["briefing"]
    elif not FAST or any(s["anomaly"] for s in signals):
        text = payload["briefing"]
    else:
        text = None

    if text is not None:
        if already_sent_today(text, state, asof):
            log("  telegram skipped: identical to a message already sent today")
        elif not notify(text):
            # Not delivered, so not said: the next run says it again.
            state.update(said)

    _atomic_write_json(STATE, state, mode=0o600)


if __name__ == "__main__":
    main()
