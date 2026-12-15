"""বাংলার খবর -> YouTube Shorts (code only, no AI).

Picks at most one safe local reporter story per run, renders the site's own photocard
(window.bkMakeCard on the post page), turns it into a 12 s 1080x1920 video (no music)
and uploads it with the official YouTube Data API.

  python3 bin/yt_shorts.py pick            -> prints the post id to use (or nothing)
  python3 bin/yt_shorts.py make <id>       -> work/yt/<id>/short.mp4
  python3 bin/yt_shorts.py upload <id>     -> uploads, remembers it, tells the owner
  python3 bin/yt_shorts.py login           -> Google device sign-in (owner approves on google.com/device)

Secrets (GitHub): YT_CLIENT_ID, YT_CLIENT_SECRET (OAuth client of type "TVs and Limited Input devices").
The sign-in result is kept only encrypted (key = YT_CLIENT_SECRET) in state/yt_token.enc (Actions cache).
"""
import json, os, sys, re, time, html, hashlib, subprocess, datetime, urllib.parse, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ROOT, STATE, load_json, save_json, log, http, tg, config, local_now

SITE = "https://banglarkhabor24.com"
STATE_FILE = os.path.join(STATE, "yt.json")
TOKEN_FILE = os.path.join(STATE, "yt_token.enc")
WORK = os.path.join(ROOT, "work", "yt")
SCOPE = "https://www.googleapis.com/auth/youtube"

DEFAULTS = {
    "enabled": True,
    "privacy": "public",             # Google (2026-12-02): no audit needed for public API uploads
    "max_per_day": 30,               # uploads now cost 1 unit in a separate 100/day bucket; 30 min gap is the real limit
    "min_gap_minutes": 30,
    "day_start_hour": 8, "day_end_hour": 22,
    "min_age_minutes": 20,           # give editors time to fix a fresh story first
    "max_age_hours": 10,
    "min_words": 80,
    "local_roots": [1900, 1880, 1852, 1888, 1009],   # Habiganj, Moulvibazar, Sylhet, Sunamganj, Sylhet division
    "skip_categories": [12, 27, 29, 6],             # crime, court, accident, politics
    "national_categories": [1],                     # "লিড নিউজ" = important national news (editor's pick)
    "skip_words": ["হত্যা", "খুন", "লাশ", "মরদেহ", "মৃতদেহ", "ধর্ষণ", "যৌন", "আত্মহত্যা", "আত্মহনন", "ফাঁস",
                   "সংঘর্ষ", "হামলা", "মারামারি", "ছুরি", "গুলি", "রক্তাক্ত", "অভিযোগ", "মামলা", "গ্রেপ্তার",
                   "গ্রেফতার", "আটক", "মাদক", "ইয়াবা", "গাঁজা", "চাঁদা", "দুর্নীতি", "প্রতারণা", "অপহরণ",
                   "নির্যাতন", "অপমান", "লাঞ্ছিত", "হুমকি", "সাম্প্রদায়িক", "জঙ্গি", "দুর্ঘটনা", "নিহত",
                   "মৃত্যু", "আহত", "অগ্নিকাণ্ড", "আগুন", "উত্তেজনা", "বিক্ষোভ", "ভাঙচুর",
                   "বহিষ্কার", "আন্দোলন", "গুজব", "অনুসন্ধানী", "অনিয়ম", "ঘুষ"],
    "title_skip_words": ["প্রার্থী", "নির্বাচন", "ভোট"],          # election stories stay off YouTube
    "ok_phrases": ["মাদকবিরোধী", "মাদকমুক্ত", "মাদক বিরোধী", "মাদক মুক্ত"],
    "desk_marks": ["ডেস্ক", "প্রতিনিধি নেই"],
}


def cfg():
    c = dict(DEFAULTS)
    c.update(config().get("youtube") or {})
    return c


def nfc(s):
    import unicodedata
    return unicodedata.normalize("NFC", s or "")


