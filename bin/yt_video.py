"""বাংলার খবর -> YouTube: uploads the finished news videos made in the "নিউজ ভিডিও এডিটিং" project.

Each video arrives as its own branch  ytq/<YYYYmmdd-HHMM>-<slug>  holding
  job/meta.json   {"kind": "full"|"short"|"thumb"|"channel", "title", "description", "tags": [...],
                   "channel_ok": true only for safe stories, "tg_summary": optional channel caption text,
                   "publish_at": optional "2026-12-30T10:30:00+06:00"; uploaded now as private, YouTube makes it public then}
  job/video.mp4   1920x1080 (full) or 1080x1920 under 60 s (short)
                  over GitHub's 100 MB file limit: job/video.mp4.part00, .part01 ... (joined here in name order)
  job/thumb.jpg   optional, full videos only
The workflow youtube-video runs on every push to ytq/** and every 3 hours. Oldest branch first.
After a good upload the branch is deleted and the link goes to the owner's Telegram;
a full video with channel_ok=true is also posted (45 MB copy, thumbnail, caption) to the public channel.
When the day's quota is used up the rest stay queued for the next run (no message).
Sign-in is shared with youtube-shorts (state/yt_token.enc), nothing is stored here.

  python3 bin/yt_video.py queue
"""
import json, os, sys, time, subprocess, uuid, html
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ROOT, STATE, load_json, save_json, log, config, local_now, http, secrets
import yt_shorts as Y

STATE_FILE = os.path.join(STATE, "ytv.json")
RESULT = os.path.join(ROOT, "work", "ytv_result.txt")   # published to branch ytv-log by the workflow (no secrets)


def note(line):
    os.makedirs(os.path.dirname(RESULT), exist_ok=True)
    with open(RESULT, "a", encoding="utf-8") as f:
        f.write(f"{local_now().strftime('%Y-%m-%d %H:%M')} {line}\n")
    log("ytv: " + line)


def fit_jpeg(src, portrait):
    """YouTube wants a JPEG under 2 MB; 1280x720 (or 720x1280 for a reel)."""
    out = src + ".yt.jpg"
    size = "720:1280" if portrait else "1280:720"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vf",
                    f"scale={size}:force_original_aspect_ratio=increase,crop={size}", "-q:v", "3", out], check=True)
    return out


def set_thumb(vid, path, portrait, tok):
    """Returns '' on success, else YouTube's own reason."""
    try:
        img = open(fit_jpeg(path, portrait), "rb").read()
        Y.api("POST", f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={vid}&uploadType=media",
              raw=img, token=tok, headers={"Content-Type": "image/jpeg", "Content-Length": str(len(img))})
        return ""
    except Exception as e:
        return str(e)[:400]


def probe(path, what):
    return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0" if what != "duration" else "v:0",
                           "-show_entries", f"stream={what}" if what != "duration" else "format=duration",
                           "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip().split(",")[0]


def channel_video(d, m, yt_link):
    """Full video -> public Telegram channel (bot uploads are capped at 50 MB, so a 45 MB copy is made).
    OWNER RULE (wp_publish.py): nothing risky goes to the channel; only meta channel_ok=true is posted."""
    ch = config().get("telegram_channel")
    if not ch or not m.get("channel_ok"):
        note(f"CHANNEL skip (channel_ok={m.get('channel_ok')})")
        return
    src = os.path.join(d, "video.mp4")
    dur = float(probe(src, "duration") or 0) or 1
    small = os.path.join(d, "tg.mp4")
    vb = max(600, int(45 * 8 * 1000 / dur) - 140)   # kbit/s
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-c:v", "libx264", "-preset", "veryfast",
                    "-b:v", f"{vb}k", "-maxrate", f"{int(vb*1.2)}k", "-bufsize", f"{vb*2}k", "-vf", "scale=-2:720",
                    "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", small], check=True, timeout=1800)
    th = os.path.join(d, "thumb.jpg")
    tsmall = os.path.join(d, "tg_thumb.jpg")
    if os.path.exists(th):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", th, "-vf", "scale=320:-2", "-q:v", "4", tsmall], check=True)
    esc = html.escape
    summary = (m.get("tg_summary") or m["description"].split("\n\n")[0]).strip()
    cap = (f"<b>{esc(m['title'])}</b>\n\n{esc(summary)}"[:820] +
           f"\n\n▶️ ইউটিউবে দেখুন: {yt_link}\n🌐 https://banglarkhabor24.com")
    tok = secrets()["telegram_bot_token"]
    b = uuid.uuid4().hex
    parts = []
    fields = {"chat_id": ch, "caption": cap, "parse_mode": "HTML", "supports_streaming": "true",
              "width": probe(small, "width"), "height": probe(small, "height"), "duration": str(int(dur))}
    for k, v in fields.items():
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    files = [("video", small, "video/mp4")] + ([("thumbnail", tsmall, "image/jpeg")] if os.path.exists(tsmall) else [])
    for k, f, ct in files:
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{os.path.basename(f)}"\r\n'
                     f'Content-Type: {ct}\r\n\r\n'.encode() + open(f, "rb").read() + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    res = http(f"https://api.telegram.org/bot{tok}/sendVideo", data=b"".join(parts),
               headers={"Content-Type": f"multipart/form-data; boundary={b}"}, timeout=600)
    note(f"CHANNEL posted msg {res.get('result', {}).get('message_id')} ({os.path.getsize(small)//1000000} MB)")


