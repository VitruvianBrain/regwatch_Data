"""Offline tests: feed each parser a sample in the shape each site returns."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import fetch as f

RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Framework for X</title><link>https://www.sebi.gov.in/legal/circulars/dec-2026/framework-for-x_1.html</link>
<pubDate>Mon, 07 Dec 2026 18:30:00 +0530</pubDate><description>desc</description></item>
<item><title>Order in the matter of Y Ltd</title><link>https://www.sebi.gov.in/enforcement/orders/dec-2026/order-y_2.html</link>
<pubDate>Tue, 08 Dec 2026 10:00:00 +0530</pubDate></item>
<item><title>Settlement Order In the matter of PL Capital Markets Private Limited</title><link>https://www.sebi.gov.in/https://www.sebi.gov.in/sebi_data/commondocs/dec-2026/x_p.pdf</link><pubDate>09 Dec, 2026 +0530</pubDate></item>
</channel></rss>"""

LISTING = """<table><tr><th>Date</th><th>Title</th></tr>
<tr><td>Dec 05, 2026</td><td><a href="https://www.sebi.gov.in/legal/regulations/dec-2026/a_3.html" title="SEBI (A) Regulations, 2026">x</a></td></tr>
<tr><td>bad</td><td>no link</td></tr></table>"""

BSE = {"Table": [{"NEWSID": "1", "SCRIP_CD": 500325, "NEWSSUB": "Reliance - Board Meeting",
                  "DT_TM": "2026-12-08T17:05:12.4", "SLONGNAME": "Reliance Industries Ltd",
                  "CATEGORYNAME": "Board Meeting", "ATTACHMENTNAME": "abc.pdf", "HEADLINE": "Board Meeting Intimation"}],
       "Table1": [{"ROWCNT": 1}]}

NSE = [{"symbol": "TCS", "desc": "Outcome of Board Meeting", "sort_date": "2026-12-08 16:40:00",
        "attchmntFile": "https://nsearchives.nseindia.com/corporate/TCS_1.pdf",
        "sm_name": "Tata Consultancy Services Limited", "attchmntText": "t"}]

def test_all():
    r = f.parse_sebi_rss(RSS)
    assert [x["kind"] for x in r][:2] == ["Circular", "Order"]
    assert r[0]["date"] == "2026-12-07T18:30+05:30"
    assert r[2]["url"] == "s:sebi_data/commondocs/dec-2026/x_p.pdf"
    assert r[2]["date"] == "2026-12-09T00:00+05:30" and r[2]["kind"] == "Order"

    l = f.parse_sebi_listing(LISTING, "Regulations")
    assert len(l) == 1 and l[0]["kind"] == "Regulation" and l[0]["date"].startswith("2026-12-05")
    assert l[0]["title"] == "SEBI (A) Regulations, 2026"

    b = f.parse_bse(BSE)
    assert b[0]["url"] == "b:abc.pdf" and b[0]["symbol"] == "500325"
    assert b[0]["date"] == "2026-12-08T17:05+05:30" and b[0]["title"] == "Board Meeting Intimation"

    n = f.parse_nse(NSE)
    assert n[0]["company"].startswith("Tata") and n[0]["date"] == "2026-12-08T16:40+05:30"
    assert f.parse_nse({"data": NSE})[0]["symbol"] == "TCS"
    nolink = f.parse_nse([{"symbol": "M&M", "desc": "Clarification", "attchmntFile": "-", "sort_date": "2026-12-08 22:47:00"}])[0]
    assert nolink["url"] == "https://www.nseindia.com/get-quotes/equity?symbol=M%26M", nolink["url"]

    m = f.merge(b, b + n)   # duplicate removed, newest first
    assert len(m) == 2 and m[0]["src"] == "BSE"
    print("all parser checks passed: 16")

if __name__ == "__main__":
    test_all()