def strip_tags(s):
    return html.unescape(re.sub(r"<[^>]+>", " ", s or ""))


# ---------- choosing a story ----------

def local_ids(c):
    cats = http(f"{SITE}/wp-json/wp/v2/categories?per_page=100&_fields=id,parent")
    page = 2
    while len(cats) == 100 * (page - 1):
        more = http(f"{SITE}/wp-json/wp/v2/categories?per_page=100&page={page}&_fields=id,parent")
        if not more:
            break
        cats += more
        page += 1
    parent = {x["id"]: x["parent"] for x in cats}
    out = set()
    for cid in parent:
        x, seen = cid, 0
        while x and seen < 6:
            if x in c["local_roots"]:
                out.add(cid)
                break
            x, seen = parent.get(x, 0), seen + 1
    return out


def why_not(p, c, local):
    """Return a reason to skip the post, or '' if it is safe for YouTube."""
    cats = set(p.get("categories") or [])
    if not cats & local and not cats & set(c["national_categories"]):
        return "not local / not lead national"
    if cats & set(c["skip_categories"]):
        return "risky category"
    title = nfc(strip_tags(p["title"]["rendered"]))
    body = nfc(p["content"]["rendered"])
    body = nfc(strip_tags(re.split(r"আরও পড়ুন|আরো পড়ুন|রক্তদাতা|bk-promo|tg-promo|wa-promo", body)[0]))
    for w in c["title_skip_words"]:
        if nfc(w) in title:
            return f"election word {w}"
    text = title + " " + body
    for ok in c["ok_phrases"]:
        text = text.replace(nfc(ok), " ")
    for w in c["skip_words"]:
        if nfc(w) in text:
            return f"sensitive word {w}"
    if len(body.split()) < c["min_words"]:
        return "too short"
    if not p.get("featured_media"):
        return "no photo"
    return ""


def is_desk(p, c):
    """Desk news usually carries a collected photo: on YouTube it gets our own logo picture instead."""
    rep = nfc((p.get("meta") or {}).get("news_reporter", ""))
    return not rep or any(nfc(m) in rep for m in c["desk_marks"])


def pick():
    c = cfg()
    st = load_json(STATE_FILE, {"done": {}, "skipped": {}})
    if not c["enabled"] or not os.path.exists(TOKEN_FILE):
        log("yt: disabled or not signed in")
        return ""
    now = local_now()
    if not (c["day_start_hour"] <= now.hour < c["day_end_hour"]):
        return ""
    today = now.strftime("%Y-%m-%d")
    times = [v["at"] for v in st["done"].values()]
    if sum(1 for v in st["done"].values() if v.get("day") == today) >= c["max_per_day"]:
        return ""
    if times and time.time() - max(times) < c["min_gap_minutes"] * 60:
        return ""
    after = (datetime.datetime.utcnow() - datetime.timedelta(hours=c["max_age_hours"])).strftime("%Y-%m-%dT%H:%M:%S")
    posts = http(f"{SITE}/wp-json/wp/v2/posts?per_page=30&after={after}&orderby=date&order=asc"
                 "&_fields=id,date_gmt,title,content,categories,meta,featured_media,link")
    local = local_ids(c)
    for p in posts:
        pid = str(p["id"])
        if pid in st["done"] or pid in st["skipped"]:
            continue
        age = (datetime.datetime.utcnow() - datetime.datetime.fromisoformat(p["date_gmt"])).total_seconds() / 60
        if age < c["min_age_minutes"]:
            continue
        r = why_not(p, c, local)
        if r:
            st["skipped"][pid] = r
            log(f"yt: skip {pid}: {r}")
            continue
        save_json(STATE_FILE, st)
        return pid
    save_json(STATE_FILE, st)
    return ""


# ---------- video ----------

