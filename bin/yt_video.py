"""বাংলার খবর -> YouTube: uploads the finished news videos made in the "নিউজ ভিডিও এডিটিং" project.

Each video arrives as its own branch  ytq/<YYYYmmdd-HHMM>-<slug>  holding
  job/meta.json   {"kind": "full"|"short", "title", "description", "tags": [...]}
  job/video.mp4   1920x1080 (full) or 1080x1920 under 60 s (short)
  job/thumb.jpg   optional, full videos only
The workflow youtube-video runs on every push to ytq/** and every 3 hours. Oldest branch first.
After a good upload the branch is deleted and the link goes to the owner's Telegram.
When the day's quota is used up the rest stay queued for the next run (no message).
Sign-in is shared with youtube-shorts (state/yt_token.enc), nothing is stored here.

  python3 bin/yt_video.py queue
"""
import json, os, sys, time, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ROOT, STATE, load_json, save_json, log, config, local_now
import yt_shorts as Y

STATE_FILE = os.path.join(STATE, "ytv.json")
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


def upload_one(br):
    d = os.path.join(WORK, br.replace("/", "_"))
    os.makedirs(d, exist_ok=True)
    git("fetch", "--depth", "1", "origin", f"refs/heads/{br}:refs/remotes/origin/{br}")
    for f in ("meta.json", "video.mp4", "thumb.jpg"):
        r = subprocess.run(["git", "show", f"origin/{br}:job/{f}"], cwd=ROOT, capture_output=True)
        if r.returncode == 0:
            open(os.path.join(d, f), "wb").write(r.stdout)
    m = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
    short = m.get("kind") == "short"
    title = m["title"].strip()
    if short and "#Shorts" not in title:
        title = title[:90] + " #Shorts"
    title = title[:100]
    meta = {"snippet": {"title": title, "description": m["description"][:4900], "categoryId": "25",
                        "defaultLanguage": "bn", "defaultAudioLanguage": "bn", "tags": m.get("tags", [])[:15]},
            "status": {"privacyStatus": Y.cfg()["privacy"], "selfDeclaredMadeForKids": False,
                       "containsSyntheticMedia": False}}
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
    if not short and os.path.exists(th):
        try:
            Y.api("POST", f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={vid}",
                  raw=open(th, "rb").read(), token=tok, headers={"Content-Type": "image/jpeg"})
        except Exception as e:
            log(f"ytv: thumbnail failed {vid}: {e}")
            Y.owner(f"⚠️ থাম্বনেইল বসানো যায়নি ({vid}). YouTube Studio-তে হাতে দিন।")
    real = meta["status"]["privacyStatus"]
    try:
        time.sleep(10)
        it = Y.api("GET", f"https://www.googleapis.com/youtube/v3/videos?part=status&id={vid}", token=tok).get("items") or []
        real = it[0]["status"]["privacyStatus"] if it else real
    except Exception as e:
        log(f"ytv: status check failed: {e}")
    link = f"https://youtube.com/shorts/{vid}" if short else f"https://youtu.be/{vid}"
    word = {"public": "পাবলিক", "private": "প্রাইভেট", "unlisted": "আনলিস্টেড"}.get(real, real)
    Y.owner(f"🎬 ইউটিউবে {'রিলস' if short else 'ফুল ভিডিও'} আপলোড হয়েছে ({word}):\n{m['title']}\n{link}")
    git("push", "origin", "--delete", br, check=False)
    return vid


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
            log(f"ytv: {br} failed: {e}")
            Y.owner(f"⚠️ ইউটিউব আপলোডে সমস্যা ({br}): {str(e)[:300]}")
            break
        st["done"][br] = {"video": vid, "at": time.time(), "day": today}
        save_json(STATE_FILE, st)
        log(f"ytv: {br} -> {vid}")


if __name__ == "__main__":
    if (sys.argv[1] if len(sys.argv) > 1 else "queue") == "queue":
        queue()
