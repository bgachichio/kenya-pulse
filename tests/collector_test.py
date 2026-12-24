"""The collector's own logic, with no network.

Every network call in kenya_pulse.py lives in gather(); everything below it is
pure. That is what makes this possible: the file is imported with its network
dependencies stubbed, and the arithmetic is checked directly.

Run:  python3 tests/collector_test.py
"""
import contextlib
import importlib.util
import io
import re
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "kenya_pulse.py"

# The fetchers need requests, bs4 and lxml; nothing here makes a network call,
# so requests is always stubbed. bs4 and lxml are used for real when they are
# installed, because the HTML parsers below have to be exercised against a real
# parse tree - a stub would test nothing. Without them those checks are skipped
# and say so, rather than passing quietly.
HAVE_BS4 = True
try:
    import bs4  # noqa: F401
    import lxml  # noqa: F401
except ImportError:
    HAVE_BS4 = False
    for name in ("bs4", "lxml"):
        mod = types.ModuleType(name)
        if name == "bs4":
            mod.BeautifulSoup = object
        sys.modules[name] = mod
if "requests" not in sys.modules:
    mod = types.ModuleType("requests")
    mod.get = mod.post = lambda *a, **k: None
    mod.exceptions = types.SimpleNamespace(RequestException=Exception)
    sys.modules["requests"] = mod

spec = importlib.util.spec_from_file_location("kenya_pulse", SRC)
kp = importlib.util.module_from_spec(spec)
sys.argv = ["kenya_pulse.py", "--dry"]
spec.loader.exec_module(kp)

passed = failed = 0


def ok(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name} {detail}")


print("\n── A LINE OF LEVELS, NOT A LINE OF VISITS")
d = kp.distinct_levels
ok("repeats collapse", d([5, 5, 5, 6, 6, 7]) == [5, 6, 7], str(d([5, 5, 5, 6, 6, 7])))
ok("an empty history stays empty", d([]) == [])
ok("a single reading survives", d([3]) == [3])
ok("a real oscillation is not flattened", d([1, 2, 1, 2]) == [1, 2, 1, 2])
ok("floating point noise counts as the same level",
   d([1.0, 1.0000000001, 2.0]) == [1.0, 2.0], str(d([1.0, 1.0000000001, 2.0])))

# The point of the whole thing: the same underlying series, sampled at two
# different collection rates, has to draw the same line.
monthly_truth = [7.0, 6.8, 6.5, 6.2, 6.0]
sampled_twice_monthly = [7.0, 6.8, 6.5, 6.2, 6.0]
sampled_daily = [7.0] * 3 + [6.8] * 4 + [6.5] * 3 + [6.2] * 2 + [6.0] * 4
ok("a fortnightly schedule and a daily one give the same line",
   d(sampled_twice_monthly) == d(sampled_daily) == monthly_truth,
   f"{d(sampled_daily)}")

print("\n── SCORING A READING")
REG = kp.REGISTER
hist = [{"values": {"inflation": v}} for v in [7.0, 7.0, 6.8, 6.8, 6.5, 6.5, 6.5]]
out = kp.score({"inflation": 6.2}, {"inflation": "cbk"}, hist, [])
row = next(r for r in out if r["id"] == "inflation")
ok("prior is the previous run, so 'unchanged' stays sayable",
   row["prior"] == 6.5, str(row["prior"]))
ok("the change is measured against it", abs(row["delta"] - (6.2 - 6.5)) < 1e-9,
   str(row["delta"]))
ok("but the line holds levels", row["hist"] == [7.0, 6.8, 6.5, 6.2], str(row["hist"]))
ok("the line ends on the value shown", row["hist"][-1] == row["value"])
ok("a fall in inflation is scored as good", row["state"] == "good", row["state"])

# and when nothing moved
out = kp.score({"inflation": 6.5}, {"inflation": "cbk"}, hist, [])
row = next(r for r in out if r["id"] == "inflation")
ok("an unmoved reading reports no change", row["delta"] == 0.0, str(row["delta"]))
ok("and adds no point to the line", row["hist"] == [7.0, 6.8, 6.5], str(row["hist"]))
ok("and is scored steady", row["state"] == "steady", row["state"])

print("\n── READING CBK'S TREASURY BILL PANEL")
# The rates are not in a table. CBK's bills page carries eight of them - an
# offer calendar, three vast auction archives, a twelve-row sample of 91-day
# results from 2016, a 4,500-row deal blotter and two calculators - and the
# current figures sit in a text panel beside them. The first version of this
# scraper searched for a table with a tenor column and a rate column, found the
# 2016 sample and published a ten-year-old rate. These fixtures are that page.
if not HAVE_BS4:
    print("  ! skipped: beautifulsoup4 and lxml are not installed")
    print("    pip install -r tests/requirements-test.txt")
else:
    _real_get = kp.get

    def parse(html):
        kp.get = lambda *a, **k: types.SimpleNamespace(text=html)
        return kp.src_cbk_bills()

    PANEL = """
    <h2>Treasury Bills on Offer</h2>
    <div><h4>91-DAY</h4><p>Issue Number: 2698/091</p>
      <p>Auction Date: 3rd September 2026</p><p>Value Dated: 7th September 2026</p>
      <p>Previous Average Interest Rate: 8.7692%</p></div>
    <div><h4>182-DAY</h4><p>Issue Number: 2672/182</p>
      <p>Auction Date: 3rd September 2026</p><p>Value Dated: 7th September 2026</p>
      <p>Previous Average Interest Rate: 8.9400%</p></div>
    <div><h4>364-DAY</h4><p>Issue Number: 2627/364</p>
      <p>Auction Date: 3rd September 2026</p><p>Value Dated: 7th September 2026</p>
      <p>Previous Average Interest Rate: 9.0323%</p></div>"""

    # the two tables that fooled the first version, kept in every fixture so a
    # regression cannot pass by accident
    DECOYS = """
    <table><tr><th>Value Date</th><th>On Offer</th><th>Maturing</th></tr>
      <tr><td>31/08/2026</td><td>2671/182</td><td>2645/182</td></tr>
      <tr><td>24/08/2026</td><td>2669/091</td><td>2683/091</td></tr></table>
    <table><tr><th>Issue Date</th><th>Issue No</th><th>Tenor</th><th>Weighted Average Rate</th></tr>
      <tr><td>04/01/2016</td><td>2141</td><td>91</td><td>10.845</td></tr>
      <tr><td>11/01/2016</td><td>2142</td><td>91</td><td>11.398</td></tr>
      <tr><td>18/01/2016</td><td>2143</td><td>91</td><td>11.802</td></tr></table>"""

    got = parse(PANEL + DECOYS)
    ok("all three tenors come out of the offer panel",
       {"tbill", "tbill182", "tbill364"} <= set(got), str(got))
    ok("the 91-day is exact to four decimals",
       abs(got.get("tbill", 0) - 8.7692) < 1e-9, str(got.get("tbill")))
    ok("the 182-day is the one Serrari had wrong",
       abs(got.get("tbill182", 0) - 8.94) < 1e-9, str(got.get("tbill182")))
    ok("the 364-day is read", abs(got.get("tbill364", 0) - 9.0323) < 1e-9,
       str(got.get("tbill364")))
    ok("the 2016 sample table is not touched",
       got.get("tbill") != 10.845 and 11.398 not in got.values(), str(got))
    ok("nor is the issue number read as a rate",
       2698 not in got.values() and 2672 not in got.values(), str(got))

    # the date: the rate is the previous auction's, the date shown is the next
    ok("the reading is dated a week before the auction on offer",
       got.get("_asof") == "2026-08-27", str(got.get("_asof")))

    # each column is sealed off from its neighbours
    SWAPPED = PANEL.replace("8.9400", "9.9999")
    ok("a change in one column moves only that tenor",
       parse(SWAPPED + DECOYS).get("tbill") == 8.7692
       and parse(SWAPPED + DECOYS).get("tbill182") == 9.9999)

    # --- what the page looks like when it breaks ----------------------------
    ok("the decoy tables alone yield nothing at all",
       parse(DECOYS) == {}, str(parse(DECOYS)))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        parse(DECOYS)
    ok("and the failure names the missing panel",
       "Treasury Bills on Offer" in buf.getvalue(), buf.getvalue().strip())

    ok("a panel with no rates in it yields nothing",
       parse("<h2>Treasury Bills on Offer</h2><h4>91-DAY</h4>"
             "<p>Issue Number: 2698/091</p><p>Auction postponed</p>") == {})
    ok("a panel with rates but no date yields nothing, since age cannot be judged",
       parse("<h2>Treasury Bills on Offer</h2><h4>91-DAY</h4>"
             "<p>Issue Number: 2698/091</p>"
             "<p>Previous Average Interest Rate: 8.77%</p>") == {})

    # Real structure, found 19-12-2026: CBK moved this panel off its old
    # bills-bonds/treasury-bills/ page onto its own URL, whose <title> repeats
    # "Treasury Bills on Offer" ahead of a cookie-consent banner, both sitting
    # before the real panel. The old anchor took its first match and read the
    # banner as "the panel"; the fix anchors on the tenor heading itself,
    # which only the real data pairs with "Issue Number:".
    REAL_PAGE = """
    <title>Treasury Bills on Offer - Central Bank of Kenya</title>
    <div class="cookie-banner">Treasury Bills on Offer
    We use cookies on this website. The Central Bank of Kenya uses cookies
    that are necessary for this website to work, and with your consent to
    measure how the site is used.</div>
    <nav>""" + " ".join(f"Menu item {n}" for n in range(300)) + """</nav>
    <h1>Treasury Bills on Offer</h1>
    """ + PANEL
    # The real page's gap between that first occurrence and the actual panel
    # ran to roughly 10,000 characters of nav and page chrome - comfortably
    # past the old anchor's 1,600-character window. The padding above clears
    # that window too, so a regression back to a first-match anchor fails
    # this test the same way it failed on the real page.
    assert len(REAL_PAGE.split("Treasury Bills on Offer", 1)[1]
               .split("91-DAY", 1)[0]) > 1600, "fixture gap too short to prove the fix"
    got = parse(REAL_PAGE + DECOYS)
    ok("the title and cookie banner repeating the heading are not read as the panel",
       {"tbill", "tbill182", "tbill364"} <= set(got)
       and abs(got.get("tbill", 0) - 8.7692) < 1e-9, str(got))

    # Caught by critic review before it shipped: an anchor hardcoded to
    # 91-DAY specifically lost all three tenors the day 91-DAY genuinely was
    # not on offer, rather than the two tenors that genuinely were.
    NO_91 = """
    <h2>Treasury Bills on Offer</h2>
    <div><h4>182-DAY</h4><p>Issue Number: 2688/182</p>
      <p>Auction Date: 24th December 2026</p><p>Value Dated: 28th December 2026</p>
      <p>Previous Average Interest Rate: 8.8048%</p></div>
    <div><h4>364-DAY</h4><p>Issue Number: 2644/364</p>
      <p>Auction Date: 24th December 2026</p><p>Value Dated: 28th December 2026</p>
      <p>Previous Average Interest Rate: 8.9987%</p></div>"""
    got_no91 = parse(NO_91 + DECOYS)
    ok("a week with no 91-day on offer still yields the 182-day and 364-day that are",
       got_no91.get("tbill182") == 8.8048 and got_no91.get("tbill364") == 8.9987
       and "tbill" not in got_no91, str(got_no91))

    stale_panel = PANEL.replace("2026", "2016")
    got = parse(stale_panel + DECOYS)
    ok("a panel left on a decade-old auction is refused, not published",
       got == {}, str(got))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        parse(stale_panel + DECOYS)
    ok("and the refusal says the date that condemned it",
       "2016" in buf.getvalue() and "cannot be a current auction" in buf.getvalue(),
       buf.getvalue().strip())

    # a failure must return nothing, never the part that parsed first
    ok("a scraper that fails returns nothing at all",
       parse(stale_panel) == {} and parse("<html></html>") == {})

    # --- dates, in the shapes CBK writes them -------------------------------
    ok("CBK's ordinal dates parse", kp._parse_date("3rd September 2026") == "2026-09-03")
    ok("so do 1st, 22nd and 7th",
       (kp._parse_date("1st January 2026"), kp._parse_date("22nd August 2026"),
        kp._parse_date("7th September 2026"))
       == ("2026-01-01", "2026-08-22", "2026-09-07"))
    ok("ISO dates parse", kp._parse_date("2026-07-16") == "2026-07-16")
    ok("day-first slashes parse", kp._parse_date("16/07/2026") == "2026-07-16")
    ok("written months parse", kp._parse_date("16 July 2026") == "2026-07-16")
    ok("a date that is not one gives nothing, rather than today",
       kp._parse_date("n/a") is None and kp._parse_date("") is None)
    ok("an impossible date is refused", kp._parse_date("31/02/2026") is None)

    # --- a rate has to be a rate -------------------------------------------
    ok("a percentage sign does not break it", abs(kp._rate("9.46 %") - 9.46) < 1e-9)
    ok("an amount column is not mistaken for a rate", kp._rate("10,000") is None)
    ok("an issue number is not mistaken for a rate", kp._rate("2612/091") is None)
    ok("a bill cannot pay 300%", kp._rate("300") is None)
    ok("nor nothing at all", kp._rate("0") is None and kp._rate("-") is None)

    kp.get = _real_get