CARD_JS = r"""
const {chromium}=require('playwright');const fs=require('fs');
(async()=>{const b=await chromium.launch();const p=await b.newPage({viewport:{width:1280,height:900}});
await p.goto(process.argv[2],{waitUntil:'load',timeout:90000});
await p.waitForFunction(()=>window.bkMakeCard&&window.domtoimage,null,{timeout:60000});
if(process.argv[4]){const g='data:image/jpeg;base64,'+fs.readFileSync(process.argv[4]).toString('base64');
  await p.evaluate(g=>{let m=document.querySelector('meta[property="og:image"]');if(!m){m=document.createElement('meta');m.setAttribute('property','og:image');document.head.appendChild(m);}m.content=g;},g);}
const u=await p.evaluate(()=>window.bkMakeCard(false));
fs.writeFileSync(process.argv[3],Buffer.from(u.split(',')[1],'base64'));
const q=await b.newPage({viewport:{width:1080,height:250}});
await q.setContent(`<style>@font-face{font-family:L;src:url('https://banglarkhabor24.com/wp-content/uploads/2026/11/bk-lalsalu.ttf')}
body{margin:0;background:transparent}#bn{width:1080px;height:250px;display:flex;flex-direction:column;align-items:center;justify-content:center;font-family:L,sans-serif;color:#fff;text-align:center}
.a{background:#1877f2;border-radius:60px;padding:14px 40px 6px;font-size:54px;display:flex;align-items:center;gap:18px;box-shadow:0 6px 20px rgba(0,0,0,.45)}
.f{background:#fff;color:#1877f2;font:bold 50px Arial;width:62px;height:62px;border-radius:50%;display:flex;align-items:center;justify-content:center;margin-top:-8px}
.b{margin-top:16px;font-size:40px;color:#ffd400;text-shadow:0 2px 8px #000}</style>
<div id="bn"><div class="a"><span class="f">f</span>ফেসবুকে ফলো করুন: বাংলার খবর</div><div class="b">পুরো খবর: banglarkhabor24.com</div></div>`);
await q.evaluate(()=>document.fonts.ready);await q.waitForTimeout(500);
await (await q.$('#bn')).screenshot({path:process.argv[3].replace(/card\.png$/,'banner.png'),omitBackground:true});
await b.close();})()
.catch(e=>{console.error(e);process.exit(1)});
"""


def make(pid):
    d = os.path.join(WORK, pid)
    os.makedirs(d, exist_ok=True)
    js = os.path.join(d, "card.js")
    open(js, "w").write(CARD_JS)
    card = os.path.join(d, "card.png")
    c = cfg()
    p = http(f"{SITE}/wp-json/wp/v2/posts/{pid}?_fields=id,meta")
    args = ["node", js, f"{SITE}/news/{pid}", card]
    if is_desk(p, c):
        args.append(os.path.join(ROOT, "assets", "yt_generic.jpg"))
    subprocess.run(args, check=True, timeout=180)
    banner = os.path.join(d, "banner.png")
    sound = os.path.join(ROOT, "assets", "yt_news_sound.m4a")
    D = 12
    fc = ("[0:v]format=rgb24,split[a][b];"
          "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,gblur=sigma=40,eq=brightness=-0.25[bg];"
          f"[b]scale=w='trunc((1000+60*t/{D})/2)*2':h=-2:eval=frame:flags=lanczos[fg];"
          f"[bg][fg]overlay=x=(W-w)/2:y=(H-h)/2-120:eval=frame[m];"
          "[m][2:v]overlay=x=(W-w)/2:y=1420,fade=in:st=0:d=0.6,fade=out:st=" + str(D-1) + ":d=1,format=yuv420p[v]")
    out = os.path.join(d, "short.mp4")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-framerate", "30", "-t", str(D), "-i", card,
                    "-i", sound, "-loop", "1", "-t", str(D), "-i", banner, "-filter_complex", fc,
                    "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", "30",
                    "-c:a", "aac", "-b:a", "128k", "-t", str(D), "-movflags", "+faststart", out], check=True, timeout=300)
    return out


