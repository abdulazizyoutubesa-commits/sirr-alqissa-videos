"""Publish queued videos to the سرّ القصة YouTube channel with the YouTube Data API.

Runs in GitHub Actions (.github/workflows/youtube-publish.yml). The daily tasks add one JSON
file per video to yt-jobs/pending/ and push to main; this script uploads each one, sets the
custom thumbnail, the AI ("altered or synthetic content") disclosure, "not made for kids", and
schedules it with publishAt. Results go to yt-jobs/done/<job>.json (video id + URL).

Job file fields:
  id            unique job id, e.g. "20261221-long"        (required)
  video_url     public URL of the mp4                       (required)
  title         ≤100 chars                                  (required)
  description   text; "{URL:<job id>}" is replaced by that job's YouTube URL once it is done
  tags          list of strings
  category_id   default "24" (Entertainment)
  publish_at    ISO 8601 with offset, e.g. "2026-12-21T16:00:00+03:00"; past/empty = publish now
  thumb_url     public URL of a jpg/png (optional; ≤2 MB, recompressed if larger)
  after         job id that must be done first (e.g. the Short waits for the long video)
  upload_after  ISO 8601 with offset (optional): the job stays pending until this time, so a backlog
                is spread over several days and never eats one day's upload quota
  language      default "ar"
  notify        default true

Secrets (repo Settings → Secrets and variables → Actions):
  YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN  — OAuth client in Google "Personal" mode
Variable/constant: EXPECTED_CHANNEL — refuse to upload anywhere else.
"""
import datetime, io, json, os, pathlib, sys, tempfile, time, urllib.request

EXPECTED_CHANNEL = "UCoKEcdkT2txjZjna7DTuo6g"   # سرّ القصة
ROOT = pathlib.Path(__file__).resolve().parent.parent
PENDING, DONE, FAILED = (ROOT / "yt-jobs" / d for d in ("pending", "done", "failed"))
MAX_ATTEMPTS = 4
UA = {"User-Agent": "SirrAlqissaPublisher/1.0"}


def log(*a):
    print(*a, flush=True)


def creds():
    cid, sec, rt = (os.environ.get(k, "").strip() for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"))
    if not (cid and sec and rt):
        return None
    from google.oauth2.credentials import Credentials
    return Credentials(None, refresh_token=rt, client_id=cid, client_secret=sec,
                       token_uri="https://oauth2.googleapis.com/token",
                       scopes=["https://www.googleapis.com/auth/youtube.upload",
                               "https://www.googleapis.com/auth/youtube"])


def download(url, suffix):
    fd, path = tempfile.mkstemp(suffix=suffix)
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r, os.fdopen(fd, "wb") as f:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)
    return path


def small_thumb(path):
    if os.path.getsize(path) <= 2_000_000:
        return path
    from PIL import Image
    im = Image.open(path).convert("RGB")
    im.thumbnail((1280, 720))
    out = path + ".jpg"
    q = 90
    while True:
        im.save(out, "JPEG", quality=q)
        if os.path.getsize(out) <= 2_000_000 or q <= 50:
            return out
        q -= 10


def done_url(job_id):
    p = DONE / f"{job_id}.json"
    return json.loads(p.read_text(encoding="utf-8")).get("url") if p.exists() else None


def fill_links(text):
    import re
    def rep(m):
        u = done_url(m.group(1))
        if u is None:
            raise LookupError(m.group(1))
        return u
    return re.sub(r"\{URL:([A-Za-z0-9_.-]+)\}", rep, text or "")


