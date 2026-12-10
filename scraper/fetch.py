"""
regwatch fetch robot
Runs on GitHub Actions. Pulls new items from SEBI, NSE and BSE and saves (in OUT_DIR, default ./data):
  index.json              - updated time, per-source status, list of day files
  days/YYYY-MM-DD.json    - one file per IST day of items (last KEEP_DAYS days)
  sebi_library.json       - growing library of SEBI regulations, master circulars, circulars

Each source is independent: if one fails, the others still save.
"""
import json, os, re, sys, time, hashlib, datetime as dt
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.getenv("OUT_DIR") or os.path.join(ROOT, "data")
KEEP_DAYS = int(os.getenv("KEEP_DAYS", "30"))
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "2"))
BACKFILL_PAGES = int(os.getenv("BACKFILL_PAGES", "2"))  # SEBI library pages per section
# History backfill for NSE and BSE: each run fills BACKFILL_DAYS older days, until HISTORY_DAYS are kept.
BACKFILL_DAYS = int(os.getenv("BACKFILL_DAYS", "0"))    # 0 = off
HISTORY_DAYS = int(os.getenv("HISTORY_DAYS", "365"))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

SEBI_RSS = "https://www.sebi.gov.in/sebirss.xml"
SEBI_LIST = "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=1&ssid={ssid}&smid=0"
SEBI_AJAX = "https://www.sebi.gov.in/sebiweb/ajax/home/getnewslistinfo.jsp"
SEBI_SECTIONS = {3: "Regulations", 6: "Master Circulars", 7: "Circulars"}

BSE_API = "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w"
BSE_PDF = "https://www.bseindia.com/xml-data/corpfiling/AttachLive/{}"
NSE_HOME = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
NSE_API = "https://www.nseindia.com/api/corporate-announcements"

log = lambda *a: print("[regwatch]", *a, flush=True)


# ---------- helpers ----------
def uid(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:16]


def iso(d):
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=IST)
    return d.astimezone(IST).isoformat(timespec="minutes")


def parse_date(s, fmts):
    s = (s or "").strip()
    for f in fmts:
        try:
            return dt.datetime.strptime(s, f)
        except ValueError:
            pass
    return None


def clean(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def safe_url(u):
    u = (u or "").strip()
    return u if re.match(r"^https?://", u, re.I) else ""


def item(src, kind, title, url, date, company="", symbol="", cat="", extra="", key=None):
    return compact(_item(src, kind, title, url, date, company, symbol, cat, extra, key))


# long link starts stored as a short code; the page expands them (map saved in index.json)
PREFIX = {"b": "https://www.bseindia.com/xml-data/corpfiling/AttachLive/",
          "n": "https://nsearchives.nseindia.in/corporate/",
          "s": "https://www.sebi.gov.in/",
          "e": "https://www.sec.gov/",
          "f": "https://www.fca.org.uk/"}


def short_url(u):
    for code, pre in PREFIX.items():
        if u.startswith(pre):
            return code + ":" + u[len(pre):]
    return u


def compact(x):
    """Smaller files: drop fields that repeat the title or are empty, shorten links."""
    t = x["title"].lower()
    x["url"] = short_url(x["url"])
    if x.get("kind") == "Announcement":
        x["kind"] = ""
    if x.get("extra") and (x["extra"].lower() in t or t in x["extra"].lower()):
        x["extra"] = ""
    if x.get("cat") and x["cat"].lower() == t:
        x["cat"] = ""
    return {k: v for k, v in x.items() if v not in ("", None) or k in ("id", "src", "title", "url", "date")}


def _item(src, kind, title, url, date, company="", symbol="", cat="", extra="", key=None):
    url = safe_url(url)
    return {
        # stable id: source's own key, else the link, else title+date
        "id": uid(src, key) if key else (uid(src, url) if url else uid(src, title, date)),
        "src": src, "kind": kind,
        "title": clean(title), "company": clean(company), "symbol": clean(symbol),
        "cat": clean(cat), "date": date, "url": url or "", "extra": clean(extra)[:200],
    }


def session(referer):
    s = requests.Session()
    retry = Retry(total=3, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=("GET", "POST"), raise_on_status=False)
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
                      "Referer": referer})
    return s