# ---------- Google sign-in ----------

def _key():
    sec = os.environ.get("YT_CLIENT_SECRET", "")
    if not sec:
        raise SystemExit("YT_CLIENT_SECRET নেই")
    return hashlib.sha256(("bk-yt|" + sec).encode()).hexdigest()


def save_token(refresh):
    os.makedirs(STATE, exist_ok=True)
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", "env:YT_KEY", "-out", TOKEN_FILE],
                   input=refresh.encode(), check=True, env={**os.environ, "YT_KEY": _key()})


def load_token():
    r = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-pass", "env:YT_KEY", "-in", TOKEN_FILE],
                       capture_output=True, check=True, env={**os.environ, "YT_KEY": _key()})
    return r.stdout.decode().strip()


def post_form(url, fields):
    try:
        return http(url, data=urllib.parse.urlencode(fields).encode())
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode() or "{}")


def owner(text):
    chat = os.environ.get("OWNER_CHAT_ID")
    if chat:
        try:
            tg("sendMessage", chat_id=chat, text=text, disable_web_page_preview=True)
        except Exception as e:
            log(f"yt: owner message failed: {e}")


def login():
    cid = os.environ["YT_CLIENT_ID"]
    r = post_form("https://oauth2.googleapis.com/device/code", {"client_id": cid, "scope": SCOPE})
    if "user_code" not in r:
        raise SystemExit(f"device code failed: {r.get('error')} {r.get('error_description','')}")
    url = r.get("verification_url") or r.get("verification_uri")
    msg = (f"ইউটিউব লগইন: {url} খুলুন, এই কোডটি দিন: {r['user_code']}\n"
           "তারপর আপনার ইউটিউব চ্যানেলের গুগল অ্যাকাউন্ট বেছে নিয়ে Allow চাপুন। ৩০ মিনিট সময় আছে।")
    print(msg, flush=True)
    owner(msg)
    end = time.time() + int(r.get("expires_in", 1800))
    wait = int(r.get("interval", 5))
    while time.time() < end:
        time.sleep(wait)
        t = post_form("https://oauth2.googleapis.com/token", {
            "client_id": cid, "client_secret": os.environ["YT_CLIENT_SECRET"], "device_code": r["device_code"],
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
        if t.get("refresh_token"):
            save_token(t["refresh_token"])
            ch = api("GET", "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true", token=t["access_token"])
            name = ((ch.get("items") or [{}])[0].get("snippet") or {}).get("title", "?")
            owner(f"✅ ইউটিউব লগইন হয়েছে। চ্যানেল: {name}")
            print("LOGIN OK", name)
            return
        if t.get("error") == "slow_down":
            wait += 5
        elif t.get("error") not in ("authorization_pending",):
            raise SystemExit(f"login failed: {t.get('error')}")
    raise SystemExit("login timed out")


def access_token():
    t = post_form("https://oauth2.googleapis.com/token", {
        "client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": load_token(), "grant_type": "refresh_token"})
    if "access_token" not in t:
        owner("⚠️ ইউটিউব লগইন বাতিল হয়ে গেছে। GitHub-এ youtube-shorts কাজটি login দিয়ে আবার চালান।")
        raise SystemExit(f"refresh failed: {t.get('error')}")
    return t["access_token"]


def api(method, url, body=None, token=None, headers=None, raw=None):
    h = {"Authorization": f"Bearer {token}"}
    h.update(headers or {})
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    if body is not None:
        h["Content-Type"] = "application/json; charset=UTF-8"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            txt = r.read().decode() or "{}"
            return {"_headers": dict(r.headers), **json.loads(txt)}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"YouTube {e.code}: {e.read().decode()[:500]}")


# ---------- upload ----------

def upload(pid):
    c = cfg()
    done = load_json(STATE_FILE, {"done": {}}).get("done", {})
    if pid in done:
        print("youtube: already uploaded", done[pid].get("video"))
        return done[pid].get("video")
    p = http(f"{SITE}/wp-json/wp/v2/posts/{pid}?_fields=id,title,link,excerpt")
    title = nfc(strip_tags(p["title"]["rendered"])).strip()
    link = f"{SITE}/news/{pid}"
    yt_title = (title[:88] + " #Shorts") if len(title) <= 88 else (title[:85] + "… #Shorts")
    desc = (f"{title}\n\nবিস্তারিত পড়ুন: {link}\n\n"
            "ফেসবুকে ফলো করুন: https://www.facebook.com/profile.php?id=61571558222307\n"
            "বাংলার খবর | Banglar Khabor — হবিগঞ্জ ও মাধবপুরের খবর\n"
            "টেলিগ্রাম: https://t.me/banglarkhabor24news\n\n#বাংলার_খবর #মাধবপুর #হবিগঞ্জ #news")
    meta = {"snippet": {"title": yt_title, "description": desc, "categoryId": "25", "defaultLanguage": "bn",
                        "defaultAudioLanguage": "bn", "tags": ["বাংলার খবর", "মাধবপুর", "হবিগঞ্জ", "news"]},
            "status": {"privacyStatus": c["privacy"], "selfDeclaredMadeForKids": False,
                       "containsSyntheticMedia": False}}
    path = os.path.join(WORK, pid, "short.mp4")
    size = os.path.getsize(path)
    tok = access_token()
    r = api("POST", "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
            body=meta, token=tok, headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
    loc = r["_headers"].get("Location") or r["_headers"].get("location")
    with open(path, "rb") as f:
        v = api("PUT", loc, raw=f.read(), token=tok, headers={"Content-Type": "video/mp4"})
    vid = v["id"]
    st = load_json(STATE_FILE, {"done": {}, "skipped": {}})
    st["done"][pid] = {"video": vid, "at": time.time(), "day": local_now().strftime("%Y-%m-%d")}
    save_json(STATE_FILE, st)
    real = c["privacy"]
    try:
        time.sleep(15)
        it = api("GET", f"https://www.googleapis.com/youtube/v3/videos?part=status&id={vid}", token=tok).get("items") or []
        real = it[0]["status"]["privacyStatus"] if it else real
    except Exception as e:
        log(f"yt: status check failed: {e}")
    log(f"yt: uploaded {pid} -> {vid} (asked {c['privacy']}, now {real})")
    print("PRIVACY:" + real)
    word = {"public": "পাবলিক", "private": "প্রাইভেট", "unlisted": "আনলিস্টেড"}.get(real, real)
    warn = "" if real == c["privacy"] else "\n⚠️ পাবলিক চাওয়া হয়েছিল, কিন্তু ইউটিউব এটি প্রাইভেট রেখেছে। YouTube Studio-তে দেখুন।"
    owner(f"🎬 ইউটিউব শর্টস আপলোড হয়েছে ({word}):\n{title}\nhttps://youtube.com/shorts/{vid}{warn}")
    return vid


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "pick"
    if cmd == "pick":
        print("PICK:" + pick())
    elif cmd == "make":
        print(make(sys.argv[2]))
    elif cmd == "upload":
        print(upload(sys.argv[2]))
    elif cmd == "publish-old":   # make earlier private Shorts public (videos.update, 50 units each)
        tok = access_token()
        for pid, v in load_json(STATE_FILE, {"done": {}}).get("done", {}).items():
            it = api("GET", f"https://www.googleapis.com/youtube/v3/videos?part=status&id={v['video']}", token=tok).get("items") or []
            if not it or it[0]["status"]["privacyStatus"] == "public":
                continue
            stt = dict(it[0]["status"]); stt["privacyStatus"] = "public"
            api("PUT", "https://www.googleapis.com/youtube/v3/videos?part=status", body={"id": v["video"], "status": stt}, token=tok)
            print("made public", pid, v["video"])
    elif cmd == "login":
        login()
