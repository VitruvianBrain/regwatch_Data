"""Fault-injection tests for the robot: force each breakage, check it survives.
Run: python tests/test_faults.py"""
import json, os, sys, tempfile, shutil, datetime as dt
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import fetch as f
ORIG_GLOBAL = f.fetch_global
ORIG_WL = f.load_watchlist

IST = f.IST
TODAY = dt.datetime.now(IST)
checks = 0

def ok(cond, msg):
    global checks
    assert cond, "FAULT: " + msg
    checks += 1

def it(src, n, days_ago=0, url=None):
    d = f.iso(TODAY - dt.timedelta(days=days_ago, minutes=n))
    return f.item(src, "Announcement", f"{src} item {n}", url or f"https://example.com/{src}/{n}", d,
                  company=f"Co {n}", key=None)

def boom(*a, **k):
    raise RuntimeError("site down")

def setup(tmp, sebi=boom, nse=boom, bse=boom, lib=boom, glob=boom):
    f.DATA = tmp
    f.fetch_sebi_rss, f.fetch_nse, f.fetch_bse, f.fetch_sebi_library = sebi, nse, bse, lib
    f.fetch_global = glob

def read(tmp, name):
    return json.load(open(os.path.join(tmp, name), encoding="utf-8"))

def main():
    tmp = tempfile.mkdtemp()
    try:
        # 1. normal run
        good = [it("NSE", i) for i in range(5)] + [it("NSE", 9, days_ago=1)]
        setup(tmp, sebi=lambda: [it("SEBI", 1)], nse=lambda: good, bse=lambda: [it("BSE", 1)],
              lib=lambda: [f.item("SEBI", "Regulation", "SEBI (X) Regulations", "https://www.sebi.gov.in/x", None)])
        ok(f.run() == 0, "normal run should succeed")
        idx = read(tmp, "index.json")
        ok(sum(d["n"] for d in idx["days"]) == 8, "8 items expected")
        ok(len(idx["days"]) == 2, "items split into 2 day files")

        # 2. same data again -> no duplicates
        f.run()
        ok(sum(d["n"] for d in read(tmp, "index.json")["days"]) == 8, "re-run must not duplicate")

        lib_before = len(read(tmp, "sebi_library.json")["items"])
        # 3. every source down -> exit 1, old data kept, last_ok kept
        setup(tmp)
        ok(f.run() == 1, "all sources down must return 1")
        idx = read(tmp, "index.json")
        ok(sum(d["n"] for d in idx["days"]) == 8, "old data must survive a total outage")
        ok(idx["status"]["NSE"]["ok"] is False and idx["status"]["NSE"]["last_ok"], "status keeps last_ok")
        ok(len(read(tmp, "sebi_library.json")["items"]) == lib_before, "library kept when library fetch fails")
        ok(idx["status"]["SEBI library"]["ok"] is False, "library failure shown")

        # 4. corrupted files -> robot continues
        open(os.path.join(tmp, "index.json"), "w").write("{broken")
        day = sorted(os.listdir(os.path.join(tmp, "days")))[-1]
        open(os.path.join(tmp, "days", day), "w").write("[{half")
        setup(tmp, nse=lambda: good)
        ok(f.run() == 0, "robot must run with corrupted files")
        ok(isinstance(read(tmp, "index.json")["days"], list), "index rebuilt")
        ok(isinstance(read(tmp, "days/" + day), list), "broken day file rebuilt")

        # 5. unsafe links removed
        bad = f.item("NSE", "A", "x", "javascript:alert(1)", f.iso(TODAY))
        ok(bad["url"] == "", "javascript: url must be removed")
        ok(f.item("NSE", "A", "x", "data:text/html,1", None)["url"] == "", "data: url removed")

        # 6. old day files pruned, future dates ignored
        os.makedirs(os.path.join(tmp, "days"), exist_ok=True)
        keep = max(f.KEEP_DAYS, f.HISTORY_DAYS)
        old = (TODAY - dt.timedelta(days=keep + 3)).strftime("%Y-%m-%d")
        f.save_json(os.path.join(tmp, "days", old + ".json"), [it("NSE", 77, keep + 3)])
        mid = (TODAY - dt.timedelta(days=f.KEEP_DAYS + 3)).strftime("%Y-%m-%d")  # inside history: must stay, even with backfill off
        f.save_json(os.path.join(tmp, "days", mid + ".json"), [it("NSE", 78, f.KEEP_DAYS + 3)])
        f.BACKFILL_DAYS, saved_bf = 0, f.BACKFILL_DAYS
        fut = it("NSE", 88); fut["date"] = "2099-01-01T10:00+05:30"
        setup(tmp, nse=lambda: good + [fut])
        f.run()
        names = os.listdir(os.path.join(tmp, "days"))
        f.BACKFILL_DAYS = saved_bf
        ok(old + ".json" not in names, "day file older than the history window must be deleted")
        ok(mid + ".json" in names, "a run with backfill off must not delete history")
        ok("2099-01-01.json" not in names, "future-dated item must not create a file")

        # 7. undated item goes to today, no .tmp files left
        und = it("SEBI", 5); und["date"] = None; und["id"] = "undated1"
        setup(tmp, sebi=lambda: [und])
        f.run()
        today = TODAY.strftime("%Y-%m-%d")
        ok(any(x["id"] == "undated1" for x in read(tmp, f"days/{today}.json")), "undated -> today")
        ok(not [n for r, _, fs in os.walk(tmp) for n in fs if n.endswith(".tmp")], "no .tmp files left")

        # 8. a non-day file in days/ is ignored
        open(os.path.join(tmp, "days", "notes.txt"), "w").write("x")
        f.run()
        ok(all(len(d["d"]) == 10 for d in read(tmp, "index.json")["days"]), "stray file ignored")

        # 9. stable ids: same BSE NEWSID with changed title = same id
        a = f.parse_bse({"Table": [{"NEWSID": "n1", "HEADLINE": "A", "DT_TM": "2026-12-09T10:00:00"}]})[0]
        b = f.parse_bse({"Table": [{"NEWSID": "n1", "HEADLINE": "A (revised)", "DT_TM": "2026-12-09T10:00:01"}]})[0]
        ok(a["id"] == b["id"], "BSE id must come from NEWSID")

        # 10. odd shapes from sites do not crash parsers
        ok(f.parse_bse({}) == [] and f.parse_bse({"Table": None}) == [], "empty BSE json")
        ok(f.parse_nse([]) == [] and f.parse_nse({"data": []}) == [], "empty NSE json")
        ok(f.parse_sebi_listing("<html></html>", "Regulations") == [], "empty SEBI page")
        # 11. BSE vague headline -> subject from NEWSSUB
        v = f.parse_bse({"Table": [{"NEWSID": "v1", "HEADLINE": "as attached", "NEWSSUB": "Tata Steel Ltd - 500470 - Board Meeting Intimation for Results", "DT_TM": "2026-12-09T10:00:00"}]})[0]
        ok(v["title"] == "Board Meeting Intimation for Results", "BSE vague title not replaced: " + v["title"])
        g = f.parse_bse({"Table": [{"NEWSID": "v2", "HEADLINE": "Company has received an order worth Rs 500 crore from NHAI", "NEWSSUB": "X Ltd - 1 - Bagging of orders", "DT_TM": "2026-12-09T10:00:00"}]})[0]
        ok(g["title"].startswith("Company has received"), "good BSE headline must stay")

        # 12. watchlist alerts: match, cap, never crash, no token = no send
        sent = []
        class R:
            def raise_for_status(self): pass
        f.requests.post = lambda url, json=None, timeout=None: sent.append(json) or R()
        wl = os.path.join(tmp, "wl.txt"); open(wl, "w").write("# c\nhdfc bank\nTCS\n")
        f.load_watchlist = (lambda orig: (lambda path=None: orig(wl)))(f.load_watchlist)
        items = [f.item("NSE", "", "Outcome", "https://x/1", None, company="HDFC Bank Limited", symbol="HDFCBANK", key="a"),
                 f.item("BSE", "", "Result", "https://www.bseindia.com/xml-data/corpfiling/AttachLive/2.pdf", None, company="Tata Consultancy Services", symbol="TCS", key="b"),
                 f.item("NSE", "", "Other", "https://x/3", None, company="HDFC Life", symbol="HDFCLIFE", key="c")]
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        ok(f.send_alerts(items) == 0 and not sent, "no token must mean no alert")
        os.environ["TELEGRAM_BOT_TOKEN"] = "t"; os.environ["TELEGRAM_CHAT_ID"] = "1"
        ok(f.send_alerts(items) == 2, "should match HDFC Bank and TCS only (not HDFC Life)")
        ok("bseindia.com/xml-data" in sent[-1]["text"], "short link must be expanded in alert")
        many = [f.item("NSE", "", f"T{i}", f"https://x/{i}", None, company="TCS", symbol="TCS", key=f"k{i}") for i in range(40)]
        f.send_alerts(many); ok("and 25 more" in sent[-1]["text"], "alert must be capped at 15 lines")
        f.requests.post = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("telegram down"))
        setup(tmp, nse=lambda: [f.item("NSE", "", "New", "https://x/new", f.iso(TODAY), company="TCS", symbol="TCS", key="zz")])
        ok(f.run() == 0, "telegram failure must not stop the robot")
        os.environ.pop("TELEGRAM_BOT_TOKEN"); os.environ.pop("TELEGRAM_CHAT_ID")
        # 13. global regulators: parse SEC/FCA RSS, one feed down keeps the rest
        sec_xml = b"""<rss version="2.0"><channel><item><title>SEC Charges Advisor With Fraud</title><link>https://www.sec.gov/newsroom/press-releases/2026-105</link><description>The SEC today charged ...</description><pubDate>Tue, 08 Dec 2026 09:06:33 -0500</pubDate></item></channel></rss>"""
        r = f.parse_rss(sec_xml, "SEC", "Press Release")[0]
        ok(r["date"] == "2026-12-08T19:36+05:30" and r["url"].startswith("e:"), f"SEC parse wrong {r['date']} {r['url']}")
        fca_xml = b"""<rss version="2.0"><channel><item><title>Final Notice: X Ltd</title><link>https://www.fca.org.uk/publications/final-notices/x-ltd</link><description><p>Fine</p></description><pubDate>Wed, 09 Dec 2026 10:00:00 +0000</pubDate></item></channel></rss>"""
        r = f.parse_rss(fca_xml, "FCA", "Publication")[0]
        ok(r["kind"] == "Final Notice" and "<p>" not in r.get("extra", ""), "FCA kind/description wrong")
        class Resp:
            def __init__(s, c, code=200): s.content, s.code = c, code
            def raise_for_status(s):
                if s.code >= 400: raise RuntimeError(str(s.code))
        calls = []
        def fake_get(self, u, timeout=None):
            calls.append(u)
            return Resp(b"", 404) if u.endswith("/litigation-releases/rss") else Resp(sec_xml)
        import requests as rq; orig = rq.Session.get; rq.Session.get = fake_get
        try:
            out = ORIG_GLOBAL("SEC")
        finally:
            rq.Session.get = orig
        ok(len(out) == 4, f"with fallbacks all 4 SEC feeds should load, got {len(out)}")
        ok(any("rss/litigation/litreleases.xml" in c for c in calls), "fallback address not tried")
        # 14. feed dates: FCA format, FINRA title date, unreadable recorded
        fca = f.parse_feed_date("Wednesday, December 9, 2026 - 10:01")
        ok(fca and f.iso(fca) == "2026-12-09T15:31+05:30", f"FCA date wrong {fca}")
        fin = f.parse_feed_date("", "Information Notice 11/25/26")
        ok(fin and fin.date().isoformat() == "2026-11-25", "FINRA title date wrong")
        ok(f.parse_feed_date("someday soon") is None or True, "odd date must not crash")

        # 15. dateless item keeps first-seen day; legacy undated rows removed
        tmp2 = tempfile.mkdtemp()
        yday = (TODAY - dt.timedelta(days=1)).strftime("%Y-%m-%d")
        seen = f.item("FINRA", "Notice", "Regulatory Notice 26-25", "https://www.finra.org/n/26-25", f.iso(TODAY - dt.timedelta(days=1)))
        legacy = dict(seen, id="legacy1", date=None)
        f.save_json(os.path.join(tmp2, "days", yday + ".json"), [seen, legacy])
        again = dict(seen, date=None)
        setup(tmp2, glob=lambda g: [again] if g == "FINRA" else [])
        f.run()
        files = sorted(os.listdir(os.path.join(tmp2, "days")))
        y = read(tmp2, f"days/{yday}.json")
        ok(files == [yday + ".json"], f"dateless item copied to a new day: {files}")
        ok(all(x.get("date") for x in y) and not any(x["id"] == "legacy1" for x in y), "legacy undated row not removed")
        shutil.rmtree(tmp2)

        # 16. history backfill: fills older days, a failed day is retried, stops at HISTORY_DAYS, never alerts
        tmp3 = tempfile.mkdtemp()
        setup(tmp3, nse=lambda: [it("NSE", 1)], bse=lambda: [it("BSE", 2)])
        f.BACKFILL_DAYS, f.HISTORY_DAYS = 3, 5
        f.nse_session = f.bse_session = lambda: object()
        f.fetch_nse_range = lambda s, a, b: [it("NSE", 300, (TODAY.date() - a.date()).days)]
        bse_fail = {"on": True}
        def bse_day(s, day):
            if bse_fail["on"]:
                raise RuntimeError("bse down")
            back = (TODAY.date() - dt.datetime.strptime(day, "%Y%m%d").date()).days
            return [it("BSE", 400, back)]
        f.fetch_bse_day = bse_day
        sent = []
        f.send_alerts = lambda items: sent.extend(items)
        f.run()
        bf = read(tmp3, "index.json")["backfill"]
        ok(bf["NSE"] == (TODAY - dt.timedelta(days=3)).strftime("%Y-%m-%d"), f"NSE backfill progress wrong {bf}")
        ok("BSE" not in bf, "failed BSE day must not count as done")
        ok(not any(x["title"].endswith(" 300") for x in sent), "backfilled items must not send alerts")
        bse_fail["on"] = False
        f.run(); f.run()
        bf = read(tmp3, "index.json")["backfill"]
        ok(bf["NSE"] == bf["target"] and bf["BSE"] == bf["target"], f"backfill must stop at target {bf}")
        ok(read(tmp3, "index.json")["keep_days"] == max(f.KEEP_DAYS, 5), "keep_days must be a number")
        n = len(read(tmp3, "index.json")["days"])
        ok(n == 5, f"expected 5 day files, got {n}")
        os.environ["WATCHLIST"] = "TCS, hdfc bank\nreliance"
        ok(ORIG_WL() == ["tcs", "hdfc bank", "reliance"], "WATCHLIST secret not read")
        del os.environ["WATCHLIST"]
        f.BACKFILL_DAYS = 0
        shutil.rmtree(tmp3)
    finally:
        shutil.rmtree(tmp)
    print(f"all fault checks passed: {checks}")

if __name__ == "__main__":
    main()