def sebi_kind(url, title=""):
    t = (title or "").lower()
    for key, name in [("settlement order", "Order"), ("adjudication order", "Order"), ("order in the matter", "Order"),
                      ("appeal no", "Appeal"), ("consultation paper", "Consultation Paper"),
                      ("master circular", "Master Circular"), ("circular", "Circular"), ("regulations", "Regulation"),
                      ("press release", "Press Release"), ("recovery", "Recovery")]:
        if key in t and "/legal/" not in (url or "") and "/enforcement/" not in (url or ""):
            return name
    u = (url or "").lower()
    for key, name in [("/legal/regulations", "Regulation"), ("/legal/master-circulars", "Master Circular"),
                      ("/legal/circulars", "Circular"), ("/enforcement/orders", "Order"),
                      ("press-releases", "Press Release"), ("/reports", "Report"),
                      ("consultation", "Consultation Paper"), ("/legal/", "Legal")]:
        if key in u:
            return name
    return "Update"


# ---------- SEBI ----------
def parse_sebi_rss(xml_bytes):
    out = []
    root = ET.fromstring(xml_bytes)
    for it in root.iter("item"):
        title = it.findtext("title") or ""
        link = (it.findtext("link") or "").strip()
        if link.count("http") > 1:  # SEBI feed sometimes doubles the domain
            link = link[link.rfind("http"):]
        pub = (it.findtext("pubDate") or "").strip()
        d = None
        try:
            d = parsedate_to_datetime(pub) if pub else None
        except (TypeError, ValueError):
            pass
        if d is None:  # e.g. "09 Dec, 2026 +0530"
            d = parse_date(re.sub(r"\s*[+-]\d{4}$", "", pub), ["%d %b, %Y", "%b %d, %Y", "%d %b %Y"])
        k = sebi_kind(link, title)
        out.append(item("SEBI", k, title, link, iso(d), cat=k, extra=it.findtext("description") or ""))
    return out


def fetch_sebi_rss():
    s = session("https://www.sebi.gov.in/")
    r = s.get(SEBI_RSS, timeout=30)
    r.raise_for_status()
    return parse_sebi_rss(r.content)


def parse_sebi_listing(html, section):
    out = []
    soup = BeautifulSoup(html, "html.parser")
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 2:
            continue
        a = tds[1].find("a", href=True)
        if not a:
            continue
        d = parse_date(tds[0].get_text(), ["%b %d, %Y", "%d %b, %Y", "%d/%m/%Y"])
        title = a.get("title") or a.get_text()
        out.append(item("SEBI", section.rstrip("s") if section != "Regulations" else "Regulation",
                        title, a["href"], iso(d), cat=section))
    return out


def fetch_sebi_library():
    s = session("https://www.sebi.gov.in/")
    out = []
    for ssid, name in SEBI_SECTIONS.items():
        try:
            r = s.get(SEBI_LIST.format(ssid=ssid), timeout=30)
            r.raise_for_status()
            out += parse_sebi_listing(r.text, name)
            for page in range(1, BACKFILL_PAGES):
                form = {"nextValue": str(page), "next": "n", "search": "", "fromDate": "", "toDate": "",
                        "fromYear": "", "toYear": "", "deptId": "", "sid": "1", "ssid": str(ssid),
                        "smid": "0", "ssidhidden": str(ssid), "intmid": "-1", "sText": "Legal",
                        "ssText": name, "smText": "", "doDirect": str(page)}
                rp = s.post(SEBI_AJAX, data=form, timeout=30)
                got = parse_sebi_listing(rp.text, name)
                if not got:
                    break
                out += got
                time.sleep(1)
        except Exception as e:  # keep going with other sections
            log("SEBI section", name, "failed:", e)
    return out


