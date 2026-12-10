"""Step 1: try candidate regulator / exchange feeds once and report which work.
Run by .github/workflows/probe.yml. Output: probe_report.json + a table in the job summary."""
import json, re, os, sys, time, xml.etree.ElementTree as ET
from urllib.parse import urljoin
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
# (code, region, name, homepage or news page, [candidate feed urls])
C = [
 # ---- APAC ----
 ("MAS","APAC","Monetary Authority of Singapore","https://www.mas.gov.sg/news",["https://www.mas.gov.sg/rss/news","https://www.mas.gov.sg/news/rss","https://www.mas.gov.sg/rss"]),
 ("SFC","APAC","Securities and Futures Commission (HK)","https://www.sfc.hk/en/RSS-Feeds",["https://apps.sfc.hk/edistributionWeb/gateway/EN/news-and-announcements/news/rss","https://www.sfc.hk/en/RSS-Feeds/Press-releases","https://www.sfc.hk/-/media/EN/RSS/rss_news_en.xml"]),
 ("ASIC","APAC","Australian Securities and Investments Commission","https://asic.gov.au/about-asic/news-centre/rss-feeds/",["https://asic.gov.au/rss/media-releases","https://asic.gov.au/about-asic/news-centre/find-a-media-release/rss","https://asic.gov.au/rss.xml"]),
 ("JFSA","APAC","Financial Services Agency (Japan)","https://www.fsa.go.jp/en/",["https://www.fsa.go.jp/fsaEnNewsList_rss2.xml","https://www.fsa.go.jp/en/rss.xml"]),
 ("FMA","APAC","Financial Markets Authority (NZ)","https://www.fma.govt.nz/news/",["https://www.fma.govt.nz/news/rss/","https://www.fma.govt.nz/rss/"]),
 ("SC","APAC","Securities Commission Malaysia","https://www.sc.com.my/resources/media/media-release",["https://www.sc.com.my/rss","https://www.sc.com.my/rss/media-release"]),
 ("HKEX","APAC","Hong Kong Exchanges and Clearing","https://www.hkex.com.hk/News/News-Release?sc_lang=en",["https://www.hkex.com.hk/Services/RSS-Feeds/News-Releases?sc_lang=en","https://www.hkex.com.hk/Services/RSS-Feeds/Regulatory-Announcements?sc_lang=en"]),
 ("SGX","APAC","Singapore Exchange","https://www.sgx.com/media-centre",["https://www.sgx.com/rss/media-releases","https://www.sgx.com/media-centre/rss"]),
 ("ASX","APAC","ASX","https://www.asx.com.au/about/media-centre",["https://www.asx.com.au/rss/media-releases","https://www.asx.com.au/about/media-centre/rss"]),
 ("JPX","APAC","Japan Exchange Group","https://www.jpx.co.jp/english/",["https://www.jpx.co.jp/english/rss/jpx-news.xml","https://www.jpx.co.jp/english/rss/index.xml"]),
 ("FSC","APAC","Financial Services Commission (Korea)","https://www.fsc.go.kr/eng/pr010101",["https://www.fsc.go.kr/eng/rss","https://www.fsc.go.kr/about/fsc_rss"]),
 # ---- EMEA ----
 ("ESMA","EMEA","European Securities and Markets Authority","https://www.esma.europa.eu/press-news/esma-news",["https://www.esma.europa.eu/rss.xml","https://www.esma.europa.eu/press-news/esma-news/rss.xml"]),
 ("ECB-SSM","EMEA","ECB Banking Supervision","https://www.bankingsupervision.europa.eu/press/html/index.en.html",["https://www.bankingsupervision.europa.eu/rss/press.html","https://www.bankingsupervision.europa.eu/rss/press.xml"]),
 ("BaFin","EMEA","BaFin (Germany)","https://www.bafin.de/EN/Homepage/homepage_node.html",["https://www.bafin.de/SiteGlobals/Functions/RSSFeed/EN/RSSNewsfeed/RSSNewsfeed_en.xml","https://www.bafin.de/SiteGlobals/Functions/RSSFeed/EN/RSSNewsfeed/RSSNewsfeed.xml"]),
 ("AMF","EMEA","Autorité des marchés financiers (France)","https://www.amf-france.org/en/news-publications",["https://www.amf-france.org/en/rss","https://www.amf-france.org/en/flux-rss/display/21"]),
 ("FINMA","EMEA","FINMA (Switzerland)","https://www.finma.ch/en/news/",["https://www.finma.ch/en/rss/news/","https://www.finma.ch/en/news/rss/"]),
 ("CBI","EMEA","Central Bank of Ireland","https://www.centralbank.ie/news-media",["https://www.centralbank.ie/rss/press-releases","https://www.centralbank.ie/news-media/rss"]),
 ("AFM","EMEA","AFM (Netherlands)","https://www.afm.nl/en/sector/actueel",["https://www.afm.nl/en/rss","https://www.afm.nl/en/rss/nieuws"]),
 ("CONSOB","EMEA","CONSOB (Italy)","https://www.consob.it/web/consob-and-its-activities/news",["https://www.consob.it/web/consob-and-its-activities/news/-/rss","https://www.consob.it/rss"]),
 ("CNMV","EMEA","CNMV (Spain)","https://www.cnmv.es/portal/home.aspx?lang=en",["https://www.cnmv.es/portal/RSS/RSS.aspx?lang=en","https://www.cnmv.es/Portal/RSS/Hechos.aspx?lang=en"]),
 ("DFSA","EMEA","Dubai Financial Services Authority","https://www.dfsa.ae/news",["https://www.dfsa.ae/rss","https://www.dfsa.ae/news/rss"]),
 ("FSCA","EMEA","Financial Sector Conduct Authority (South Africa)","https://www.fsca.co.za/News%20Documents/Forms/AllItems.aspx",["https://www.fsca.co.za/rss"]),
 ("LSEG","EMEA","London Stock Exchange Group","https://www.lseg.com/en/media-centre",["https://www.lseg.com/en/media-centre/press-releases/rss","https://www.lseg.com/rss"]),
 ("Euronext","EMEA","Euronext","https://www.euronext.com/en/about/media/euronext-press-releases",["https://www.euronext.com/en/rss/press-releases","https://www.euronext.com/rss"]),
 ("DBAG","EMEA","Deutsche Börse Group","https://www.deutsche-boerse.com/dbg-en/media/press-releases",["https://www.deutsche-boerse.com/dbg-en/media/press-releases/rss","https://www.deutsche-boerse.com/resource/rss/dbg-en"]),
 # ---- AMER ----
 ("CFTC","AMER","Commodity Futures Trading Commission","https://www.cftc.gov/PressRoom/PressReleases",["https://www.cftc.gov/RSS/RSSGP/rssgp.xml","https://www.cftc.gov/RSS/RSSENF/rssenf.xml"]),
 ("FED","AMER","Federal Reserve (enforcement)","https://www.federalreserve.gov/newsevents/pressreleases.htm",["https://www.federalreserve.gov/feeds/press_enforcement.xml","https://www.federalreserve.gov/feeds/press_bcreg.xml"]),
 ("OCC","AMER","Office of the Comptroller of the Currency","https://www.occ.gov/news-events/newsroom/index-newsroom.html",["https://www.occ.gov/rss/occ_news.xml","https://www.occ.gov/news-issuances/news-releases/rss.xml"]),
 ("NFA","AMER","National Futures Association","https://www.nfa.futures.org/news/index.html",["https://www.nfa.futures.org/rss/news.xml","https://www.nfa.futures.org/news/rss.xml"]),
 ("OSC","AMER","Ontario Securities Commission","https://www.osc.ca/en/news-events/news",["https://www.osc.ca/en/rss.xml","https://www.osc.ca/en/news-events/news/rss"]),
 ("CIRO","AMER","Canadian Investment Regulatory Organization","https://www.ciro.ca/newsroom",["https://www.ciro.ca/rss.xml","https://www.ciro.ca/newsroom/rss"]),
 ("CVM","AMER","CVM (Brazil)","https://www.gov.br/cvm/pt-br/assuntos/noticias",["https://www.gov.br/cvm/pt-br/assuntos/noticias/RSS","https://www.gov.br/cvm/pt-br/RSS"]),
 ("CNBV","AMER","CNBV (Mexico)","https://www.gob.mx/cnbv/prensa",["https://www.gob.mx/cnbv/prensa.rss","https://www.gob.mx/cnbv/archivo/prensa.rss"]),
 ("NASDAQ","AMER","Nasdaq Trader notices","https://www.nasdaqtrader.com/Trader.aspx?id=archiveheadlines&cat_id=105",["https://www.nasdaqtrader.com/rss.aspx?feed=currentheadlines&categorylist=105","https://www.nasdaqtrader.com/rss.aspx?feed=currentheadlines"]),
 ("CME","AMER","CME Group notices","https://www.cmegroup.com/notices.html",["https://www.cmegroup.com/rss/notices.xml","https://www.cmegroup.com/media-room/press-releases.rss"]),
]