print("\n── READING CBK'S HOMEPAGE KEY RATES")
# Real structure, found 19-12-2026: "Central Bank Rate" had become "CBR",
# "Discount Window" had become "SLF (Disc Window)", "STG POUND" had become
# "STERLING POUND", and the date format had moved from slashes to "11 Aug
# 2026" / "Aug 2026" - none of it raised an error, each renamed field just
# stopped updating and was carried forward until its own cadence alert fired,
# weeks apart per field since each has a different threshold. REPO vanished
# from the block with no replacement label at all. src_cbk() previously had
# no test exercising its own regex logic, only ever a full lambda mock
# standing in for it elsewhere in this suite - this is that missing test.
if not HAVE_BS4:
    print("  ! skipped: beautifulsoup4 and lxml are not installed")
else:
    _real_get = kp.get

    def parse_cbk(html):
        kp.get = lambda *a, **k: types.SimpleNamespace(text=html)
        return kp.src_cbk()

    PAGE_HEAD = "<body><h3>Key Rates</h3>"
    TODAY_RATES = """
    <p>CBR 8.75 % 08 Dec 2026</p>
    <p>KESONIA 8.7509 % 17 Dec 2026</p>
    <p>91-Day T-Bill 8.7493 % 21 Dec 2026</p>
    <p>SLF (Disc Window) 9.25 % 08 Dec 2026</p>
    <p>Deposit Rate 6.94 % Oct 2026</p>
    <p>Savings Rate 3.25 % Oct 2026</p>
    <p>Lending Rate 14.37 % Oct 2026</p>
    <p>Inflation Rate 7.63 % Nov 2026</p>
    """
    TODAY_FX = "<p>US DOLLAR 130.49 STERLING POUND 166.13 EURO 139.61</p>"

    got = parse_cbk(PAGE_HEAD + TODAY_RATES + TODAY_FX + "</body>")
    ok("CBR reads under its new, shortened label",
       got.get("cbr") == 8.75, str(got))
    ok("the discount window reads inside its new SLF label",
       got.get("discount") == 9.25, str(got))
    ok("kesonia and the 91-day, whose labels did not change, still read",
       got.get("kesonia") == 8.7509 and got.get("tbill") == 8.7493, str(got))
    ok("repo is gone from REGISTER, not just unmatched - dropped 19-12-2026 "
       "once CBK stopped publishing any label for it at all",
       "repo" not in kp.REGISTER and "repo" not in got, str(got))
    ok("sterling pound reads under its new, unabbreviated label",
       got.get("kes_gbp") == 166.13, str(got))
    ok("the new 'DD Mon YYYY' date is captured whole, not truncated at the space",
       got.get("_dates", {}).get("cbr") == "08 Dec 2026", str(got.get("_dates")))
    ok("a bare 'Mon YYYY' date, with no day, is captured whole too",
       got.get("_dates", {}).get("inflation") == "Nov 2026", str(got.get("_dates")))

    # a fixture missing one field's label entirely, to prove the logging in
    # src_cbk() itself still names a genuinely absent field - repo no longer
    # exercises this, since it is not something the function looks for any more
    NO_INFLATION = TODAY_RATES.replace(
        "<p>Inflation Rate 7.63 % Nov 2026</p>", "")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        parse_cbk(PAGE_HEAD + NO_INFLATION + TODAY_FX + "</body>")
    ok("a field with no label left anywhere is named in the log, not left to "
       "surface only as a staleness alert weeks later",
       "no match for inflation" in buf.getvalue(), buf.getvalue().strip())

    OLD_RATES = """
    <p>Central Bank Rate 8.75 % 11/08/2026</p>
    <p>KESONIA 8.75 % 11/08/2026</p>
    <p>91-Day T-Bill 8.77 % 11/08/2026</p>
    <p>Discount Window 9.25 % 11/08/2026</p>
    <p>Inflation Rate 6.49 % 11/08/2026</p>
    <p>Lending Rate 14.38 % 11/08/2026</p>
    <p>Savings Rate 3.32 % 11/08/2026</p>
    <p>Deposit Rate 6.84 % 11/08/2026</p>
    """
    OLD_FX = "<p>US DOLLAR 129.47 STG POUND 176.48 EURO 151.20</p>"
    got_old = parse_cbk(PAGE_HEAD + OLD_RATES + OLD_FX + "</body>")
    ok("the old full labels and slash dates still read too, so a reversion would not break this",
       got_old.get("cbr") == 8.75 and got_old.get("discount") == 9.25
       and got_old.get("kes_gbp") == 176.48
       and got_old.get("_dates", {}).get("cbr") == "11/08/2026", str(got_old))

    kp.get = _real_get

    # A regression to the old bills-bonds/treasury-bills/ page would be silent
    # otherwise: that page still answers 200, just with no panel on it any more.
    ok("the Treasury-bills-on-offer URL points at its own dedicated page, not "
       "the general how-to-invest page CBK moved this panel off of",
       kp.CBK_BILLS == "https://centralbank.go.ke/treasury-bills-on-offer/",
       kp.CBK_BILLS)

print("\n── READING SERRARI'S BOND YIELD TABLE")
# Real column headers from the live page on 06-10-2026: every header carries a
# sort arrow and an info icon ("YTM % ↕ i"), and the maturity column reads
# "Matures", not "Maturity". Both changes broke src_serrari_bonds() silently -
# the table was never found, Serrari supplied nothing, and the ladder fell
# back to a typed bond10 figure that was already weeks old, with no error
# louder than a log line nobody was watching. This fixture is that page's real
# structure, decoys included, so a regression here cannot pass by accident.
if not HAVE_BS4:
    print("  ! skipped: beautifulsoup4 and lxml are not installed")
else:
    _real_get = kp.get
    _today = kp.datetime.now(kp.timezone.utc).date()

    def _matures(years):
        return (_today + kp.timedelta(days=int(years * 365.25))).strftime("%d %b %Y")

    def parse_bonds(html):
        kp.get = lambda *a, **k: types.SimpleNamespace(text=html)
        return kp.src_serrari_bonds()

    # (isin, type, name, ytm%, coupon%, dirty, income/1m, time left, years out)
    BOND_DATA = [
        ("KE5000009653", "T-Bond", "FXD1/2019/10Yr", "10.79", "12.44", "105.17", "KES 100,543", "...", 9.8),
        ("KE2000002176", "T-Bond", "FXD1/2011/20Yr", "11.30", "10.00", "99.62", "KES 90,339", "...", 10.4),
        ("KE4000003089", "T-Bond", "FXD1/2010/25Yr", "12.89", "11.25", "95.54", "KES 105,971", "...", 11.2),
        ("KE2000002135", "T-Bond", "SDB1/2011/30Yr", "13.20", "12.00", "94.83", "KES 113,887", "...", 14.3),
        ("KE1000000001", "T-Bond", "FXD2/2015/15Yr", "10.90", "11.00", "98.00", "KES 95,000", "...", 6.5),
        ("KE1000000002", "T-Bond", "FXD3/2016/14Yr", "11.05", "11.20", "98.40", "KES 96,000", "...", 6.9),
        ("KE1000000004", "T-Bond", "FXD4/2017/13Yr", "11.40", "11.50", "99.00", "KES 97,000", "...", 7.5),
        ("KE5000006980", "Infrastructure Bond", "IFB1/2017/12Yr", "11.86", "12.50", "103.11", "KES 121,232", "...", 9.1),
        ("KE8000006430", "Infrastructure Bond", "IFB1/2024/8.5Yr", "12.42", "18.46", "127.41", "KES 144,887", "...", 10.9),
        ("KE1000000005", "Infrastructure Bond", "IFB3/2023/10Yr", "12.00", "13.00", "105.00", "KES 125,000", "...", 11.8),
        ("KE7000003546", "Infrastructure Bond", "IFB1/2021/18Yr", "12.43", "12.67", "102.00", "KES 124,222", "...", 12.4),
        ("KE1000000003", "Infrastructure Bond", "IFB2/2022/9Yr", "11.60", "12.00", "101.00", "KES 118,000", "...", 7.0),
        ("KE7000007760", "Corporate Bond", "KENYA MORTGAGE REFINAN", "10.88", "12.50", "104.78", "KES 101,399", "...", 10.1),
        ("KE9800007214", "Corporate Bond", "LINZI 003 IABS FXD MED", "17.91", "15.04", "89.09", "KES 168,821", "...", 13.7),
    ]
    BOND_ROWS = "".join(
        f"<tr><td>{isin}</td><td>{btype}</td><td>{name}</td><td>{ytm}%</td>"
        f"<td>{coupon}%</td><td>{dirty}</td><td>{income}</td><td>{left}</td>"
        f"<td>{_matures(years)}</td></tr>"
        for isin, btype, name, ytm, coupon, dirty, income, left, years in BOND_DATA
    )
    # the explainer tables that sit above the yield table on the real page -
    # no ytm/matures/type column between them, so they must not be mistaken
    # for the one that carries the actual rates
    DECOY_TABLES = """
    <table><tr><th>Product</th><th>Typical period</th><th>How the return is earned</th></tr>
      <tr><td>Treasury bill</td><td>91, 182 or 364 days</td><td>Bought below face value</td></tr>
      <tr><td>Treasury bond</td><td>Medium to long term</td><td>Usually pays interest</td></tr></table>
    <table><tr><th>Tax treatment</th><th>Tax deducted</th><th>Approximate net annual</th></tr>
      <tr><td>15% withholding tax</td><td>KES 18,000</td><td>KES 102,000</td></tr>
      <tr><td>10% withholding tax</td><td>KES 12,000</td><td>KES 108,000</td></tr>
      <tr><td>Tax-exempt infrastructure</td><td>Nil</td><td>KES 120,000</td></tr></table>"""
    YIELD_TABLE = f"""
    <table><tr><th>ISIN ↕ i</th><th>Type ↕ i</th><th>Bond ↕ i</th><th>YTM ↕ i</th>
      <th>Coupon ↕ i</th><th>Dirty ↕ i</th><th>Income /1m ↕ i</th>
      <th>Time left ↕ i</th><th>Matures ↕ i</th></tr>
      {BOND_ROWS}</table>"""

    got = parse_bonds(DECOY_TABLES + YIELD_TABLE)
    ok("the decorated, renamed header is still found and bond10 is read",
       "bond10" in got, str(got))
    ok("and infra is read alongside it", "infra" in got, str(got))
    ok("bond10 is the median T-Bond yield within 8 to 12 years",
       got.get("bond10") == round(kp.st.median([10.79, 11.30, 12.89]), 2),
       str(got.get("bond10")))
    ok("infra is the median Infrastructure Bond yield within 8 to 12 years",
       got.get("infra") == round(kp.st.median([11.86, 12.42, 12.00]), 2),
       str(got.get("infra")))
    ok("neither figure is a corporate bond's yield",
       10.88 not in got.values() and 17.91 not in got.values(), str(got))

    # the live page actually splits this listing across several tables of
    # identical shape (short, medium and long maturities each their own
    # <table>) - reading only the first one is exactly the bug this function
    # shipped with on 06-10-2026: 12 bonds parsed, bond10 and infra both None,
    # because every issue in the 5-15 year band sat in a table never reached
    split = len(BOND_DATA) // 2
    def _rows(data):
        return "".join(
            f"<tr><td>{isin}</td><td>{btype}</td><td>{name}</td><td>{ytm}%</td>"
            f"<td>{coupon}%</td><td>{dirty}</td><td>{income}</td><td>{left}</td>"
            f"<td>{_matures(years)}</td></tr>"
            for isin, btype, name, ytm, coupon, dirty, income, left, years in data
        )
    def _table(data):
        return (f"<table><tr><th>ISIN ↕ i</th><th>Type ↕ i</th>"
                f"<th>Bond ↕ i</th><th>YTM ↕ i</th><th>Coupon ↕ i</th>"
                f"<th>Dirty ↕ i</th><th>Income /1m ↕ i</th>"
                f"<th>Time left ↕ i</th><th>Matures ↕ i</th></tr>"
                f"{_rows(data)}</table>")
    SPLIT_PAGE = (DECOY_TABLES + _table(BOND_DATA[:split]) + _table(BOND_DATA[split:]))
    got_split = parse_bonds(SPLIT_PAGE)
    ok("bonds split across two identically-headed tables are both read",
       got_split.get("bond10") == got.get("bond10")
       and got_split.get("infra") == got.get("infra"),
       str(got_split))

    ok("decoy tables alone, with no yield table, yield nothing",
       parse_bonds(DECOY_TABLES) == {}, str(parse_bonds(DECOY_TABLES)))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        parse_bonds(DECOY_TABLES)
    ok("and the failure is logged, not swallowed",
       "serrari bonds FAILED" in buf.getvalue(), buf.getvalue().strip())

    # fewer than two issues in the 8-12 band widens to 5-15 rather than
    # reporting nothing - the one government bond in dropping the 10.4 and
    # 11.2-year rows leaves a single 9.8-year issue, which should not pass on
    # its own
    THIN_ROWS = "".join(
        f"<tr><td>{isin}</td><td>{btype}</td><td>{name}</td><td>{ytm}%</td>"
        f"<td>{coupon}%</td><td>{dirty}</td><td>{income}</td><td>{left}</td>"
        f"<td>{_matures(years)}</td></tr>"
        for isin, btype, name, ytm, coupon, dirty, income, left, years in BOND_DATA
        if years not in (10.4, 11.2)
    )
    THIN_TABLE = f"""
    <table><tr><th>ISIN ↕ i</th><th>Type ↕ i</th><th>Bond ↕ i</th><th>YTM ↕ i</th>
      <th>Coupon ↕ i</th><th>Dirty ↕ i</th><th>Income /1m ↕ i</th>
      <th>Time left ↕ i</th><th>Matures ↕ i</th></tr>
      {THIN_ROWS}</table>"""
    got_thin = parse_bonds(DECOY_TABLES + THIN_TABLE)
    ok("a lone issue in the narrow band widens to 5-15 years rather than standing alone",
       got_thin.get("bond10") == round(kp.st.median([10.79, 10.90, 11.05, 11.40, 13.20]), 2),
       str(got_thin.get("bond10")))

    kp.get = _real_get