# ---------- BSE ----------
def parse_bse(js):
    out = []
    for x in js.get("Table", []) or []:
        att = x.get("ATTACHMENTNAME") or ""
        url = BSE_PDF.format(att) if att else (x.get("NSURL") or "")
        d = parse_date((x.get("DT_TM") or x.get("NEWS_DT") or "")[:19],
                       ["%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%d/%m/%Y %H:%M:%S"])
        head = clean(x.get("HEADLINE"))
        # NEWSSUB = "Company - code - Subject"; the subject is often clearer than HEADLINE ("as attached")
        parts = [p.strip() for p in (x.get("NEWSSUB") or "").split(" - ")]
        subj = " - ".join(parts[2:]) if len(parts) >= 3 else ""
        vague = len(head) < 25 or re.match(r"^(as |please |attached|enclosed|kindly |pfa|the same|self explanatory)", head.lower())
        title = (subj if subj and (vague or not head) else head) or subj or x.get("NEWSSUB") or ""
        extra = head if title != head else ""
        out.append(item("BSE", "Announcement", title, url, iso(d),
                        company=x.get("SLONGNAME") or "", symbol=str(x.get("SCRIP_CD") or ""),
                        cat=x.get("CATEGORYNAME") or "", extra=extra,
                        key=x.get("NEWSID")))
    return out


def bse_session():
    s = session("https://www.bseindia.com/")
    s.headers["Origin"] = "https://www.bseindia.com"
    return s


def fetch_bse_day(s, day, max_pages=40):
    """All BSE announcements of one day (day = YYYYMMDD). Can be empty (holiday)."""
    out = []
    for p in range(1, max_pages + 1):
        params = {"pageno": p, "strCat": "-1", "strPrevDate": day, "strScrip": "", "strSearch": "P",
                  "strToDate": day, "strType": "C", "subcategory": "-1"}
        r = s.get(BSE_API, params=params, timeout=30)
        r.raise_for_status()
        js = r.json()
        got = parse_bse(js)
        if not got:
            break
        out += got
        pages = (js.get("Table") or [{}])[0].get("TotalPageCnt") or 1
        if p >= int(pages):
            break
        time.sleep(0.7)
    return out


def fetch_bse():
    """BSE returns {} for a date range, so ask one day at a time."""
    s = bse_session()
    today = dt.datetime.now(IST)
    out = []
    for back in range(LOOKBACK_DAYS + 1):
        out += fetch_bse_day(s, (today - dt.timedelta(days=back)).strftime("%Y%m%d"))
    if not out:
        raise RuntimeError("BSE returned no rows")  # show as failed, not as "0 new"
    return out


# ---------- NSE ----------
def parse_nse(js):
    rows = js if isinstance(js, list) else js.get("data", [])
    out = []
    for x in rows:
        d = parse_date(x.get("sort_date") or x.get("an_dt") or "",
                       ["%Y-%m-%d %H:%M:%S", "%d-%b-%Y %H:%M:%S"])
        sym = (x.get("symbol") or "").strip()
        url = safe_url(x.get("attchmntFile")) or (
            "https://www.nseindia.com/get-quotes/equity?symbol=" + quote(sym) if sym else "")
        out.append(item("NSE", "Announcement", x.get("desc") or "", url, iso(d),
                        company=x.get("sm_name") or "", symbol=x.get("symbol") or "",
                        cat=x.get("desc") or "", extra=x.get("attchmntText") or "",
                        key=x.get("seq_id")))
    return out


def nse_session():
    s = session("https://www.nseindia.com/")
    s.get("https://www.nseindia.com/", timeout=30)        # cookies
    s.get(NSE_HOME, timeout=30)
    return s


def fetch_nse_range(s, start, end):
    params = {"index": "equities", "from_date": start.strftime("%d-%m-%Y"), "to_date": end.strftime("%d-%m-%Y")}
    r = s.get(NSE_API, params=params, timeout=60, headers={"Accept": "application/json"})
    r.raise_for_status()
    return parse_nse(r.json())


def fetch_nse():
    today = dt.datetime.now(IST)
    return fetch_nse_range(nse_session(), today - dt.timedelta(days=LOOKBACK_DAYS), today)


