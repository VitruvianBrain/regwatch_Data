"""Step 1: try candidate regulator / exchange feeds once and report which work.
Run by .github/workflows/probe.yml. Output: probe_report.json + a table in the job summary."""
import json, re, os, sys, time, xml.etree.ElementTree as ET
from urllib.parse import urljoin
import requests

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
# (code, region, name, homepage or news page, [candidate feed urls])
C = [  # round 2: only sources that failed in round 1, with new guesses
 ("OSC","AMER","Ontario Securities Commission","https://www.osc.gov.on.ca/en/rss_index.htm",["https://feeds.feedburner.com/rss_osc_headlines_en","https://feeds.feedburner.com/rss_osc_orders_rulings_decisions_en"]),
 ("FMA-AT","EMEA","Financial Market Authority (Austria)","https://www.fma.gv.at/en/rss-newsfeed/",["https://www.fma.gv.at/en/feed/","https://www.fma.gv.at/feed/"]),
 ("BaFin","EMEA","BaFin (Germany)","https://www.bafin.de/EN/Service/TopNavigation/RSS/rss_node_en.html",["https://www.bafin.de/SiteGlobals/Functions/RSSFeed/EN/RSSNewsfeed/RSSNewsfeed_Pressemitteilungen.xml","https://www.bafin.de/SiteGlobals/Functions/RSSFeed/EN/RSSNewsfeed/RSSNewsfeed_Meldungen.xml"]),
 ("MAS","APAC","Monetary Authority of Singapore","https://www.mas.gov.sg/news/media-releases",["https://www.mas.gov.sg/rss/media-releases","https://www.mas.gov.sg/api/v1/rss/media-releases"]),
 ("CBI","EMEA","Central Bank of Ireland","https://www.centralbank.ie/rss",["https://www.centralbank.ie/rss/news","https://www.centralbank.ie/rss/press-releases.xml"]),
 ("CNMV","EMEA","CNMV (Spain)","https://www.cnmv.es/portal/Otros/RSS.aspx?lang=en",["https://www.cnmv.es/portal/RSS/RSSNovedades.aspx?lang=en"]),
 ("CONSOB","EMEA","CONSOB (Italy)","https://www.consob.it/web/consob-and-its-activities/rss",["https://www.consob.it/o/rss/news"]),
 ("CVM","AMER","CVM (Brazil)","https://www.gov.br/cvm/pt-br/assuntos/noticias",["https://www.gov.br/cvm/pt-br/assuntos/noticias/RSS","https://www.gov.br/cvm/pt-br/assuntos/noticias/rss.xml"]),
 ("NFA","AMER","National Futures Association","https://www.nfa.futures.org/news/newsRel.asp",["https://www.nfa.futures.org/news/rss/newsRelease.xml","https://www.nfa.futures.org/rss/nfa-news.xml"]),
 ("SGX","APAC","Singapore Exchange","https://www.sgx.com/regulation/news",["https://api.sgx.com/announcements/v1.1/?periodstart=&pagestart=0&pagesize=5"]),
 ("FSC","APAC","Financial Services Commission (Korea)","https://www.fsc.go.kr/eng/pr010101",["https://www.fsc.go.kr/eng/rss/pr010101"]),
 ("SECP","APAC","Securities and Exchange Commission of Pakistan","https://www.secp.gov.pk/media-center/press-releases/",["https://www.secp.gov.pk/feed/"]),
 ("SECPH","APAC","SEC Philippines","https://www.sec.gov.ph/news/",["https://www.sec.gov.ph/feed/"]),
 ("CMA-KE","EMEA","Capital Markets Authority (Kenya)","https://www.cma.or.ke/",["https://www.cma.or.ke/feed/"]),
 ("SFSA","EMEA","Finansinspektionen (Sweden)","https://www.fi.se/en/published/",["https://www.fi.se/en/published/rss/","https://www.fi.se/en/rss/"]),
 ("FSA-DK","EMEA","Finanstilsynet (Denmark)","https://www.dfsa.dk/news",["https://www.dfsa.dk/rss"]),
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