print("\n── A DAILY FAST PASS MUST NOT DAMAGE THE SLOW SERIES")
# The schedule in DEPLOY.md A6 runs --fast daily and the full sweep weekly. A
# fast row simply omits the indicators it does not collect, so an annual figure
# must build its history from the full runs only, and must not read the gaps
# between them as anything at all.
mixed = []
for world, infl in [(3.2, 7.0), (None, 7.0), (None, 6.8), (None, 6.8),
                    (3.1, 6.5), (None, 6.5), (None, 6.5), (None, 6.2)]:
    row = {"inflation": infl}
    if world is not None:
        row["world_gdp"] = world
    mixed.append({"values": row})

res = kp.score({"inflation": 6.0, "world_gdp": 3.0},
               {"inflation": "cbk", "world_gdp": "imf"}, mixed, [])
w = next(r for r in res if r["id"] == "world_gdp")
i = next(r for r in res if r["id"] == "inflation")
ok("an annual series sees only the full runs that carry it",
   w["hist"] == [3.2, 3.1, 3.0], str(w["hist"]))
ok("and its prior is the previous full run, not yesterday's fast one",
   w["prior"] == 3.1, str(w["prior"]))
ok("its change is measured across full runs",
   abs(w["delta"] - (3.0 - 3.1)) < 1e-9, str(w["delta"]))
ok("a daily series still gets its own full line",
   i["hist"] == [7.0, 6.8, 6.5, 6.2, 6.0], str(i["hist"]))
ok("the repeated fast readings added no points to it",
   len(i["hist"]) == 5, str(i["hist"]))

print("\n── EVERY BILL IS DATED BY THE SOURCE THAT SUPPLIED IT")
# The date has to follow the same precedence the reconciler does. Hard-coding
# it the other way round left the 91-day with no date at all once CBK's auction
# panel overtook the homepage - no date means no age means no staleness check,
# which is the blind spot that let the 182-day sit frozen for six weeks.
def _fresh(cbkbills, sbills, cbk_tbill=None):
    by = {"cbkbills": dict(cbkbills), "sbills": dict(sbills),
          "cbk": ({"tbill": cbk_tbill} if cbk_tbill is not None else {})}
    return kp.freshness(by, {})

# Dated relative to today: freshness() measures age against the real clock, so
# a hard-coded date turns these checks into time bombs that fail as the calendar
# moves on (they did, a month after they were written).
from datetime import date as _date, timedelta as _td
PANEL_ASOF = (_date.today() - _td(days=6)).isoformat()
PANEL = {"tbill": 8.7692, "tbill182": 8.94, "tbill364": 9.0323, "_asof": PANEL_ASOF}
OLDSER = {"tbill": 8.8, "tbill182": 8.97, "tbill364": 9.04, "_asof": "2026-07-16"}

f = _fresh(PANEL, OLDSER, cbk_tbill=8.769)
ok("the 91-day is dated even though the homepage also has it",
   f.get("tbill", {}).get("asOf") == PANEL_ASOF, str(f.get("tbill")))
ok("and by the auction panel, not by Serrari's older one",
   f.get("tbill182", {}).get("asOf") == PANEL_ASOF, str(f.get("tbill182")))
ok("so all three are monitored for staleness",
   all(f.get(k, {}).get("ageDays") is not None
       for k in ("tbill", "tbill182", "tbill364")), str(sorted(f)))
ok("and none of them is stale at six days",
   not any(f[k]["stale"] for k in ("tbill", "tbill182", "tbill364")), str(f))

# CBK's panel goes down: Serrari takes over, and its own age shows
f = _fresh({}, OLDSER, cbk_tbill=8.769)
ok("when the panel fails, the fallback brings its own date",
   f.get("tbill182", {}).get("asOf") == "2026-07-16", str(f.get("tbill182")))
ok("and that date is old enough to be flagged", f["tbill182"]["stale"] is True)
ok("the homepage 91-day is left undated rather than given a borrowed one",
   "tbill" not in f or f["tbill"].get("asOf") != "2026-07-16", str(f.get("tbill")))

# everything down. The typed lane still lists these keys - they have a manual
# fallback - but with no date, which is the honest answer rather than today's.
f = _fresh({}, {}, cbk_tbill=8.769)
ok("with no auction source at all, no bill claims a date",
   all(f.get(k, {}).get("asOf") is None for k in ("tbill182", "tbill364")),
   str({k: f.get(k) for k in ("tbill182", "tbill364")}))
ok("and an undated figure is treated as stale, not as fresh",
   all(f.get(k, {}).get("stale") for k in ("tbill182", "tbill364")),
   str({k: f.get(k) for k in ("tbill182", "tbill364")}))

print("\n── A REPEATED PRINT IS ONE OBSERVATION, NOT MANY")
# Daily snapshots of a monthly series used to count every repeat, so 39 copies
# of two lending-rate prints produced a "derived" range 0.01 points wide.
_spine = {}
_same = [{"values": {"lending": 14.39 if i < 30 else 14.40, "cbr": 8.75}} for i in range(39)]
_b = {x["name"]: x for x in kp.build_breaks({"lending": 14.39, "cbr": 8.75}, _spine, _same)}
_m = _b.get("Bank margin over policy", {})
ok("39 snapshots of two prints fall back to the published range", _m.get("basis") == "judgement", str(_m))
ok("and count as two distinct readings", _m.get("n") == 2, str(_m))
_vary = [{"values": {"lending": 14.0 + i * 0.05, "cbr": 8.75}} for i in range(30)]
_b = {x["name"]: x for x in kp.build_breaks({"lending": 14.39, "cbr": 8.75}, _spine, _vary)}
_m = _b.get("Bank margin over policy", {})
ok("30 genuinely different readings still derive a range", _m.get("basis") == "derived" and _m.get("n") == 30, str(_m))
ok("and that range is not collapsed", _m["normalHi"] - _m["normalLo"] > 1.0, str(_m))

print("\n── NSE, FRED AND CBK'S FX PANEL NOW CARRY A REAL DATE TOO")
# Before this, freshness() only ever dated the CBK panel, the bill auctions
# and Trading Economics - NSE, FRED and CBK's FX rates had no entry at all,
# so the app fell back to whatever date the seed happened to be authored
# with, forever. A live value with a stale-looking label is the same lie as
# a stale value that looks live.
NSE_DAY = _date.today() - _td(days=1)
nse_by = {"nse": {"nasi": 238.61, "nse20": 4165.11, "_asof": NSE_DAY.strftime("%d-%b-%Y")}}
f = kp.freshness(nse_by, {})
ok("NSE's own statistics date is captured", f.get("nasi", {}).get("asOf") == NSE_DAY.isoformat(),
   str(f.get("nasi")))
ok("every NSE figure that came back gets dated, not just one",
   f.get("nse20", {}).get("asOf") == NSE_DAY.isoformat(), str(f.get("nse20")))
ok("a fresh NSE pull is not stale", f["nasi"]["stale"] is False, str(f["nasi"]))

fred_by = {"fred": {"brent": 74.2, "_brent_asof": "2026-09-17"}}
f = kp.freshness(fred_by, {})
ok("FRED's own observation date is used, not today's date",
   f.get("brent", {}).get("asOf") == "2026-09-17", str(f.get("brent")))

fx_by = {"cbk": {"kes_usd": 129.61}}
f = kp.freshness(fx_by, {})
ok("CBK's FX panel is dated as fetched live, same as the MMF and bond rungs",
   f.get("kes_usd", {}) == {"asOf": kp.datetime.now(kp.timezone.utc).date().isoformat(),
                            "ageDays": 0, "stale": False, "why": "fetched live"},
   str(f.get("kes_usd")))

ok("a garbled NSE date does not crash the run", kp.freshness(
   {"nse": {"nasi": 238.61, "_asof": "not-a-date"}}, {}) is not None)

print("\n── OLD IS NOT THE SAME AS OVERDUE")
# A quarterly figure is not published the day the quarter ends. KNBS releases
# GDP about three months later, so a 155-day-old GDP reading is a normal one.
# Thresholds set to the cycle alone flagged all three fiscal series every run,
# which teaches the reader to ignore the flag - and the flag is the only thing
# that would have shown the 182-day bill going quiet.
C = kp.MANUAL_CADENCE
ok("quarterly GDP tolerates a real publication lag",
   C["gdp"] >= 190, str(C["gdp"]))
ok("and debt to GDP", C["debt_gdp"] >= 190, str(C["debt_gdp"]))
# The current account is not quarterly BOP statistics, which do lag like the
# two above - CBK restates it as a rolling 12-month figure in every bi-monthly
# MPC release, so a 200-day grace period let it sit a full cycle stale before
# ever flagging it (caught 2026-10-20: the app held 30-06-2026's -3.0% past
# the 07-10-2026 release that had already moved it to -3.1%, 12mo to Aug).
ok("the current account follows the bi-monthly MPC cycle, not the BOP one",
   60 <= C["cab"] <= 90, str(C["cab"]))