# ---------- global regulators (official RSS feeds) ----------
# Each feed: list of URLs to try in order (newer address first, older as fallback).
GLOBAL_FEEDS = {
    "SEC": [
        ("Press Release", ["https://www.sec.gov/news/pressreleases.rss", "https://www.sec.gov/rss/news/press.xml"]),
        ("Litigation Release", ["https://www.sec.gov/enforcement-litigation/litigation-releases/rss", "https://www.sec.gov/rss/litigation/litreleases.xml"]),
        ("Administrative Proceeding", ["https://www.sec.gov/enforcement-litigation/administrative-proceedings/rss", "https://www.sec.gov/rss/litigation/admin.xml"]),
        ("Trading Suspension", ["https://www.sec.gov/enforcement-litigation/trading-suspensions/rss", "https://www.sec.gov/rss/litigation/suspensions.xml"]),
    ],
    "FINRA": [
        ("Notice", ["https://feeds.finra.org/FINRANotices", "http://feeds.finra.org/FINRANotices"]),
        ("News Release", ["https://feeds.finra.org/FINRANews", "http://feeds.finra.org/FINRANews"]),
    ],
    "FCA": [
        ("News", ["https://www.fca.org.uk/news/rss.xml"]),
        ("Publication", ["https://www.fca.org.uk/publications/rss.xml"]),
    ],
    # ---- added 2026-12-11 (feeds that passed tools/probe_feeds.py) ----
    "SFC": [("Press Release", ["https://www.sfc.hk/en/RSS-Feeds/Press-releases"])],
    "JFSA": [("News", ["https://www.fsa.go.jp/fsaEnNewsList_rss2.xml"])],
    "HKEX": [("News Release", ["https://www.hkex.com.hk/Services/RSS-Feeds/News-Releases?sc_lang=en"])],
    "JPX": [("News", ["https://www.jpx.co.jp/english/rss/jpx-news.xml"])],
    "ESMA": [("News", ["https://www.esma.europa.eu/rss.xml"])],
    "ECB": [("Supervision", ["https://www.bankingsupervision.europa.eu/rss/press.html"])],
    "AMF": [("News", ["https://www.amf-france.org/en/flux-rss/display/21"])],
    "FINMA": [("News", ["https://www.finma.ch/en/rss/news/"])],
    "AFM": [("News", ["https://www.afm.nl/en/rss"])],
    "FMA-AT": [("News", ["https://www.fma.gv.at/en/feed/"])],
    "DFSA": [("News", ["https://www.dfsa.ae/rss"])],
    "CFTC": [("Press Release", ["https://www.cftc.gov/RSS/RSSGP/rssgp.xml"]),
             ("Enforcement", ["https://www.cftc.gov/RSS/RSSENF/rssenf.xml"])],
    "FED": [("Enforcement", ["https://www.federalreserve.gov/feeds/press_enforcement.xml"])],
    "OCC": [("News", ["https://www.occ.gov/rss/occ_news.xml"])],
    "OSC": [("News", ["https://feeds.feedburner.com/rss_osc_headlines_en"]),
            ("Order", ["https://feeds.feedburner.com/rss_osc_orders_rulings_decisions_en"])],
    "CIRO": [("News", ["https://www.ciro.ca/rss.xml"])],
    "NASDAQ": [("Trader Notice", ["https://www.nasdaqtrader.com/rss.aspx?feed=currentheadlines&categorylist=105"])],
}
# region and full name of every source (saved in index.json so the page builds its region switch)
SOURCES = {
    "SEBI": ("India", "Securities and Exchange Board of India"), "NSE": ("India", "National Stock Exchange"),
    "BSE": ("India", "BSE"),
    "SFC": ("APAC", "Securities and Futures Commission, Hong Kong"), "JFSA": ("APAC", "Financial Services Agency, Japan"),
    "HKEX": ("APAC", "Hong Kong Exchanges and Clearing"), "JPX": ("APAC", "Japan Exchange Group"),
    "FCA": ("EMEA", "Financial Conduct Authority, UK"), "ESMA": ("EMEA", "European Securities and Markets Authority"),
    "ECB": ("EMEA", "ECB Banking Supervision"), "AMF": ("EMEA", "Autorité des marchés financiers, France"),
    "FINMA": ("EMEA", "FINMA, Switzerland"), "AFM": ("EMEA", "AFM, Netherlands"),
    "FMA-AT": ("EMEA", "Financial Market Authority, Austria"), "DFSA": ("EMEA", "Dubai Financial Services Authority"),
    "SEC": ("AMER", "Securities and Exchange Commission, US"), "FINRA": ("AMER", "FINRA, US"),
    "CFTC": ("AMER", "Commodity Futures Trading Commission, US"), "FED": ("AMER", "Federal Reserve, US"),
    "OCC": ("AMER", "Office of the Comptroller of the Currency, US"), "OSC": ("AMER", "Ontario Securities Commission"),
    "CIRO": ("AMER", "Canadian Investment Regulatory Organization"), "NASDAQ": ("AMER", "Nasdaq Trader"),
}
# looked for and NOT available as a free feed yet (shown on the page as gaps)
GAPS = {
    "APAC": ["MAS (Singapore)", "ASIC (Australia)", "SGX", "ASX", "FSC (Korea)", "SC (Malaysia)", "FMA (New Zealand)", "CSRC (China)"],
    "EMEA": ["BaFin (Germany)", "Central Bank of Ireland", "CONSOB (Italy)", "CNMV (Spain)", "FSCA (South Africa)",
             "LSE company news (paid)", "Euronext", "Deutsche Börse"],
    "AMER": ["NFA (US)", "CME Group", "CVM (Brazil)", "CNBV (Mexico)"],
}
# SEC asks automated clients to name themselves with a contact address
SEC_UA = "regwatch/1.0" + (f" ({os.getenv('SEC_CONTACT')})" if os.getenv("SEC_CONTACT") else "")