def feed_info(b):
    try:
        root = ET.fromstring(b)
    except Exception:
        return None
    items = list(root.iter("item")) or [e for e in root.iter() if e.tag.endswith("}entry") or e.tag == "entry"]
    if not items:
        return None
    def txt(e, *names):
        for c in e:
            t = c.tag.split("}")[-1]
            if t in names and (c.text or "").strip():
                return c.text.strip()
        return ""
    s = [{"title": txt(i, "title")[:90], "date": txt(i, "pubDate", "date", "published", "updated")[:40]} for i in items[:3]]
    return {"items": len(items), "sample": s, "dated": sum(1 for x in s if x["date"])}

def discover(html, base):
    out = []
    for m in re.finditer(r'<link[^>]+type=["\']application/(?:rss|atom)\+xml["\'][^>]*>', html, re.I):
        h = re.search(r'href=["\']([^"\']+)', m.group(0))
        if h: out.append(urljoin(base, h.group(1)))
    for m in re.finditer(r'href=["\']([^"\']*(?:rss|\.xml|feed)[^"\']*)["\']', html, re.I):
        u = urljoin(base, m.group(1))
        if u not in out and not u.endswith((".css", ".js")): out.append(u)
    return out[:12]

s = requests.Session(); s.headers.update({"User-Agent": UA, "Accept": "application/rss+xml,application/xml,text/xml,text/html,*/*"})
report = []
for code, region, name, home, urls in C:
    r = {"code": code, "region": region, "name": name, "home": home, "ok": None, "tried": []}
    try:
        h = s.get(home, timeout=25); r["home_status"] = h.status_code
        cand = urls + [u for u in discover(h.text, h.url) if u not in urls]
    except Exception as e:
        r["home_status"] = str(e)[:80]; cand = urls
    for u in cand:
        try:
            x = s.get(u, timeout=25)
            info = feed_info(x.content) if x.ok else None
            r["tried"].append([u, x.status_code, bool(info)])
            if info:
                r["ok"] = u; r.update(info); break
        except Exception as e:
            r["tried"].append([u, str(e)[:60], False])
        time.sleep(0.4)
    report.append(r); print(code, "OK" if r["ok"] else "--", r.get("ok") or r.get("home_status"), flush=True)

json.dump(report, open("probe_report.json", "w"), indent=1, ensure_ascii=False)
with open(os.getenv("GITHUB_STEP_SUMMARY", "/dev/null"), "a") as f:
    f.write("| code | region | feed | items | dated | sample |\n|---|---|---|---|---|---|\n")
    for r in report:
        f.write(f"| {r['code']} | {r['region']} | {r.get('ok') or 'none (home '+str(r.get('home_status'))+')'} | {r.get('items','')} | {r.get('dated','')} | {(r.get('sample') or [{}])[0].get('title','')} |\n")
print("working:", sum(1 for r in report if r["ok"]), "of", len(report))