ok("the monthly debt stock allows for the Treasury's lag",
   110 <= C["debt"] <= 150, str(C["debt"]))
ok("but a weekly auction still gets days, not months",
   C["tbill182"] <= 14, str(C["tbill182"]))
ok("every threshold is longer than the cycle it guards",
   all(C[k] > kp.STALE_DAYS[kp.REGISTER[k][4]] * 0.9
       for k in ("gdp", "cab", "debt", "npl") if k in C and k in kp.REGISTER),
   str({k: (C.get(k), kp.REGISTER[k][4]) for k in ("gdp", "cab", "debt", "npl")}))

# the live ages from the 2 September run must no longer raise an alarm
for name, age, should_flag in (("gdp", 155, False), ("debt", 94, False),
                               ("debt_gdp", 155, False), ("cab", 64, False),
                               ("npl", 33, False), ("tbill182", 48, True)):
    ok(f"{name} at {age} days is {'flagged' if should_flag else 'not flagged'}",
       (age > C[name]) == should_flag, f"threshold {C[name]}")

print("\n── THE 182-DAY BILL")
ok("it is registered as a weekly instrument",
   REG["tbill182"][4] == "weekly", REG["tbill182"][4])
ok("a weekly figure goes stale in under a fortnight",
   kp.STALE_DAYS["weekly"] <= 12, str(kp.STALE_DAYS["weekly"]))
ok("a typed 182-day rate is not allowed to stand for three weeks",
   kp.MANUAL_CADENCE["tbill182"] <= 10, str(kp.MANUAL_CADENCE["tbill182"]))
ok("CBK is asked first, Serrari second, typing last",
   kp.PRECEDENCE["tbill182"] == ["cbkbills", "sbills", "cytonn", "manual"],
   str(kp.PRECEDENCE["tbill182"]))
ok("CBK's own auction panel leads all three tenors",
   all(kp.PRECEDENCE[k][0] == "cbkbills"
       for k in ("tbill", "tbill182", "tbill364")),
   str({k: kp.PRECEDENCE[k][0] for k in ("tbill", "tbill182", "tbill364")}))
ok("the homepage rate backs up the 91-day rather than leading it",
   kp.PRECEDENCE["tbill"][:2] == ["cbkbills", "cbk"], str(kp.PRECEDENCE["tbill"]))
ok("all three tenors have two independent live sources",
   all(len([x for x in kp.PRECEDENCE[k] if x != "manual"]) >= 2
       for k in ("tbill", "tbill182", "tbill364")),
   str({k: kp.PRECEDENCE[k] for k in ("tbill", "tbill182", "tbill364")}))
ok("a plausible range is enforced on it", kp.PLAUSIBLE["tbill182"] == (0, 40))

print("\n── EVERY REGISTERED INDICATOR CAN ACTUALLY BE FILLED")
src = SRC.read_text()
unreachable = [k for k in REG
               if k not in kp.PRECEDENCE and f'"{k}"' not in src.split("PRECEDENCE")[0]]
ok("every indicator has a stated source order or a scraper",
   all(k in kp.PRECEDENCE or f'"{k}"' in src for k in REG),
   ",".join(unreachable))
weekly_or_faster = [k for k, v in REG.items() if v[4] in ("daily", "weekly")]
ok("the fast pass exists for the figures that move fastest", len(weekly_or_faster) > 3,
   str(len(weekly_or_faster)))

print("\n── THE SOURCE REPORT")
ok("--sources is wired up", "--sources" in src and "def sources_report" in src)
ok("it is documented in the usage banner", "--sources  what each source" in src)
ok("it reports what parsed, not just what answered",
   "returned nothing" in src and "fell back" in src)
ok("--health still exists for reachability", "def health_report" in src)
ok("--health also checks the alert channel, not just data sources",
   "Telegram API" in src and "api.telegram.org" in src.split("def health_report")[1][:2000])

print("\n── THE SOURCE REPORT ACTUALLY RUNS")
# Not "the string is in the file" - the function is executed with every fetcher
# stubbed, including one that fails, and its output is read back. This is the
# command someone runs when a rate looks frozen; it has to work.
kp.src_cbk = lambda: {"cbr": 8.75, "inflation": 6.49, "kes_usd": 129.34,
                      "tbill": 8.77, "lending": 14.38, "deposit": 6.84,
                      "savings": 3.32, "kesonia": 8.75,
                      "discount": 9.25, "kes_eur": 149.6, "kes_gbp": 175.11}
kp.src_nse = lambda: {"nasi": 145.2, "nse20": 2400.0, "nse25": 4100.0,
                      "bank_idx": 190.0, "mktcap": 2600.0}
kp.src_fred = lambda: {"fed_funds": 4.33, "us10y": 4.63}
kp.src_serrari = lambda: {"mmf_top": 12.1, "mmf_avg": 10.4}
kp.src_serrari_bonds = lambda: {"bond10": 13.5, "infra": 12.8}
kp.src_cbk_bills = lambda: {}             # CBK not answering
kp.src_serrari_bills = lambda: {}          # and Serrari's scraper broken too
kp.src_te = lambda: ({"pmi": 50.1}, {})
kp.src_fx = lambda: {}
kp.src_imf = lambda: ({}, {})
kp.src_worldbank = lambda: ({}, {})
kp.src_te_rates = lambda: ({}, {})
kp.src_cytonn = lambda: ({}, {})
kp.src_manual = lambda: ({"npl": 16.4,
                          "cab": -3.0, "gdp": 5.3, "debt": 11.6,
                          "debt_gdp": 69.9,
                          "tbill182": 9.0, "tbill364": 9.5}, {})
kp.src_sheet = lambda: ({}, {}, [])
kp.FAST = True

buf = io.StringIO()
try:
    with contextlib.redirect_stdout(buf):
        kp.sources_report()
    out = buf.getvalue()
    ran = True
except Exception as exc:                                    # noqa: BLE001
    out, ran = f"{type(exc).__name__}: {exc}", False
ok("it runs end to end without raising", ran, out[:200])
ok("a scraper that returned nothing is named as such",
   "sbills" in out and "returned nothing" in out, "")
ok("and the indicator it feeds is flagged as having fallen back",
   re.search(r"tbill182.*fell back", out) is not None, "")

# The false positive this test exists for: manual is the FIRST choice for
# several indicators, so a manual figure there is the system working.
assert kp.PRECEDENCE["debt_gdp"][0] == "manual"
ok("an indicator whose first choice is a typed figure is not flagged",
   not re.search(r"debt_gdp .*fell back", out),
   [l for l in out.splitlines() if l.strip().startswith(("cab ", "debt_gdp "))])

m = re.search(r"(\d+) of (\d+) indicators have a figure", out)
ok("the tally is stated", m is not None, "")
ok("and cannot exceed the register it counts against",
   m and int(m.group(1)) <= int(m.group(2)), m.group(0) if m else "")
ok("keys collected but not registered are listed separately, not counted",
   "collected but not registered" in out and "mmf_top" in out, "")

# npl is the only remaining World Bank fallback and has no live source, so a
# typed figure going missing is filled from an annual series with a caveat.
# Reporting it as MISSING sent someone looking for a figure the app already had.
_prev_manual = kp.src_manual
kp.src_manual = lambda: ({"cab": -3.0, "gdp": 5.3, "debt": 11.6,
                          "debt_gdp": 69.9}, {})          # no npl typed
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    kp.sources_report()
out_fb = buf.getvalue()
kp.src_manual = _prev_manual

ok("a key with an annual fallback is not called missing",
   not re.search(r"npl.*MISSING", out_fb),
   [l for l in out_fb.splitlines() if "npl" in l])
ok("it is described as filled by the fallback instead",
   re.search(r"npl.*annual fallback fills it", out_fb) is not None,
   [l for l in out_fb.splitlines() if "npl" in l])
ok("and the summary says where that figure comes from",
   "World Bank annual series, relabelled and caveated" in out_fb, "")
ok("a key with no fallback at all is still called missing",
   "world_gdp" in out_fb.split("missing entirely")[1][:60]
   if "missing entirely" in out_fb else False,
   out_fb.split("missing entirely")[1][:60] if "missing entirely" in out_fb else "none")
ok("npl is not in that missing list",
   "npl" not in out_fb.split("missing entirely")[1][:80]
   if "missing entirely" in out_fb else True, "")

# "is the connection working" is a different question from "is the figure
# fresh", and it gets its own line rather than being inferred from the table.
ok("the report states how many live sources answered",
   re.search(r"connection: \d+ of \d+ live sources answered", out) is not None,
   [l for l in out.splitlines() if "connection" in l])
ok("and names the ones that did not",
   "SILENT: " in out and "cbkbills" in out.split("SILENT: ")[1][:60],
   [l for l in out.splitlines() if "connection" in l])

print("\n── A TOTAL OUTAGE IS CAUGHT SAME-DAY, NOT AFTER A WEEK")
# The watchdog only speaks up once every reading has sat unchanged for eight
# days - fine for one publisher going quiet, far too slow for the box itself
# losing its route out. source_health() is what main() checks on every single
# run to catch that second case immediately.
mixed = {"cbk": {"cbr": 8.75, "inflation": 6.49}, "nse": {},
        "fred": {"_asOf": {"fed_funds": "2026-09-01"}}, "manual": {"npl": 16.4}}
live, dead = kp.source_health(mixed)
ok("a source with a real reading counts as live", live == ["cbk"], live)
ok("an empty dict counts as dead", "nse" in dead, dead)
ok("a dict holding only an underscored key is dead, not live",
   "fred" in dead, dead)
ok("manual is not judged as a network source either way",
   "manual" not in live and "manual" not in dead, (live, dead))

everything_down = {"cbk": {}, "nse": {}, "fred": {}, "serrari": {},
                   "sbonds": {}, "cbkbills": {}, "sbills": {}, "te": {}}
live2, dead2 = kp.source_health(everything_down)
ok("when every source comes back empty, none is called live",
   live2 == [], live2)
ok("and every one of them is named as dead",
   sorted(dead2) == sorted(everything_down), dead2)

print("\n── A STALE SIGNAL SAYS SO IN THE ALERT, NOT JUST IN --SOURCES")
# The NSE incident this section guards: five indices carried forward the same
# 17 August reading for five weeks while the collector kept running and
# writing a fresh data.json every day. Nothing upstream of --sources said so
# out loud until a phone review caught it by eye.
stale_sig = [{"id": "nasi", "label": "NSE All Share", "value": 238.61,
             "stale": True, "ageDays": 33}]
line = kp.stale_alert_line(stale_sig)
ok("a stale signal produces an alert line", line is not None, line)
ok("naming the indicator", "NSE All Share" in line, line)
ok("and how many days it has sat there", "33d" in line, line)

fresh_sig = [{"id": "nasi", "label": "NSE All Share", "value": 240.0,
             "stale": False, "ageDays": 0}]
ok("a signal within its own cadence produces no alert at all",
   kp.stale_alert_line(fresh_sig) is None)
ok("and neither does an empty run", kp.stale_alert_line([]) is None)

print("\n── A SOURCE THAT ANSWERS, PARSES, AND IS STILL STALE")
# The failure that hid for weeks and that neither --health nor a parse check
# sees: serrarigroup answered, the table parsed, 8.97% came back - and the
# auction it belongs to was six weeks old. Reachability said fine. Parsing
# said fine. The number was stale at the publisher.
kp.src_serrari_bills = lambda: {"tbill182": 8.97, "tbill364": 9.04,
                                "_asof": "2026-07-16"}
kp.src_te = lambda: ({"pmi": 50.1}, {"pmi": "2026-08-01"})
kp.src_manual = lambda: ({"npl": 16.4,
                          "cab": -3.0, "gdp": 5.3, "debt": 11.6,
                          "debt_gdp": 69.9},
                         {"npl": (_date.today() - _td(days=5)).isoformat()})   # relative to today, like the panel dates above: a fixed date went stale on its own
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    kp.sources_report()
out2 = buf.getvalue()