def fca_kind(url, default):
    u = (url or "").lower()
    for key, name in [("/press-releases/", "Press Release"), ("/statements/", "Statement"), ("/speeches/", "Speech"),
                      ("final-notice", "Final Notice"), ("decision-notice", "Decision Notice"),
                      ("/consultation-papers/", "Consultation Paper"), ("/policy-statements/", "Policy Statement"),
                      ("warning", "Warning")]:
        if key in u:
            return name
    return default


DATE_MISSES = []  # raw date strings we could not read (saved in status for diagnosis)


def parse_feed_date(pub, title=""):
    pub = (pub or "").strip()
    if pub:
        try:
            return parsedate_to_datetime(pub)
        except (TypeError, ValueError, IndexError):
            pass
        try:
            return dt.datetime.fromisoformat(pub.replace("Z", "+00:00"))
        except ValueError:
            pass
        for fmt, zone in [("%A, %B %d, %Y - %H:%M", "Europe/London"),   # FCA
                          ("%B %d, %Y", "America/New_York"), ("%b %d, %Y", "America/New_York"),
                          ("%m/%d/%Y", "America/New_York"), ("%Y-%m-%d", "UTC")]:
            try:
                d = dt.datetime.strptime(pub, fmt)
                try:
                    from zoneinfo import ZoneInfo
                    return d.replace(tzinfo=ZoneInfo(zone))
                except Exception:
                    return d.replace(tzinfo=dt.timezone.utc)
            except ValueError:
                pass
        try:
            from dateutil import parser as dparser
            d = dparser.parse(pub, fuzzy=True)
            return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
        except Exception:
            pass
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\b", title or "")   # e.g. FINRA "Information Notice 11/25/26"
    if m:
        mo, da, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
        yr = yr + 2000 if yr < 100 else yr
        try:
            return dt.datetime(yr, mo, da, 12, 0, tzinfo=dt.timezone.utc)
        except ValueError:
            pass
    if pub and len(DATE_MISSES) < 3:
        DATE_MISSES.append(pub[:60])
    return None


ATOM = "{http://www.w3.org/2005/Atom}"


