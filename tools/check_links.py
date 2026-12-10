"""Open the newest links of every source once and report which do not open (run by link-check.yml)."""
import json, glob, os, collections, requests
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
idx = json.load(open("data/index.json")); pre = idx.get("prefix", {})
full = lambda u: (pre[u[0]] + u[2:]) if len(u) > 2 and u[1] == ":" and u[0] in pre else u
by = collections.defaultdict(list)
for f in sorted(glob.glob("data/days/*.json"), reverse=True)[:40]:
    for x in json.load(open(f)):
        if len(by[x["src"]]) < 4 and x.get("url"):
            by[x["src"]].append(full(x["url"]))
s = requests.Session(); s.headers.update({"User-Agent": UA, "Accept": "text/html,application/pdf,*/*"})
bad = 0
with open(os.getenv("GITHUB_STEP_SUMMARY", "/dev/null"), "a") as out:
    out.write("| source | link | status |\n|---|---|---|\n")
    for src, urls in sorted(by.items()):
        for u in urls:
            try:
                r = s.get(u, timeout=30, allow_redirects=True, stream=True); st = r.status_code; r.close()
            except Exception as e:
                st = type(e).__name__
            ok = st == 200
            bad += not ok
            print(("OK  " if ok else "BAD ") + src, st, u[:110], flush=True)
            out.write(f"| {src} | {u[:90]} | {st} |\n")
print("bad links:", bad)