ok("the reading's own date is shown, not the time it was fetched",
   "2026-07-16" in out2, "")
ok("its age in days is shown beside it",
   re.search(r"tbill182.*2026-07-16\s+\d+", out2) is not None,
   [l for l in out2.splitlines() if "tbill182" in l])
ok("and it is called out rather than left to be noticed",
   re.search(r"tbill182.*SOURCE IS STALE", out2) is not None,
   [l for l in out2.splitlines() if "tbill182" in l])
ok("both faults are shown, not just the first - CBK gave nothing AND "
   "the source that answered is weeks behind",
   re.search(r"tbill182.*fell back, SOURCE IS STALE", out2) is not None,
   [l for l in out2.splitlines() if "tbill182" in l])
ok("the summary says plainly that collecting more often will not help",
   "collecting more often will not move them" in out2, "")
ok("and that a normal publication lag is not what it means",
   "publication lag" in out2, "")
ok("a value is still reported - it is stale, not missing",
   re.search(r"tbill182\s+8\.97", out2) is not None, "")
# and when CBK itself answers with a stale auction, that is stale only - it
# did not fall back to anything
kp.src_cbk_bills = lambda: {"tbill182": 8.97, "tbill364": 9.04,
                            "_asof": "2026-07-16"}
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    kp.sources_report()
out3 = buf.getvalue()
ok("a first-choice source that is stale is marked stale, not fallen back",
   re.search(r"tbill182.*SOURCE IS STALE", out3) is not None
   and not re.search(r"tbill182.*fell back", out3),
   [l for l in out3.splitlines() if "tbill182" in l])
ok("and the date shown is CBK's own auction date",
   re.search(r"tbill182.*2026-07-16", out3) is not None, "")
kp.src_cbk_bills = lambda: {}

# and the three problems stay apart
ok("a figure typed with a recent date is not flagged",
   not re.search(r"\bnpl\b.*(STALE|no date)", out2),
   [l for l in out2.splitlines() if l.strip().startswith("npl ")])
ok("a figure typed with no date at all is a separate, milder note",
   "typed but carrying no date" in out2 and "debt_gdp" in out2.split("typed but carrying no date")[1],
   "")
ok("a fresh live source is flagged as nothing at all",
   not re.search(r"\bcbr\b.*(STALE|fell back|no date)", out2),
   [l for l in out2.splitlines() if l.strip().startswith("cbr ")])

print("\n── THE SESSION VARIABLES EVERY OTHER COMMAND DEPENDS ON")
# $V and $K are shell variables. They live only in the terminal they were typed
# into, and 37 commands in the guide use them. A new tab loses them and every
# one of those commands fails with "hostname contains invalid characters",
# which names neither the cause nor the fix. Section 0 has to establish them,
# and it has to be the only place that does.
import os
import subprocess
import tempfile
import textwrap

deploy_text = (ROOT / "DEPLOY.md").read_text()
uses = deploy_text.count("ssh $K $V")
first_use = deploy_text.index("ssh $K $V")
defs = [i for i in range(len(deploy_text))
        if deploy_text.startswith('V="bgkaranja', i)]
ok("the guide really does lean on these variables", uses > 20, str(uses))
ok("they are defined exactly once, so there is one place to look",
   len(defs) == 1, f"{len(defs)} definitions")
ok("and defined before the first command that needs them",
   defs and defs[0] < first_use, f"defined at {defs[0] if defs else -1}, used at {first_use}")
ok("section 0 is where that happens",
   deploy_text.index("## 0 · Every session starts here") < defs[0])
ok("the error it produces is named, so it is self-diagnosing",
   "hostname contains invalid characters" in deploy_text)
ok("and told apart from the two it is confused with",
   "Permission denied (publickey)" in deploy_text
   and "Could not resolve hostname" in deploy_text)

# run section 0 for real, against a stand-in ssh
s0 = deploy_text[deploy_text.index("## 0 · Every session starts here"):]
s0_block = s0.split("```bash", 1)[1].split("```", 1)[0].strip()
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    (tmp / "bin").mkdir()
    (tmp / "bin" / "ssh").write_text(textwrap.dedent("""\
        #!/bin/bash
        # argv mirrors real ssh: options, hostname, then the command
        while [ "$1" = "-i" ]; do shift 2; done
        host="$1"; shift
        case "$host" in
          ""|*" "*) echo "hostname contains invalid characters" >&2; exit 255;;
        esac
        echo "$@" | sed 's/^echo //' | tr -d '"'
        """))
    (tmp / "bin" / "ssh").chmod(0o755)
    env = {**os.environ, "HOME": str(tmp), "PATH": f"{tmp / 'bin'}:{os.environ['PATH']}"}
    env.pop("V", None); env.pop("K", None)

    first = subprocess.run(["bash", "-c", s0_block], env=env, capture_output=True, text=True)
    ok("section 0 runs on a machine that has never seen it",
       first.returncode == 0 and "reachable" in first.stdout, first.stderr[:120])
    ok("and it wrote the file so the next terminal is cheaper",
       (tmp / ".kenya-pulse-env").exists())

    second = subprocess.run(["bash", "-c", s0_block], env=env, capture_output=True, text=True)
    ok("running it again reads the file rather than rewriting it",
       second.returncode == 0 and "reachable" in second.stdout, second.stderr[:120])

    # Everything a session needs has to be in that one file. Saving only V and
    # K left $SRC and the kp helper behind, and a new terminal then failed with
    # "not a git repository" and "kp: command not found" instead.
    envfile = (tmp / ".kenya-pulse-env").read_text()
    for name in ("V=", "K=", "SRC=", "kp()"):
        ok(f"the file carries {name.rstrip('=()')}", name in envfile, envfile[:200])

    # and it all survives into a genuinely new shell
    fresh = subprocess.run(
        ["bash", "-c", '. ~/.kenya-pulse-env; echo "V=$V"; echo "SRC=$SRC"; '
                       'type kp >/dev/null 2>&1 && echo KP_OK; kp --sources'],
        env=env, capture_output=True, text=True)
    ok("a new terminal that only sources the file gets the host",
       "V=bgkaranja@" in fresh.stdout, fresh.stdout[:120])
    ok("and the checkout path", "SRC=" in fresh.stdout and "kenya-pulse-src" in fresh.stdout,
       fresh.stdout[:120])
    ok("and the kp helper", "KP_OK" in fresh.stdout, fresh.stdout[:120])
    ok("kp passes its flags through to the collector",
       "kenya_pulse.py --sources" in fresh.stdout, fresh.stdout[-200:])
    ok("and runs it as kpulse, the way cron does",
       "sudo -u kpulse" in fresh.stdout, fresh.stdout[-200:])
    ok("and yields the same host both times",
       [l for l in first.stdout.splitlines() if l.startswith("V=")]
       == [l for l in second.stdout.splitlines() if l.startswith("V=")],
       first.stdout + "|" + second.stdout)

    # and the failure it exists to prevent
    naked = subprocess.run(["bash", "-c", 'ssh $K $V "crontab -l | grep x"'],
                           env=env, capture_output=True, text=True)
    ok("without it, the reported error is exactly what appears",
       "hostname contains invalid characters" in naked.stderr, naked.stderr[:120])

print("\n── THE CRON BLOCK IN DEPLOY.MD ACTUALLY WORKS")
# The command in the deploy guide is extracted from the document and run for
# real against a stand-in crontab. A documented command nobody executes is a
# guess, and this one has to be safe to run twice on a box that already has
# other jobs in it.
import subprocess
import tempfile
import textwrap

deploy = (ROOT / "DEPLOY.md").read_text()
a6 = deploy[deploy.index("## A6 · Change the schedule"):deploy.index("## A7 ")]
# the first fence in A6 only looks; the second is the one that writes
block = a6.split("```bash")[2].split("```", 1)[0].strip()
ok("the A6 cron block is still findable", "crontab -" in block, block[:60])

# unwrap `ssh $K $V "…"` so the inner script runs locally
inner = block[block.index('"') + 1:block.rindex('"')]

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    fake = tmp / "crontab"
    fake.write_text(textwrap.dedent("""\
        #!/bin/bash
        # faithful crontab(1): understands -u, and the writer drains stdin
        # before replacing the spool, the way Debian's does
        STORE="$CRONTEST_STORE"
        if [ "$1" = "-u" ]; then USER_ARG="$2"; shift 2; fi
        case "$1" in
          -l) [ -s "$STORE" ] || { echo "no crontab" >&2; exit 1; }; cat "$STORE";;
          -)  t=$(mktemp); cat > "$t"; mv "$t" "$STORE";;
          *)  exit 2;;
        esac
        """))
    fake.chmod(0o755)
    # and a sudo that just runs what it is given
    (tmp / "sudo").write_text('#!/bin/bash\nexec "$@"\n')
    (tmp / "sudo").chmod(0o755)
    store = tmp / "spool"
    env = {**__import__("os").environ,
           "PATH": f"{tmp}:{__import__('os').environ['PATH']}",
           "CRONTEST_STORE": str(store)}

    def run():
        return subprocess.run(["bash", "-c", inner], env=env,
                              capture_output=True, text=True)

    # 1. an empty crontab
    r = run()
    ok("it runs cleanly against an empty crontab", r.returncode == 0, r.stderr[:120])
    ok("and installs three collector entries",
       store.read_text().count("kenya_pulse.py") == 3, store.read_text())

    # 2. the real starting state on the VM: three old collector lines plus the
    #    push sender, all in kpulse's crontab
    store.write_text(
        "0 7 1,16 * *  cd /home/bgkaranja/kenya-pulse && /usr/bin/python3 kenya_pulse.py >> run.log 2>&1\n"
        "0 7 * * 6     cd /home/bgkaranja/kenya-pulse && /usr/bin/python3 kenya_pulse.py --fast >> run.log 2>&1\n"
        "0 4 1 1 *     cd /home/bgkaranja/kenya-pulse && /usr/bin/python3 kenya_pulse.py --compact >> run.log 2>&1\n"
        "*/5 * * * * cd /home/bgkaranja/kenya-pulse && .venv-push/bin/python push_server.py --send-due >> push.log 2>&1\n")
    for _ in range(3):
        r = run()
        assert r.returncode == 0, r.stderr
    out = store.read_text()
    lines = [l for l in out.splitlines() if l.strip()]
    ok("running it three times leaves three collector entries, not nine",
       out.count("kenya_pulse.py") == 3, str(out.count("kenya_pulse.py")))
    ok("the old twice-monthly line is gone", "1,16" not in out, out)
    ok("the push sender survives untouched", out.count("send-due") == 1)
    ok("it writes to kpulse's crontab, not the caller's",
       "crontab -u kpulse" in inner, inner[:80])

    # 3. everything the existing lines depend on has to survive
    coll = [l for l in lines if "kenya_pulse.py" in l]
    ok("every line still sources the environment file",
       all("kenya-pulse.env" in l for l in coll), str(coll[:1]))
    ok("every line still uses the system python that has the packages",
       all("/usr/bin/python3" in l for l in coll), str(coll[:1]))
    ok("no line invents a virtualenv the box does not have",
       not any(".venv/bin" in l for l in coll))
    ok("every line still logs where the old ones logged",
       all("run.log" in l for l in coll), str(coll[:1]))
    ok("paths are absolute, because kpulse's home is not bgkaranja's",
       not any(" ~/" in l for l in coll), str([l for l in coll if " ~/" in l]))

    # 4. the entries themselves
    fields = [l.split()[:5] for l in lines if "kenya_pulse.py" in l]
    ok("each entry has five schedule fields",
       all(len(f) == 5 for f in fields), str(fields))
    ok("the fast pass now runs every day, not weekly",
       any(f[2:] == ["*", "*", "*"] for f in fields), str(fields))
    ok("the full sweep now runs weekly, not twice a month",
       any(f[2] == "*" and f[4] in list("0123456") for f in fields), str(fields))
    ok("nothing runs more often than daily",
       all("/" not in f[0] and "/" not in f[1] for f in fields), str(fields))
    ok("compact runs monthly, not yearly",
       any(f[3] == "*" and f[2] == "1" for f in fields), str(fields))