def _kid(e, *names):
    """child text by local name, in the order the names are given (so <link> wins over an earlier <guid>);
    works for RSS 2.0, RSS 1.0/RDF and Atom namespaces"""
    for n in names:
        for c in e:
            if c.tag.split("}")[-1] == n and (c.text or "").strip():
                return c.text.strip()
    return ""


def parse_rss(xml_bytes, src, kind):
    out = []
    root = ET.fromstring(xml_bytes)
    for e in root.iter(ATOM + "entry"):  # Atom feeds
        title = _kid(e, "title")
        if not title:
            continue
        ln = e.find(ATOM + "link[@rel='alternate']")
        if ln is None:
            ln = e.find(ATOM + "link")
        link = (ln.get("href") if ln is not None else "") or _kid(e, "id")
        if not link.strip():
            continue
        pub = _kid(e, "published", "updated")
        desc = re.sub(r"<[^>]+>", " ", _kid(e, "summary", "content"))
        out.append(item(src, kind, title, link.strip(), iso(parse_feed_date(pub, title)), cat=kind, extra=desc))
    for it in root.iter():  # RSS 2.0 and RSS 1.0 (RDF)
        if it.tag.split("}")[-1] != "item":
            continue
        title = _kid(it, "title")
        if not title:
            continue
        link = _kid(it, "link")
        if not re.match(r"^https?://", link, re.I):  # guid is only a link when it looks like one
            g = _kid(it, "guid") or it.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about", "")
            link = g if re.match(r"^https?://", g, re.I) else link
        if not link:
            continue
        pub = _kid(it, "pubDate", "date", "published", "updated")
        d = parse_feed_date(pub, title)
        k = fca_kind(link, kind) if src == "FCA" else kind
        desc = re.sub(r"<[^>]+>", " ", _kid(it, "description"))
        out.append(item(src, k, title, link, iso(d), cat=k, extra=desc))
    return out


def fetch_global(src):
    s = session("https://www.google.com/")
    if src == "SEC":
        s.headers["User-Agent"] = SEC_UA
    out, errors = [], []
    for kind, urls in GLOBAL_FEEDS[src]:
        for u in urls:
            try:
                r = s.get(u, timeout=30)
                r.raise_for_status()
                out += parse_rss(r.content, src, kind)
                break
            except Exception as e:
                errors.append(f"{kind}: {e}"[:120])
        time.sleep(0.5)
    if not out:
        raise RuntimeError("; ".join(errors) or "no items")
    return out