def thumb_hint(err):
    if "forbidden" in err.lower() or "permission" in err.lower() or " 403" in err:
        return ("\nকারণ সম্ভবত: চ্যানেলের ফোন যাচাই করা নেই। https://www.youtube.com/verify খুলে ফোন নম্বর দিয়ে "
                "যাচাই করুন (এক মিনিটের কাজ), তারপর আমাকে জানান।")
    return ""
WORK = os.path.join(ROOT, "work", "ytq")
DEFAULTS = {"enabled": True, "max_per_day": 6}


def cfg():
    c = dict(DEFAULTS)
    c.update((config().get("youtube_video") or {}))
    return c


def git(*a, check=True):
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=check).stdout


def branches():
    out = git("ls-remote", "--heads", "origin", "refs/heads/ytq/*")
    return sorted(l.split("refs/heads/")[1] for l in out.splitlines() if "refs/heads/" in l)


class Quota(Exception):
    pass


def join_parts(d):
    """video.mp4.part00, .part01 ... -> video.mp4 (parts are removed to save disk)."""
    parts = sorted(f for f in os.listdir(d) if f.startswith("video.mp4.part"))
    if not parts:
        return
    with open(os.path.join(d, "video.mp4"), "wb") as out:
        for f in parts:
            with open(os.path.join(d, f), "rb") as src:
                out.write(src.read())
            os.remove(os.path.join(d, f))


def upload_one(br):
    d = os.path.join(WORK, br.replace("/", "_"))
    os.makedirs(d, exist_ok=True)
    git("fetch", "--depth", "1", "origin", f"refs/heads/{br}:refs/remotes/origin/{br}")
    names = git("ls-tree", "--name-only", f"origin/{br}", "job/").split()
    for f in names:
        r = subprocess.run(["git", "show", f"origin/{br}:{f}"], cwd=ROOT, capture_output=True)
        if r.returncode == 0:
            open(os.path.join(d, os.path.basename(f)), "wb").write(r.stdout)
    join_parts(d)
    m = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
    if m.get("kind") == "thumb":
        return thumb_job(br, d, m)
    if m.get("kind") == "channel":            # post an already uploaded full video to the channel
        channel_video(d, m, m["yt_link"])
        git("push", "origin", "--delete", br, check=False)
        return "channel"
    short = m.get("kind") == "short"
    title = m["title"].strip()
    if short and "#Shorts" not in title:
        title = title[:90] + " #Shorts"
    title = title[:100]
    meta = {"snippet": {"title": title, "description": m["description"][:4900], "categoryId": "25",
                        "defaultLanguage": "bn", "defaultAudioLanguage": "bn", "tags": m.get("tags", [])[:15]},
            "status": {"privacyStatus": Y.cfg()["privacy"], "selfDeclaredMadeForKids": False,
                       "containsSyntheticMedia": False}}
    when = None
    if m.get("publish_at"):                   # YouTube's own scheduling: must be private + publishAt in the future
        when = datetime.fromisoformat(m["publish_at"])
        if when.timestamp() > time.time() + 120:
            meta["status"].update(privacyStatus="private",
                                  publishAt=when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        else:
            when = None                       # time already passed: publish now
    path = os.path.join(d, "video.mp4")
    tok = Y.access_token()
    try:
        r = Y.api("POST", "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                  body=meta, token=tok, headers={"X-Upload-Content-Type": "video/mp4",
                                                 "X-Upload-Content-Length": str(os.path.getsize(path))})
    except RuntimeError as e:
        if "quota" in str(e).lower() or "uploadLimitExceeded" in str(e):
            raise Quota(str(e))
        raise
    loc = r["_headers"].get("Location") or r["_headers"].get("location")
    with open(path, "rb") as f:
        vid = Y.api("PUT", loc, raw=f.read(), token=tok, headers={"Content-Type": "video/mp4"})["id"]
    th = os.path.join(d, "thumb.jpg")
    if os.path.exists(th):
        err = set_thumb(vid, th, short, tok)
        note(f"THUMB {vid} {'OK' if not err else 'FAIL ' + err}")
        if err:
            Y.owner(f"⚠️ থাম্বনেইল বসানো যায়নি ({vid}).{thumb_hint(err)}")
    real, sched = meta["status"]["privacyStatus"], ""
    try:
        time.sleep(10)
        it = Y.api("GET", f"https://www.googleapis.com/youtube/v3/videos?part=status&id={vid}", token=tok).get("items") or []
        real = it[0]["status"]["privacyStatus"] if it else real
        sched = it[0]["status"].get("publishAt", "") if it else ""
    except Exception as e:
        log(f"ytv: status check failed: {e}")
    link = f"https://youtube.com/shorts/{vid}" if short else f"https://youtu.be/{vid}"
    word = {"public": "পাবলিক", "private": "প্রাইভেট", "unlisted": "আনলিস্টেড"}.get(real, real)
    if when:
        at = when.astimezone(timezone(timedelta(hours=6))).strftime("%d-%m-%Y %H:%M")
        word = f"{at} এ নিজে থেকে পাবলিক হবে" if sched else f"⚠️ {at} এর শিডিউল বসেনি, এখন {word}"
    Y.owner(f"🎬 ইউটিউবে {'রিলস' if short else 'ফুল ভিডিও'} আপলোড হয়েছে ({word}):\n{m['title']}\n{link}")
    note(f"UPLOAD {br} {vid} {real}" + (f" publishAt={sched or 'NOT SET'}" if when else ""))
    if not short:
        try:
            channel_video(d, m, link)
        except Exception as e:
            note(f"CHANNEL FAIL {str(e)[:300]}")
            Y.owner(f"⚠️ টেলিগ্রাম চ্যানেলে ফুল ভিডিও পোস্ট হয়নি: {m['title']}\n{str(e)[:200]}")
    git("push", "origin", "--delete", br, check=False)
    return vid