print("\n── A LEADING INDICATOR READS ITS OWN DIRECTION, NOT A FORECAST")


def _sig(id_, value, unit, delta=None, hist=None, state="steady"):
    # score() always sets state on a real signal; this stands in for that.
    return {"id": id_, "label": id_, "value": value, "unit": unit, "delta": delta,
            "hist": hist if hist is not None else [value], "state": state}


rising = kp.build_leading([_sig("brent", 82.0, "$/bbl", hist=[74.0, 76.0, 79.0, 82.0])])
ok("three rising steps becomes an up streak of three",
   rising[0]["dir"] == 1 and rising[0]["streak"] == 3 and rising[0]["state"] != "waiting",
   rising[0])

falling = kp.build_leading([_sig("fed_funds", 3.50, "%", hist=[4.0, 3.75, 3.60, 3.50])])
ok("falling steps become a down streak the same way",
   falling[0]["dir"] == -1 and falling[0]["streak"] == 3, falling[0])

thin_hist = kp.build_leading([_sig("pmi", 51.8, "", hist=[50.8, 51.8])])
ok("fewer than three distinct levels waits, same as the chain does on a fresh install",
   thin_hist[0]["state"] == "waiting" and thin_hist[0]["dir"] == 0, thin_hist[0])

reversed_ = kp.build_leading([_sig("kes_usd", 129.0, "", hist=[128.0, 129.5, 129.0])])
ok("a reversal breaks the streak at one, not a false three",
   reversed_[0]["dir"] == -1 and reversed_[0]["streak"] == 1, reversed_[0])

missing = kp.build_leading([_sig("cbr", 8.75, "%")])
ok("a leading indicator this run never fetched is skipped, not crashed on",
   missing == [], missing)

passthrough = kp.build_leading([{"id": "pmi", "label": "x", "value": 51.8, "unit": "",
                                 "state": "good", "hist": [49.6, 50.8, 51.8]}])
ok("favourability is read from the state score() already computed, not recomputed here",
   passthrough[0]["state"] == "good", passthrough[0])

ok("every pair in LEADING points at real REGISTER ids on both ends",
   all(lid in kp.REGISTER and tid in kp.REGISTER for lid, _, tid, *_ in kp.LEADING),
   [(lid, tid) for lid, _, tid, *_ in kp.LEADING
    if lid not in kp.REGISTER or tid not in kp.REGISTER])

print("\n── THE TELEGRAM ALERT SAYS SOMETHING, NOT JUST SOMETHING HAPPENED")


sig_rich = [
    _sig("cbr", 8.75, "%", 0.0), _sig("kesonia", 8.7507, "%", 0.0043),
    _sig("tbill", 8.7687, "%", 0.02), _sig("inflation", 6.6, "%", 0.2),
    _sig("lending", 14.39, "%", 0.0), _sig("deposit", 6.93, "%", 0.01),
    _sig("npl", 14.6, "%", 0.0), _sig("kes_usd", 129.43, "", 0.05),
    _sig("nasi", 248.98, "", -2.05), _sig("debt_gdp", 69.9, "%", 0.0),
    _sig("fed_funds", 3.63, "%", 0.0), _sig("us10y", 4.78, "%", 0.01),
]
ladder_rich = [
    {"id": "infra", "label": "Infrastructure bond", "gross": 12.80, "real": 5.47, "stale": False},
    {"id": "bond10", "label": "10-year bond", "gross": 13.45, "real": 5.21, "stale": False},
    {"id": "mmf_top", "label": "Top-quartile MMF", "gross": 12.10, "real": 2.49, "stale": True},
    {"id": "tbill", "label": "91-day bill", "gross": 8.77, "real": 0.3, "stale": False},
    {"id": "cash", "label": "Cash", "gross": 0, "real": -6.60, "stale": False},
]
# 7 of these beat inflation, matching the count asserted below.
ladder_rich += [{"label": f"instrument {n}", "gross": 9.0, "real": 0.4, "stale": False}
                for n in range(4)]
ladder_rich += [{"label": f"loser {n}", "gross": 4.0, "real": -1.0, "stale": False}
                for n in range(1)]
breaks_rich = [
    {"name": "Bank margin over policy", "value": 5.64, "unit": "pp",
     "normalLo": 3.5, "normalHi": 5.5, "state": "high",
     "reading": "Banks are holding spreads wide while policy eases. Transmission "
                "is incomplete, so more of the cut has yet to reach borrowers."},
]
chain_rich = [
    {"id": "cbr", "label": "Policy rate", "lagMonths": 0, "why": "The MPC decides",
     "status": "moved", "readings": 10},
    {"id": "lending", "label": "Lending rate", "lagMonths": 5,
     "why": "Banks reprice slowly and downward last", "status": "still", "readings": 10},
    {"id": "gdp", "label": "GDP growth", "lagMonths": 11,
     "why": "Activity follows the cost of borrowing, at a long remove",
     "status": "still", "readings": 10},
]

leading_rich = [
    {"id": "brent", "label": "Brent crude", "value": 74.2, "unit": "$/bbl",
     "target": "inflation", "targetLabel": "Headline inflation", "lag": "4 to 8 weeks",
     "why": "Landed fuel cost sets pump prices", "state": "stress", "dir": 1, "streak": 2},
    {"id": "fed_funds", "label": "US Fed funds", "value": 3.63, "unit": "%",
     "target": "kes_usd", "targetLabel": "KES/USD", "lag": "4 to 6 weeks",
     "why": "Tighter dollar policy pulls capital out of frontier markets",
     "state": "steady", "dir": 0, "streak": 0},
]

out = kp.briefing(sig_rich, ladder_rich, breaks_rich, chain_rich, leading_rich, "2026-09-09")
ok("a rising reading gets an up arrow", "8.7507% ▲" in out, out)
ok("an unchanged reading gets no arrow at all",
   "8.75% ▲" not in out and "8.75% ▼" not in out, out)
ok("a falling reading gets a down arrow", "248.98 ▼" in out, out)
ok("the beat-inflation count is stated once", "8/10 beat CPI" in out, out)
ok("a break out of range carries its own short alert sentence, not the app's",
   "lending hasn't followed the cut" in out, out)
ok("named by value, not by the app's percentile range or long prose",
   "Bank margin 5.64pp" in out
   and "holding spreads wide while policy eases" not in out
   and "norm 3.5" not in out, out)
ok("a break being out of range takes priority over the chain's own lagging link",
   "gdp growth" not in out.lower(), out)
ok("the leading signal names the mover, the direction and the target, in the app's short form",
   "Brent crude up 3" in out and "inflation in 4-8wks" in out, out)
ok("a steady signal is not the one picked, even if it sits earlier in the list",
   "us fed funds" not in out.lower(), out)
ok("the ladder's own id picks the short name, not a guess from the label",
   "10yr +5.21%" in out and "Infra +5.47%" in out, out)
words = len(out.split())
ok("at least half the words of the version this replaced (128 on this fixture, "
   "114 on a typical day)", words <= 64, f"{words} words")

# str.capitalize() on "market cap/GDP" gives "Market cap/gdp" - it lowercases
# the whole rest of the string, acronym included. Caught in review, not by
# this fixture (its own lead break never named an acronym).
mktcap_break = [
    {"name": "Market cap to GDP", "value": 32.1, "unit": "%",
     "normalLo": 15.0, "normalHi": 30.0, "state": "high",
     "reading": "The market is large against the economy behind it."},
]
out_mktcap = kp.briefing(sig_rich, ladder_rich, mktcap_break, chain_rich, leading_rich, "2026-09-09")
ok("a short label with an acronym keeps its capitals",
   "Market cap/GDP" in out_mktcap, out_mktcap)

no_break = kp.briefing(sig_rich, ladder_rich, [], chain_rich, leading_rich, "2026-09-09")
ok("no break out of range falls back to the chain's own lagging link",
   "lending rate hasn't passed the policy move through" in no_break.lower(), no_break)
ok("and carries its own lag, read from CHAIN, not invented",
   "~5mo typical lag" in no_break, no_break)
ok("gdp growth is not named - one link is the point of the line, not two",
   "gdp growth" not in no_break.lower(), no_break)

waiting_only = kp.briefing(
    sig_rich, [], [],
    [{"id": "cbr", "label": "Policy rate", "lagMonths": 0, "why": "The MPC decides",
      "status": "waiting", "readings": 1}],
    [], "2026-09-09")
ok("a chain with nothing moved and nothing still just says how many readings it needs",
   "needs 2 more readings to show movement" in waiting_only, waiting_only)

thin = kp.briefing([_sig("cbr", 8.75, "%", None)], [], [], [], [], "2026-01-01")
ok("a bare first run - no history, no ladder, no breaks - does not crash",
   "KENYA PULSE" in thin, thin)
ok("and shows no arrow when there is nothing yet to compare against",
   "▲" not in thin and "▼" not in thin, thin)
ok("no leading indicators means no Building line, not an empty one",
   "\U0001F4C8" not in thin, thin)

ok("a hand-typed sheet problem cannot break the alert's HTML",
   kp._esc("<script>&x</script>") == "&lt;script&gt;&amp;x&lt;/script&gt;",
   kp._esc("<script>&x</script>"))


class _FakeResp:
    def __init__(self, code):
        self.status_code = code


kp.DRY, kp.TG_TOKEN, kp.TG_CHAT = False, "t", "c"

sent = []
kp.requests.post = lambda url, json=None, timeout=None: (sent.append(json), _FakeResp(200))[1]
kp.notify("<b>hi</b>")
ok("a normal send posts once, in HTML parse mode",
   len(sent) == 1 and sent[0]["parse_mode"] == "HTML", sent)

sent.clear()
codes = iter([400, 200])
kp.requests.post = lambda url, json=None, timeout=None: (sent.append(json), _FakeResp(next(codes)))[1]
kp.notify("<b>hi</b> <script>")
ok("a send Telegram rejects retries once, in plain text with the tags stripped",
   len(sent) == 2 and "parse_mode" not in sent[1] and "<b>" not in sent[1]["text"], sent)

kp.DRY = True

kp.DRY = False
kp.requests.post = lambda *a, **k: _FakeResp(502)
ok("a send Telegram did not take is reported as not sent", kp.notify("x") is False)
kp.DRY = True

print("\n── A TYPED STAND-IN FOR A BLOCKED SOURCE KEEPS ITS REAL AGE")
# CBK's firewall refuses the VM, so KESONIA and the 91-day bill can be typed.
# Left in the ordinary typed lane they would count as seen today on every run
# and could never go stale, silencing the alert for good.
def _ago(n):
    return (kp.datetime.now(kp.timezone.utc).date() - _td(days=n)).isoformat()

def _standin(asof, seen, live=None, value=8.7515):
    vals = {"kesonia": value, "npl": 13.9}
    dates = {"npl": "2026-09-30"}
    if asof is not None:
        dates["kesonia"] = asof
    standins = kp.take_standins(vals, dates)
    values, prov = ({"kesonia": live}, {"kesonia": "cbk"}) if live else ({}, {})
    state = {"lastGood": {"kesonia": 8.7507}, "seenAt": {"kesonia": seen}}
    carried = kp.carry_forward(values, prov, state, standins)
    row = next((c for c in carried if c["id"] == "kesonia"), None)
    return values, prov, state, row, vals, dates

values, prov, state, row, vals, dates = _standin(_ago(1), _ago(20))
ok("a newer typed figure replaces an older carried one",
   values["kesonia"] == 8.7515 and prov["kesonia"] == "manual", str(values))
ok("and clears the stale flag", row["stale"] is False and row["ageDays"] == 1, str(row))
ok("it is aged from its published date, not from today",
   state["seenAt"]["kesonia"] == _ago(1), str(state))
ok("stand-ins leave the ordinary typed lane, which keeps everything else",
   vals == {"npl": 13.9} and dates == {"npl": "2026-09-30"}, str(vals))