# ---------- storage ----------
def load_json(path, default):
    """Never let one broken file stop the robot."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:
        log("broken file skipped:", path, e)
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)  # atomic: a reader never sees half a file


def merge(old, new):
    by = {x["id"]: x for x in old if isinstance(x, dict) and "id" in x}
    for x in new:
        prev = by.get(x["id"])
        if prev and not x.get("date") and prev.get("date"):
            x = dict(x, date=prev["date"])  # an item with no date keeps the day it was first seen
        by[x["id"]] = x
    items = list(by.values())
    items.sort(key=lambda x: x.get("date") or "", reverse=True)
    return items


def day_of(x, today):
    return (x.get("date") or today)[:10]


# ---------- watchlist alerts (Telegram) ----------
def load_watchlist(path=None):
    """Watchlist comes from the WATCHLIST secret (one name per line or comma), so it is not public."""
    if path is None and os.getenv("WATCHLIST"):
        lines = re.split(r"[\n,]", os.getenv("WATCHLIST"))
    else:
        try:
            lines = open(path or os.path.join(ROOT, "watchlist.txt"), encoding="utf-8").read().splitlines()
        except FileNotFoundError:
            return []
    return [w for w in (l.split("#")[0].strip().lower() for l in lines) if w]


def watch_match(x, words):
    key = " " + re.sub(r"[^a-z0-9& ]", " ", (x.get("company", "") + " " + x.get("symbol", "")).lower()) + " "
    key = re.sub(r"\s+", " ", key)
    for w in words:
        w2 = " " + re.sub(r"\s+", " ", re.sub(r"[^a-z0-9& ]", " ", w)).strip() + " "
        if w2.strip() and w2 in key:
            return w
    return None


def full_url(u):
    m = re.match(r"^([a-z]):(.*)$", u or "")
    return PREFIX[m.group(1)] + m.group(2) if m and m.group(1) in PREFIX else (u or "")


def send_alerts(items, max_lines=15):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    words = load_watchlist()
    if not (token and chat and words and items):
        return 0
    hits = [(watch_match(x, words), x) for x in items if x.get("src") != "SEBI"]
    hits = [(w, x) for w, x in hits if w]
    if not hits:
        return 0
    lines = [f"regwatch: {len(hits)} new filing(s) on your watchlist"]
    for w, x in hits[:max_lines]:
        lines.append(f"\n{x.get('company') or w} ({x['src']})\n{x['title'][:150]}\n{full_url(x['url'])}")
    if len(hits) > max_lines:
        lines.append(f"\n...and {len(hits) - max_lines} more on https://regwatch.in")
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": "\n".join(lines)[:4000], "disable_web_page_preview": True},
                      timeout=20)
    r.raise_for_status()
    log("alert sent:", len(hits))
    return len(hits)


def backfill(state, now_dt, days_dir):
    """Fill older NSE and BSE days, newest gap first. Each source keeps its own progress ("done_from" =
    oldest day fully saved). A failed day is not marked done, so the next run tries it again."""
    if BACKFILL_DAYS <= 0:
        return state
    target = (now_dt - dt.timedelta(days=HISTORY_DAYS - 1)).date()
    state = dict(state or {})
    todo = {}
    for src in ("NSE", "BSE"):
        done = state.get(src)
        start = dt.date.fromisoformat(done) if done else now_dt.date()
        todo[src] = [start - dt.timedelta(days=k) for k in range(1, BACKFILL_DAYS + 1)
                     if start - dt.timedelta(days=k) >= target]
    sessions = {}
    for src, days in todo.items():
        for day in days:
            try:
                if src not in sessions:
                    sessions[src] = nse_session() if src == "NSE" else bse_session()
                d = dt.datetime.combine(day, dt.time(), IST)
                got = fetch_nse_range(sessions[src], d, d) if src == "NSE" else fetch_bse_day(sessions[src], day.strftime("%Y%m%d"))
            except Exception as e:
                log("backfill", src, day, "FAILED:", e)
                break
            name = day.isoformat()
            got = [x for x in got if (x.get("date") or name)[:10] == name] or got
            for x in got:
                x.setdefault("date", iso(d))
            p = os.path.join(days_dir, name + ".json")
            old = load_json(p, [])
            save_json(p, merge(old if isinstance(old, list) else [], got))
            state[src] = name
            log("backfill", src, name, len(got))
            time.sleep(1)
    state["target"] = target.isoformat()
    return state


def run():
    now_dt = dt.datetime.now(IST)
    now, today = iso(now_dt), now_dt.strftime("%Y-%m-%d")
    # history never shrinks because of one run's setting (BACKFILL_DAYS=0 only pauses filling; it must not prune)
    keep_n = max(KEEP_DAYS, HISTORY_DAYS)
    cut = (now_dt - dt.timedelta(days=keep_n - 1)).strftime("%Y-%m-%d")
    idx = load_json(os.path.join(DATA, "index.json"), {})
    status = idx.get("status") if isinstance(idx.get("status"), dict) else {}
    new_feed, rss = [], []

    sources = [("SEBI", fetch_sebi_rss), ("NSE", fetch_nse), ("BSE", fetch_bse)] + \
              [(g, (lambda g=g: fetch_global(g))) for g in GLOBAL_FEEDS]
    for name, fn in sources:
        prev = status.get(name) or {}
        try:
            got = fn()
            new_feed += got
            status[name] = {"ok": True, "count": len(got), "at": now, "last_ok": now}
            if DATE_MISSES:
                status[name]["date_misses"] = DATE_MISSES[:]
                DATE_MISSES.clear()
            if name == "SEBI":
                rss = got
            log(name, "ok", len(got))
        except Exception as e:
            status[name] = {"ok": False, "error": str(e)[:200], "at": now, "last_ok": prev.get("last_ok")}
            log(name, "FAILED", e)

    # every item gets a date: its own, else the date it was first seen, else now
    days_dir = os.path.join(DATA, "days")
    known = {}
    if os.path.isdir(days_dir):
        for fn in os.listdir(days_dir):
            if re.match(r"^\d{4}-\d{2}-\d{2}\.json$", fn):
                path = os.path.join(days_dir, fn)
                old = load_json(path, [])
                if not isinstance(old, list):
                    continue
                # drop legacy undated rows, and regulator-feed rows saved without a link (fixed 2026-12-11)
                keep = [o for o in old if isinstance(o, dict) and o.get("date")
                        and (o.get("url") or o.get("src") not in GLOBAL_FEEDS)]
                if len(keep) != len(old):
                    save_json(path, keep)
                for o in keep:
                    known.setdefault(o.get("id"), o["date"])
    for x in new_feed:
        if not x.get("date"):
            x["date"] = known.get(x["id"]) or now

    # group new items by IST day, merge into that day's file
    by_day = {}
    for x in new_feed:
        d = day_of(x, today)
        if d >= cut and d <= today:
            by_day.setdefault(d, []).append(x)
    fresh = []
    for d, items in by_day.items():
        p = os.path.join(days_dir, d + ".json")
        old = load_json(p, [])
        old = old if isinstance(old, list) else []
        seen = {o.get("id") for o in old if isinstance(o, dict)}
        fresh += [x for x in items if x["id"] not in seen]
        save_json(p, merge(old, items))
    try:
        send_alerts(fresh)
    except Exception as e:  # alerts must never stop the robot
        log("alerts failed:", e)
    try:
        bf = backfill(idx.get("backfill"), now_dt, days_dir)   # old days never send alerts
    except Exception as e:  # history must never stop the robot
        bf = idx.get("backfill")
        log("backfill failed:", e)
    days = []
    if os.path.isdir(days_dir):
        for fn in sorted(os.listdir(days_dir), reverse=True):
            if not re.match(r"^\d{4}-\d{2}-\d{2}\.json$", fn):
                continue
            d = fn[:10]
            if d < cut:
                os.remove(os.path.join(days_dir, fn))  # older than KEEP_DAYS
                continue
            items = load_json(os.path.join(days_dir, fn), None)
            if isinstance(items, list):
                days.append({"d": d, "n": len(items)})

    # SEBI library
    lib_path = os.path.join(DATA, "sebi_library.json")
    lib = load_json(lib_path, {})
    lib_items = lib.get("items") if isinstance(lib.get("items"), list) else []
    prev = status.get("SEBI library") or {}
    try:
        got = fetch_sebi_library()
        if not got:
            raise RuntimeError("library pages returned no rows")
        status["SEBI library"] = {"ok": True, "count": len(got), "at": now, "last_ok": now}
    except Exception as e:
        got = []
        status["SEBI library"] = {"ok": False, "error": str(e)[:200], "at": now, "last_ok": prev.get("last_ok")}
        log("SEBI library FAILED", e)
    lib_items = merge(lib_items, [x for x in rss + got if x.get("kind") not in (None, "", "Update")])
    save_json(lib_path, {"updated": now, "items": lib_items})

    save_json(os.path.join(DATA, "index.json"),
              {"updated": now, "keep_days": keep_n, "backfill": bf, "status": status, "days": days, "library": len(lib_items),
               "prefix": PREFIX,
               "sources": {k: {"region": v[0], "name": v[1]} for k, v in SOURCES.items()}, "gaps": GAPS})
    log("saved days", len(days), "items", sum(x["n"] for x in days), "library", len(lib_items))
    return 0 if any(v["ok"] for k, v in status.items() if k in ("SEBI", "NSE", "BSE", *GLOBAL_FEEDS)) else 1


if __name__ == "__main__":
    sys.exit(run())
