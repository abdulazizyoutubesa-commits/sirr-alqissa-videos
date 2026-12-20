"""Delete a video branch only when Metricool has verifiably taken its own copy.

A branch ep-*/story-* is deleted only if ALL of these hold:
  1. log.json lists it (episodes[].branch or stories[].branch) with "media_copies";
  2. every media_copies URL (Metricool's copy of the video) answers HTTP 200 with a real file size;
  3. its publish date in log.json is at least 3 days ago;
  4. its last commit is at least 3 days old.
Anything else is kept. Run with --dry-run to only print the decisions.
"""
import json, subprocess, sys, time, urllib.request, datetime

DRY = "--dry-run" in sys.argv
MIN_BYTES = 200_000
log = json.load(open("log.json", encoding="utf-8"))
today = datetime.date.today()
remote = set(subprocess.run(["git", "for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/origin/"],
                            capture_output=True, text=True).stdout.split())

def copy_ok(url):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "SirrAlqissaCleanup/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status == 200 and int(r.headers.get("Content-Length") or 0) >= MIN_BYTES
    except Exception as e:
        print("   copy check failed:", url, e)
        return False

import pathlib
pending_text = " ".join(p.read_text(encoding="utf-8") for p in pathlib.Path("yt-jobs/pending").glob("*.json")) \
    if pathlib.Path("yt-jobs/pending").is_dir() else ""

for e in log.get("episodes", []) + log.get("stories", []):
    b = e.get("branch")
    if not b or b not in remote or not (b.startswith("ep-") or b.startswith("story-")):
        continue
    why = []
    if b in pending_text:
        why.append("a YouTube upload job still uses this branch")
    copies = e.get("media_copies") or []
    if not copies:
        why.append("no media_copies in log")
    elif not all(copy_ok(u) for u in copies):
        why.append("Metricool copy not verified")
    try:
        if (today - datetime.date.fromisoformat(e["date"])).days < 3:
            why.append("published less than 3 days ago")
    except Exception:
        why.append("no valid date")
    t = int(subprocess.run(["git", "log", "-1", "--format=%ct", f"origin/{b}"], capture_output=True, text=True).stdout.strip() or 0)
    if time.time() - t < 3 * 86400:
        why.append("branch younger than 3 days")
    if why:
        print(f"KEEP   {b}: " + "; ".join(why))
        continue
    print(f"DELETE {b}: Metricool copy verified ({len(copies)} file(s))")
    if not DRY:
        subprocess.run(["git", "push", "origin", "--delete", b], check=False)