values, prov, state, row, *_ = _standin(_ago(9), _ago(20))
ok("a typed figure past the cadence still raises the alert",
   row["stale"] is True and row["ageDays"] == 9, str(row))
values, prov, state, row, *_ = _standin(_ago(9), _ago(2))
ok("an older typed figure never replaces a newer live reading",
   values["kesonia"] == 8.7507 and prov["kesonia"] == "carried", str(values))
values, prov, state, row, *_ = _standin(_ago(1), _ago(20), live=8.76)
ok("a live reading always wins", values["kesonia"] == 8.76 and row is None, str(values))
for bad in (None, "yesterday", _ago(-3)):
    values, prov, state, row, *_ = _standin(bad, _ago(20))
    ok(f"a stand-in dated {bad!r} is refused, and the alert stays",
       values["kesonia"] == 8.7507 and row["stale"] is True, str(row))

print("\n── CBK'S FIGURES HAVE A SECOND PUBLISHER")
# Sentences copied from the live pages on 2026-12-24.
from datetime import date as _date
_real_now = kp.datetime

class _At(kp.datetime):
    """The clock, stopped: these sentences belong to fixed dates."""
    at = (2026, 12, 24)
    @classmethod
    def now(cls, tz=None):
        return cls(*cls.at, 12, tzinfo=tz)

kp.datetime = _At
for key, desc, want in (
    ("cbr", "The benchmark interest rate in Kenya was last recorded at 8.75 percent.", (8.75, None)),
    ("kesonia", "Interbank Rate in Kenya remained unchanged at 8.75 percent on Tuesday December 22.", (8.75, "2026-12-22")),
    ("inflation", "Inflation Rate in Kenya increased to 7.60 percent in November from 7.30 percent in October of 2026.", (7.6, "2026-11-30")),
    ("lending", "Bank Lending Rate in Kenya decreased to 14.37 percent in October from 14.40 percent in September of 2026.", (14.37, "2026-10-31"))):
    got = kp.parse_te_rate(key, desc)
    ok(f"{key} reads with its own date", got == want, got)
_At.at = (2027, 2, 3)
got = kp.parse_te_rate("inflation", "Inflation Rate in Kenya increased to 7.80 percent in January from 7.60 percent in December of 2026.")
ok("a January figure is dated this January, not last", got == (7.8, "2027-01-31"), got)
_At.at = (2027, 1, 4)
got = kp.parse_te_rate("kesonia", "Interbank Rate in Kenya fell to 8.74 percent on Thursday December 31.")
ok("a December day read in January is last year's", got == (8.74, "2026-12-31"), got)
for bad in ("Get Free Economic Indicators Charts", "Interbank Rate in Kenya fell to 874 percent on Thursday December 31."):
    try:
        kp.parse_te_rate("kesonia", bad); ok("an unreadable page raises", False, bad)
    except RuntimeError:
        ok(f"refused: {bad[:44]}", True)
_At.at = (2026, 12, 24)

BILLS = {
 "paired": ("The yields on the government papers showed a mixed performance, with the yield on the 364-day paper increasing by 0.3 bps to 8.99% from 8.98% recorded the previous week. The yields on the 182-day and 91-day papers decreased by 0.1 bps and 0.03 bps respectively to remain unchanged at 8.81% and 8.75% respectively recorded the previous week. T he chart below shows the yield growth rate for the 91-day paper from 9.99%",
            {"tbill": 8.75, "tbill182": 8.81, "tbill364": 8.99}),
 "each":   ("The yields on the government papers showed a mixed performance, with the yield on the 91-day paper increasing by 0.2 bps to remain relatively unchanged from 8.75% recorded the previous week. The yields on the 182-day paper decreased the most by 1.0 bps to 8.81% from 8.82% recorded the previous week, while the yields on the 364-day paper decreased by 0.2 bps to 8.98% from 8.99% recorded the previous week; Additionally",
            {"tbill": 8.75, "tbill182": 8.81, "tbill364": 8.98}),
}
for name, (text, want) in BILLS.items():
    ok(f"the three yields, {name} wording", kp.parse_cytonn_bills(text) == want, kp.parse_cytonn_bills(text))
ok("a move in % points is not read as the yield",
   kp.parse_cytonn_bills(BILLS["each"][0].replace("0.2 bps to 8.98%", "0.2% points to 8.98%")) == BILLS["each"][1])
ok("two of three is none: a wrong pairing must not reach the ladder",
   kp.parse_cytonn_bills(BILLS["each"][0].split(", while")[0]) == {})

latest = ("The yields on the government papers showed a mixed performance, with the yield on the 364-day paper increasing by 1.2 bps to 9.0% from 8.99% recorded the previous week, while the 91-day paper increased marginally by 0.03 to remain relatively unchanged at 8.7% recorded the previous week. The yields on the 182-day decreased marginally by 0.3 bps to remain relatively unchanged at 8.8% recorded the previous week; During")
ok("the loosest wording seen so far still reads", kp.parse_cytonn_bills(latest) == {"tbill": 8.7, "tbill182": 8.8, "tbill364": 9.0}, kp.parse_cytonn_bills(latest))
kept = {"tbill": [8.75, "2026-12-10"], "npl": [14.5, "2026-08-31"]}
kp.keep_readings(kept, {"tbill": (kp.Rounded(8.7), "2026-12-17"), "npl": (13.8, "2026-11-30")})
ok("a rounded repeat keeps the finer yield and takes the new date", kept["tbill"] == [8.75, "2026-12-17"], kept)
ok("anything else is simply the newer reading", kept["npl"] == [13.8, "2026-11-30"], kept)
kp.keep_readings(kept, {"tbill": (9.2, "2026-12-24"), "npl": (14.5, "2026-08-31")})
ok("a real move gets through, an older reading does not", kept["tbill"][0] == 9.2 and kept["npl"][0] == 13.8, kept)
got = kp.parse_cytonn("industry-wide ratio gross NPLs to gross loans declined to 13.8% in November 2026, down from 14.5%", _date(2026, 12, 20))
ok("bad loans read in either wording", got == {"npl": (13.8, "2026-11-30")}, got)

FUNDS = " ".join(f"{i} Fund{chr(64+i)} Money Market Fund {11.2 - i/10:.1f}%" for i in range(1, 13))
REPORT = (BILLS["paired"][0] + " The ratio of gross non-performing loans (NPLs) to gross loans stood at 13.8% in November 2026, down from 14.5% in August 2026. "
          "An ever-present current account deficit which widened to 3.4% of GDP in the 12 months to October2026 compared to 2.3% of GDP. "
          "Money Market Fund Yield for Fund Managers as published on 11 th December 2026 Rank Fund Manager Effective Annual Rate " + FUNDS)
got = kp.parse_cytonn(REPORT, _date(2026, 12, 20))
ok("bills are dated to the Thursday auction before the report", got["tbill"] == (8.75, "2026-12-17"), got.get("tbill"))
ok("bad loans carry the month they describe", got["npl"] == (13.8, "2026-11-30"), got.get("npl"))
ok("the current account deficit is negative", got["cab"] == (-3.4, "2026-10-31"), got.get("cab"))
ok("the fund table gives its top quartile and its mean, on its own date",
   got["mmf_top"] == (11.0, "2026-12-11") and got["mmf_avg"][0] == 10.55, (got.get("mmf_top"), got.get("mmf_avg")))
ok("nothing is invented from an unrelated page", kp.parse_cytonn("Real estate in Nairobi rose 9.1% in 2026.", _date(2026, 12, 20)) == {})

ok("another publisher's kept reading never hides a dead network",
   kp.source_health({"cbk": {}, "cytonn": {"npl": 13.8, "_cached": True}})[0] == [])
bs = {"cbk": {"inflation": 7.63}, "te": {"inflation": 7.6}, "_te_dates": {"inflation": "2026-01-31"}, "manual": {}}
ok("a losing source does not date the winner", "inflation" not in kp.freshness(bs, {}))
bs = {"cytonn": {"npl": 13.8, "tbill": 8.75}, "_cytonn_dates": {"npl": "2026-06-30", "tbill": "2026-12-17"}}
fr = kp.freshness(bs, {})
ok("a kept reading past its cycle is reported overdue", kp.overdue_ids({"npl": "cytonn", "tbill": "cytonn"}, fr) == ["npl"], fr)
def kp_state(**k):
    return {"lastGood": {}, "seenAt": {}, "asOf": {}, "alerted": {}, "teSince": {}, **k}


mv, md = {"cab": -3.4, "debt_gdp": 68.5}, {"cab": "2026-10-31", "debt_gdp": "2026-05-01"}
kp.settle_typed({}, mv, md, kp_state())
ok("an overdue typed figure gives way to the automatic one, and takes its date with it",
   mv == {"cab": -3.4} and md == {"cab": "2026-10-31"}, (mv, md))

# From the red-team run of 2026-12-24. Each of these published a wrong figure, hid an old one, or crashed.
Y = "The yields on the government papers were mixed, with the yield on the 364-day paper {a}, while the yields on the 182-day and 91-day papers {b}; During"
two = "decreased marginally to 8.81% and 8.75% respectively"
for a, want in (("increasing by 25.0 bps from 8.75% to 9.00%", 9.0), ("rising to 9% from 8.99%", 9.0),
                ("increasing by 0.25% to 9.25%", 9.25)):
    got = kp.parse_cytonn_bills(Y.format(a=a, b=two))
    ok(f"'{a}' reads as {want}", got == {"tbill364": want, "tbill182": 8.81, "tbill": 8.75}, got)
got = kp.parse_cytonn_bills(Y.format(a="to 9.00%", b="moved to 8.81% from 8.86% and to 8.75% from 8.81% respectively"))
ok("a pairing it cannot be sure of gives nothing", got == {}, got)
kept = {"tbill": [8.75, "2026-12-10"]}
kp.keep_readings(kept, {"tbill": (8.8, "2026-12-17")})
ok("8.80% printed in full is a move, not a rounding", kept["tbill"][0] == 8.8, kept)
kp.keep_readings(kept, {"tbill": (0.25, "2026-12-24")})
ok("a yield that leaps is not believed", kept["tbill"] == [8.8, "2026-12-17"], kept)
got = kp.parse_cytonn(REPORT.replace("5 FundE Money Market Fund 10.7%", "5 FundE Money Market Fund n/a"), _date(2026, 12, 20))
ok("a fund table with a missing row gives no average", "mmf_avg" not in got, got.get("mmf_avg"))
got = kp.parse_cytonn("(NPLs) to gross loans rose from 13.8% in November 2026 to 14.4% in January 2027", _date(2027, 2, 14))
ok("the level bad loans moved from is not taken", got == {}, got)

bs = {"cytonn": {"tbill": 8.75, "tbill182": 8.81}, "_cytonn_dates": {"tbill": "2026-12-10", "tbill182": "2026-12-10"}, "te": {}}
mv = {"tbill": 9.1, "tbill182": 9.2}
sd = kp.settle_typed(bs, mv, {"tbill": 20261217, "tbill182": "2026-12-17"}, kp_state())
bs["manual"] = mv
ok("and is the one published", kp.reconcile(bs)[0] == {"tbill": 9.1, "tbill182": 9.2}, bs)
ok("a newer typed figure beats an older published one, for every key alike", bs["cytonn"] == {} and sd == {}, (bs, sd))
bs = {"cytonn": {"cab": -3.4}, "_cytonn_dates": {"cab": "2026-10-31"}}
kp.settle_typed(bs, {"cab": -9.9}, {"cab": "2027-12-17"}, kp_state())
ok("a mistyped future date does not push out a real figure", bs["cytonn"] == {"cab": -3.4}, bs)
bs = {"sbills": {"tbill182": 8.10, "_asof": "2026-11-05"}, "cytonn": {"tbill182": 8.81}, "_cytonn_dates": {"tbill182": "2026-12-17"}}
kp.settle_typed(bs, {}, {}, kp_state())
ok("an old Serrari auction does not outrank a newer one", kp.reconcile(bs)[0]["tbill182"] == 8.81, bs)