def uploads(tok, n=25):
    ch = Y.api("GET", "https://www.googleapis.com/youtube/v3/channels?part=contentDetails,status&mine=true", token=tok)
    it = (ch.get("items") or [{}])[0]
    note(f"CHANNEL status={json.dumps(it.get('status', {}), ensure_ascii=False)}")
    pl = it["contentDetails"]["relatedPlaylists"]["uploads"]
    r = Y.api("GET", f"https://www.googleapis.com/youtube/v3/playlistItems?part=snippet&maxResults={n}&playlistId={pl}", token=tok)
    return [(x["snippet"]["resourceId"]["videoId"], x["snippet"]["title"]) for x in r.get("items", [])]


def thumb_job(br, d, m):
    """kind=thumb: set thumbnails on videos already uploaded, found by the start of their title."""
    tok = Y.access_token()
    vids = uploads(tok)
    msgs = []
    for t in m["targets"]:
        hit = [v for v in vids if v[1].startswith(t["title_starts"])]
        if not hit:
            note(f"THUMB-FIX not found: {t['title_starts']}")
            msgs.append(f"❓ পাওয়া যায়নি: {t['title_starts']}")
            continue
        vid = hit[0][0]
        err = set_thumb(vid, os.path.join(d, t["file"]), t.get("portrait", False), tok)
        note(f"THUMB-FIX {vid} {'OK' if not err else 'FAIL ' + err}")
        msgs.append(("✅ থাম্বনেইল বসেছে: " if not err else "⚠️ বসেনি: ") + f"https://youtu.be/{vid}" + ("" if not err else thumb_hint(err)))
    Y.owner("\n".join(msgs))
    git("push", "origin", "--delete", br, check=False)
    return "thumb"


def queue():
    c = cfg()
    st = load_json(STATE_FILE, {"done": {}})
    if not c["enabled"]:
        return
    if not os.path.exists(Y.TOKEN_FILE):
        Y.owner("⚠️ ইউটিউব লগইন পাওয়া যায়নি। GitHub-এ youtube-shorts কাজটি login দিয়ে চালান।")
        return
    today = local_now().strftime("%Y-%m-%d")
    for br in branches():
        if sum(1 for v in st["done"].values() if v.get("day") == today) >= c["max_per_day"]:
            log("ytv: daily limit reached, rest stays queued")
            break
        if br in st["done"]:
            git("push", "origin", "--delete", br, check=False)
            continue
        try:
            vid = upload_one(br)
        except Quota as e:
            log(f"ytv: quota used up, {br} waits: {e}")
            break
        except Exception as e:
            note(f"FAIL {br} {str(e)[:400]}")
            Y.owner(f"⚠️ ইউটিউব আপলোডে সমস্যা ({br}): {str(e)[:300]}")
            break
        st["done"][br] = {"video": vid, "at": time.time(), "day": today}
        save_json(STATE_FILE, st)
        log(f"ytv: {br} -> {vid}")


if __name__ == "__main__":
    if (sys.argv[1] if len(sys.argv) > 1 else "queue") == "queue":
        queue()
