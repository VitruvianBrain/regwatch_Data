"""Guard before publishing: if the data looks broken, stop. The old site stays live.
Usage: python tests/check_data.py <data_dir>"""
import json, os, re, sys

def fail(msg):
    print("DATA CHECK FAILED:", msg)
    sys.exit(1)

d = sys.argv[1] if len(sys.argv) > 1 else "data"
try:
    idx = json.load(open(os.path.join(d, "index.json"), encoding="utf-8"))
except Exception as e:
    fail(f"index.json unreadable: {e}")

for k in ("updated", "status", "days"):
    if k not in idx:
        fail(f"index.json missing '{k}'")
if not idx["days"]:
    fail("no day files listed")

total = 0
for day in idx["days"]:
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", day.get("d", "")):
        fail(f"bad day name {day}")
    p = os.path.join(d, "days", day["d"] + ".json")
    try:
        items = json.load(open(p, encoding="utf-8"))
    except Exception as e:
        fail(f"{p} unreadable: {e}")
    if not isinstance(items, list) or len(items) != day["n"]:
        fail(f"{p} count mismatch")
    for x in items[:50]:
        for k in ("id", "src", "title", "url", "date"):
            if k not in x:
                fail(f"{p} item missing '{k}'")
        if x["url"] and not re.match(r"^(https?://|[a-z]:)", x["url"]):
            fail(f"{p} unsafe url {x['url'][:40]}")
    total += len(items)

lib = json.load(open(os.path.join(d, "sebi_library.json"), encoding="utf-8"))
if not isinstance(lib.get("items"), list):
    fail("library has no item list")

size = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(d) for f in fs)
print(f"data ok: {len(idx['days'])} days, {total} items, library {len(lib['items'])}, {size/1e6:.1f} MB")