_At.at = (2027, 2, 20)
sts = {"lastGood": {}, "seenAt": {}}
kp.carry_forward({"lending": 14.37}, {}, sts, {}, {"lending": {"asOf": "2026-10-31"}})
_At.at = (2027, 2, 21)
row = next(c for c in kp.carry_forward({}, {}, sts) if c["id"] == "lending")
ok("a figure keeps its published age when its source goes quiet", row["stale"] and row["ageDays"] == 113, row)
_At.at = (2026, 12, 24)
v, pr = {}, {}
sts = {"lastGood": {"inflation": 7.6}, "seenAt": {"inflation": "2026-12-20"}, "asOf": {"inflation": "2026-11-30"}}
kp.carry_forward(v, pr, sts, {"inflation": (7.4, "2026-12-15")})
ok("a typed figure is compared by when it was published, not when the other was fetched", v["inflation"] == 7.4, v)

# Second red-team run, on the fixes themselves.
bs = {"sbills": {"tbill182": 8.10, "_asof": "2026-11-05"}, "cytonn": {"tbill182": 8.81}, "_cytonn_dates": {"tbill182": "2026-12-17"}}
mv, md = {"tbill182": 8.81}, {"tbill182": "2026-12-17"}
kp.settle_typed(bs, mv, md, kp_state()); bs["manual"] = mv
ok("typing a bill does not bring an old Serrari auction back", kp.reconcile(bs)[0]["tbill182"] == 8.81, bs)

bs = {"te": {"lending": 14.37}, "_te_dates": {"lending": "2026-10-31"}}
mv, md = {"lending": 14.37}, {"lending": "2026-10-31"}
left = kp.settle_typed(bs, mv, md, kp_state()); bs["manual"] = mv
v, pr, _ = kp.reconcile(bs)
kp.carry_forward(v, pr, kp_state(lastGood={"lending": 14.6}, seenAt={"lending": "2026-12-02"}), left)
ok("a source and a typed figure that agree are not both thrown away", v["lending"] == 14.37 and pr["lending"] == "manual", (v, pr))

stt = kp_state()
def _rate(te, typed=None, when=None):
    b = {"te": {"cbr": te}, "_te_dates": {}}
    m = {"cbr": typed} if typed else {}
    kp.settle_typed(b, m, {"cbr": when} if typed else {}, stt); b["manual"] = m
    return kp.reconcile(b)[0]["cbr"]
_rate(8.75); _At.at = (2027, 2, 10)
got = (_rate(8.75, 8.25, "2027-02-09"), _rate(8.75, 8.25, "2026-12-01"))
_At.at = (2027, 2, 12)
got += (_rate(8.0, 8.25, "2027-02-09"),)
ok("a policy rate typed after a decision wins until the undated source moves", got == (8.25, 8.75, 8.0), got)
_At.at = (2026, 12, 24)

def _hold(src, d, was="te"):
    v, pr = {"pmi": 49.0}, {"pmi": src}
    st = kp_state(lastGood={"pmi": 52.5}, seenAt={"pmi": "2026-12-23"}, asOf={"pmi": "2026-11-30"}, **{"from": {"pmi": was}})
    kp.carry_forward(v, pr, st, {}, {"pmi": {"asOf": d}})
    return v["pmi"], pr["pmi"], st["asOf"]["pmi"]
ok("a day without the best source does not bring back an older figure",
   _hold("manual", "2026-08-31") == (52.5, "carried", "2026-11-30"), _hold("manual", "2026-08-31"))
ok("a newer one replaces it", _hold("manual", "2026-12-15")[0] == 49.0)
ok("a typed date can be corrected", _hold("manual", "2026-08-31", "manual")[0] == 49.0)
fr = kp.freshness({"sbills": {"tbill": 8.6, "tbill364": 8.9, "_asof": "2026-11-12"}}, {})
ok("a six-week-old auction is late for every bill", fr["tbill"]["stale"] and fr["tbill364"]["stale"], fr)

kept, doubts = {"tbill": [8.75, "2026-12-10"]}, {}
kp.keep_readings(kept, {"tbill": (11.5, "2026-12-17")}, doubts); one = kept["tbill"][0]
kp.keep_readings(kept, {"tbill": (11.5, "2026-12-17")}, doubts); same = kept["tbill"][0]
kp.keep_readings(kept, {"tbill": (11.7, "2026-12-24")}, doubts)
ok("a real leap is believed once a second report agrees", (one, same, kept["tbill"][0]) == (8.75, 8.75, 11.7), kept)

v, pr, fr = {"npl": 13.8}, {"npl": "cytonn"}, {"npl": {"asOf": "2026-11-30", "stale": True}}
kp.apply_fallbacks(v, pr, fr, {"fb_npl": {2024: 17.1}})
ok("an annual figure never replaces a newer one, however late", v["npl"] == 13.8 and fr["npl"]["stale"], v)
v = {}
kp.apply_fallbacks(v, {}, {}, {"fb_npl": {2024: 17.1}})
ok("and still fills a gap", v["npl"] == 17.1, v)

fr = kp.freshness({"manual": {"tbill": 8.75}}, {"tbill": "2026-12-17"})
ok("a typed bill keeps its own date", fr["tbill"]["asOf"] == "2026-12-17", fr.get("tbill"))
fr = kp.freshness({"sbills": {"tbill": 8.81}}, {"tbill": "2026-06-11"})
ok("an undated rate does not borrow a typed figure's date", "tbill" not in fr, fr.get("tbill"))
got = kp.parse_cytonn_bills(Y.format(a="which had fallen to 8.70% a week earlier, increasing to 8.75%", b=two))
ok("a clause that tells an older story is refused", got == {}, got)

import json as _j, os as _os, tempfile as _t
with _t.TemporaryDirectory() as _d:
    keep_state, kp.STATE = kp.STATE, _os.path.join(_d, "s.json")
    for junk in ("{}", "[]", "null", '{"lastGood": null, "asOf": null, "alerted": null}'):
        open(kp.STATE, "w").write(junk)
        stx = kp.load_state()
        kp.carry_forward({"lending": 14.0}, {}, stx, {}, {}); kp.new_or_weekly(stx, "x", ["a"], False)
        ok(f"a damaged state file never stops a run: {junk[:24]}", stx["lastGood"] == {"lending": 14.0})
    kp.STATE = keep_state
with _t.TemporaryDirectory() as _d:
    kp.CYTONN = _os.path.join(_d, "c.json")
    for junk in ("[]", "{", '{"readings": 5}', '{"url": null, "readings": {"npl": 3, "cab": [1, null], "tbill": [8.75, "2026-12-10"], "tbill182": [NaN, "2026-12-10"], "tbill364": [881, "2026-12-10"]}}'):
        open(kp.CYTONN, "w").write(junk)
        ok(f"a damaged cache never stops a run: {junk[:20]}", isinstance(kp.load_cytonn()["readings"], dict))
    ok("and the sound part of it is kept", kp.load_cytonn()["readings"] == {"tbill": [8.75, "2026-12-10"]})
st8 = kp_state()
ok("a standing problem speaks once, then weekly",
   [kp.new_or_weekly(st8, "x", ids, wk) for ids, wk in ((["a"], False), (["a"], False), (["a", "b"], False), (["a"], True), ([], True), (["a"], False))]
   == [True, False, True, True, False, False])
_At.at = (2027, 1, 2)
ok("and one that returns after a week speaks again", kp.new_or_weekly(st8, "x", ["a"], False))
kp.datetime = _real_now

print("\n── A MONDAY DOUBLE-RUN DOES NOT DOUBLE-SEND")
dedup_state = {}
ok("the first send of the day goes out",
   kp.already_sent_today("same alert text", dedup_state, "2026-12-21") is False)
ok("and is remembered for that date",
   dedup_state.get("lastNotify", {}).get("date") == "2026-12-21")
ok("a second run the same day with identical text (e.g. --fast at 15:20, "
   "then the Monday full run at 15:40, same stale-rate alert both times) "
   "is recognised as already sent",
   kp.already_sent_today("same alert text", dedup_state, "2026-12-21") is True)
ok("but different text the same day - a value actually changed between "
   "the two passes - still notifies",
   kp.already_sent_today("different alert text", dedup_state, "2026-12-21") is False)
ok("and the same text the next day notifies again",
   kp.already_sent_today("same alert text", dedup_state, "2026-12-22") is False)

print("\n── THE WATCHDOG STILL GUARDS SILENCE")
state = {}
ok("a first run records the shape", kp.watchdog({"a": 1}, state) is None)
ok("and remembers when it last changed", "lastChange" in state)
ok("an unchanged run on the same day is not an alarm",
   kp.watchdog({"a": 1}, state) is None)

print("\n── INFRA IS A FULL REGISTER MEMBER")
ok("infra is in REGISTER, not just the other per-indicator dicts",
   "infra" in kp.REGISTER, list(kp.REGISTER))

infra_values = {"inflation": 6.49, "infra": None}
infra_prov = {}
infra_state = {"lastGood": {"infra": 12.8}, "seenAt": {"infra": "2026-08-01"}}
infra_carried = kp.carry_forward(infra_values, infra_prov, infra_state)
ok("a failed src_serrari_bonds() run carries infra forward like every other rung",
   infra_values.get("infra") == 12.8 and infra_prov.get("infra") == "carried",
   (infra_values.get("infra"), infra_prov.get("infra")))
ok("the carried infra reading is reported back so --sources/score() can flag it",
   any(c["id"] == "infra" for c in infra_carried), infra_carried)

infra_signals = kp.score({"infra": 12.8}, {"infra": "carried"}, [], infra_carried)
infra_sig = next((s for s in infra_signals if s["id"] == "infra"), None)
ok("infra now appears as a signal (z-score/sparkline-eligible), not silently dropped",
   infra_sig is not None and infra_sig["group"] == "Policy", infra_signals)

print("\n── get() ONLY SWAPS HEADER PROFILE ON A 403")
_sleep_calls = []
kp.time.sleep = lambda s: _sleep_calls.append(s)

calls = []
responses = iter([_FakeResp(403), _FakeResp(200)])
kp.requests.get = lambda url, headers=None, timeout=None: (calls.append(headers), next(responses))[1]
got_403 = kp.get("https://x", tries=3)
ok("a 403 gets one retry with the other header profile, and that retry succeeds",
   got_403.status_code == 200 and len(calls) == 2 and calls[0] != calls[1], calls)

calls.clear()
kp.requests.get = lambda url, headers=None, timeout=None: (calls.append(headers), _FakeResp(500))[1]
try:
    kp.get("https://x", tries=2)
    ok("a 500 across every try raises", False)
except RuntimeError as e:
    ok("a 500 is not a 403, so it never swaps profile - same headers both tries",
       len(calls) == 2 and calls[0] == calls[1], calls)
    ok("the error names the last HTTP status seen", "500" in str(e), str(e))

calls.clear()
kp.requests.get = lambda url, headers=None, timeout=None: (calls.append(headers), (_ for _ in ()).throw(TimeoutError("timed out")))[1]
try:
    kp.get("https://x", tries=2)
    ok("an exception on every try raises", False)
except RuntimeError as e:
    ok("a timeout is not a 403 either - same headers both tries, no doubled cost",
       len(calls) == 2 and calls[0] == calls[1], calls)
    ok("the error names the exception that kept happening", "timed out" in str(e), str(e))

print("\n── THE ATOMIC WRITE IS WORLD-READABLE WHERE IT MUST BE")
import os
import tempfile
with tempfile.TemporaryDirectory() as d:
    pub = os.path.join(d, "data.json")
    kp._atomic_write_json(pub, {"a": 1})
    mode = os.stat(pub).st_mode & 0o777
    ok("data.json (default mode) is world-readable, or Caddy 403s every request",
       mode == 0o644, oct(mode))
    import json as _json
    ok("and the content survived the chmod", _json.load(open(pub)) == {"a": 1})

    priv = os.path.join(d, "state.json")
    kp._atomic_write_json(priv, {"b": 2}, mode=0o600)
    mode = os.stat(priv).st_mode & 0o777
    ok("state.json (explicit mode=0o600) stays owner-only",
       mode == 0o600, oct(mode))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