def upload(yt, job):
    from googleapiclient.http import MediaFileUpload
    now = datetime.datetime.now(datetime.timezone.utc)
    status = {"selfDeclaredMadeForKids": False, "containsSyntheticMedia": True,
              "embeddable": True, "license": "youtube", "privacyStatus": "public"}
    pa = job.get("publish_at")
    if pa:
        t = datetime.datetime.fromisoformat(pa)
        if t.tzinfo is None:
            t = t.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=3)))
        if t > now + datetime.timedelta(minutes=10):
            status["privacyStatus"] = "private"
            status["publishAt"] = t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    body = {"snippet": {"title": job["title"][:100], "description": fill_links(job.get("description"))[:5000],
                        "tags": job.get("tags") or [], "categoryId": str(job.get("category_id") or "24"),
                        "defaultLanguage": job.get("language", "ar"), "defaultAudioLanguage": job.get("language", "ar")},
            "status": status}
    vid_path = download(job["video_url"], ".mp4")
    log(f"  downloaded {os.path.getsize(vid_path):,} bytes")
    req = yt.videos().insert(part="snippet,status", body=body, notifySubscribers=bool(job.get("notify", True)),
                             media_body=MediaFileUpload(vid_path, mimetype="video/mp4", chunksize=8 << 20, resumable=True))
    resp = None
    while resp is None:
        st, resp = req.next_chunk()
        if st:
            log(f"  upload {int(st.progress() * 100)}%")
    vid = resp["id"]
    os.remove(vid_path)
    result = {"job": job["id"], "video_id": vid, "url": f"https://www.youtube.com/watch?v={vid}",
              "privacy": resp.get("status", {}).get("privacyStatus"), "publish_at": status.get("publishAt"),
              "uploaded_at": now.isoformat(), "thumbnail": None,
              "ai_disclosure": resp.get("status", {}).get("containsSyntheticMedia")}
    # write the result before the thumbnail, so a later failure can never cause a second upload
    (DONE / f"{job['id']}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if job.get("thumb_url"):
        try:
            tp = small_thumb(download(job["thumb_url"], ".jpg"))
            time.sleep(5)
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(tp, mimetype="image/jpeg")).execute()
            result["thumbnail"] = "set"
        except Exception as e:  # the video is up; record the thumbnail problem only
            result["thumbnail"] = f"failed: {e}"[:500]
        (DONE / f"{job['id']}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main():
    for d in (PENDING, DONE, FAILED):
        d.mkdir(parents=True, exist_ok=True)
    jobs = sorted(PENDING.glob("*.json"))
    if not jobs:
        log("no pending jobs")
        return
    c = creds()
    if c is None:
        log("::warning::YouTube secrets are not set yet (YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN); "
            f"{len(jobs)} job(s) stay pending and will be uploaded on the next run after the secrets are added.")
        return
    from googleapiclient.discovery import build
    yt = build("youtube", "v3", credentials=c, cache_discovery=False)
    me = yt.channels().list(part="id,snippet", mine=True).execute().get("items", [])
    ids = [i["id"] for i in me]
    log("authorized channel(s):", [(i["id"], i["snippet"]["title"]) for i in me])
    if EXPECTED_CHANNEL not in ids:
        log(f"::error::The token is not for the سرّ القصة channel ({EXPECTED_CHANNEL}); nothing uploaded.")
        sys.exit(1)
    if "--check" in sys.argv:
        return
    for p in jobs:
        job = json.loads(p.read_text(encoding="utf-8"))
        jid = job.get("id") or p.stem
        job["id"] = jid
        if (DONE / f"{jid}.json").exists():
            log(f"{jid}: already done, removing duplicate pending file")
            p.unlink()
            continue
        ua = job.get("upload_after")
        if ua:
            t = datetime.datetime.fromisoformat(ua)
            if t.tzinfo is None:
                t = t.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=3)))
            if datetime.datetime.now(datetime.timezone.utc) < t:
                log(f"{jid}: held until {ua}")
                continue
        if job.get("after") and not (DONE / f"{job['after']}.json").exists():
            log(f"{jid}: waiting for {job['after']}")
            continue
        log(f"{jid}: uploading '{job.get('title')}'")
        try:
            r = upload(yt, job)
            log(f"{jid}: OK {r['url']} privacy={r['privacy']} publishAt={r['publish_at']} thumb={r['thumbnail']}")
            p.unlink()
        except LookupError as e:
            log(f"{jid}: description links to {e} which is not done yet; retry later")
        except Exception as e:
            if any(k in str(e) for k in ("quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded")):
                # daily quota / upload limit: not the job's fault; keep it pending and try next run
                log(f"::warning::{jid}: YouTube quota/limit reached, will retry on a later run: {str(e)[:300]}")
                break
            job["attempts"] = int(job.get("attempts", 0)) + 1
            job["last_error"] = str(e)[:800]
            log(f"::warning::{jid}: attempt {job['attempts']} failed: {job['last_error']}")
            if job["attempts"] >= MAX_ATTEMPTS:
                (FAILED / p.name).write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
                p.unlink()
            else:
                p.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(20)  # be gentle between uploads


if __name__ == "__main__":
    main()
