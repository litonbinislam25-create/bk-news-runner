"""বাংলার খবর -> TikTok (code only, no AI).

Posts the same 12 s video that yt_shorts.py made (work/yt/<id>/short.mp4) to the
বাংলার খবর TikTok account with TikTok's official Content Posting API (Direct Post).

  python3 bin/tt_post.py login          -> sends the owner a TikTok sign-in link (Telegram), waits up to 15 min
  python3 bin/tt_post.py upload <id>    -> posts work/yt/<id>/short.mp4, remembers it, tells the owner

Secrets (GitHub): TT_CLIENT_KEY, TT_CLIENT_SECRET (TikTok developer app), WP_USER + WP_APP_PASSWORD
(only to collect the one-time sign-in code that the site's /tiktok-callback/ page keeps for 15 minutes).
The sign-in result is kept only encrypted (key = TT_CLIENT_SECRET) in state/tt_token.enc (Actions cache).
Until TikTok's app review passes, TikTok only allows private (SELF_ONLY) posts.
"""
import json, os, sys, time, base64, secrets as pysecrets, hashlib, subprocess, urllib.parse, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ROOT, STATE, load_json, save_json, log, http, config, local_now
from yt_shorts import SITE, WORK, nfc, strip_tags, owner

STATE_FILE = os.path.join(STATE, "tt.json")
TOKEN_FILE = os.path.join(STATE, "tt_token.enc")
REDIRECT = SITE + "/tiktok-callback/"
SCOPES = "user.info.basic,video.publish,video.upload"
API = "https://open.tiktokapis.com/v2"
DEFAULTS = {"enabled": True, "privacy": "auto"}   # auto = public when TikTok allows it, else private


def cfg():
    c = dict(DEFAULTS)
    c.update(config().get("tiktok") or {})
    return c


def _key():
    sec = os.environ.get("TT_CLIENT_SECRET", "")
    if not sec:
        raise SystemExit("TT_CLIENT_SECRET নেই")
    return hashlib.sha256(("bk-tt|" + sec).encode()).hexdigest()


def save_token(refresh):
    os.makedirs(STATE, exist_ok=True)
    subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", "env:TT_KEY", "-out", TOKEN_FILE],
                   input=refresh.encode(), check=True, env={**os.environ, "TT_KEY": _key()})


def load_token():
    r = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-pass", "env:TT_KEY", "-in", TOKEN_FILE],
                       capture_output=True, check=True, env={**os.environ, "TT_KEY": _key()})
    return r.stdout.decode().strip()


def token_call(fields):
    fields = {"client_key": os.environ["TT_CLIENT_KEY"], "client_secret": os.environ["TT_CLIENT_SECRET"], **fields}
    req = urllib.request.Request(API + "/oauth/token/", data=urllib.parse.urlencode(fields).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode() or "{}")


def api(path, body, token):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"TikTok {e.code} {path}: {e.read().decode()[:500]}")
    err = (res.get("error") or {})
    if err.get("code") not in (None, "ok"):
        raise RuntimeError(f"TikTok {path}: {err}")
    return res.get("data") or {}


def wp_get(path):
    auth = base64.b64encode(f"{os.environ['WP_USER'].strip()}:{os.environ['WP_APP_PASSWORD'].strip()}".encode()).decode()
    return http(SITE + "/wp-json" + path, headers={"Authorization": "Basic " + auth})


def login():
    state = pysecrets.token_urlsafe(24).replace("-", "a").replace("_", "b")
    url = "https://www.tiktok.com/v2/auth/authorize/?" + urllib.parse.urlencode({
        "client_key": os.environ["TT_CLIENT_KEY"], "scope": SCOPES, "response_type": "code",
        "redirect_uri": REDIRECT, "state": state})
    msg = ("টিকটক লগইন: নিচের লিংকটি খুলুন, বাংলার খবরের টিকটক আইডি দিয়ে লগইন করে Continue/Authorize চাপুন। "
           "১৫ মিনিট সময় আছে।\n" + url)
    print("Sign-in link sent to the owner. key", hashlib.md5(state.encode()).hexdigest()[:8], flush=True)
    owner(msg)
    end = time.time() + 15 * 60
    n = 0
    while time.time() < end:
        time.sleep(10)
        res = wp_get(f"/bk/v1/tt-code?state={state}&_={int(time.time())}")
        n += 1
        if n in (1, 30):
            print("poll", n, type(res).__name__, sorted(res) if isinstance(res, dict) else str(res)[:80],
                  "last:", wp_get("/bk/v1/tt-code?state=status"), flush=True)
        code = (res or {}).get("code") if isinstance(res, dict) else None
        if not code:
            continue
        t = token_call({"code": code, "grant_type": "authorization_code", "redirect_uri": REDIRECT})
        if not t.get("refresh_token"):
            raise SystemExit(f"TikTok token failed: {t.get('error')} {t.get('error_description', '')}")
        miss = [s for s in SCOPES.split(",") if s not in (t.get("scope") or "")]
        save_token(t["refresh_token"])
        name = "?"
        try:
            req = urllib.request.Request(API + "/user/info/?fields=display_name",
                                         headers={"Authorization": f"Bearer {t['access_token']}"})
            with urllib.request.urlopen(req, timeout=60) as r:
                name = json.loads(r.read().decode())["data"]["user"]["display_name"]
        except Exception as e:
            log(f"tt: user info failed: {e}")
        owner(f"✅ টিকটক লগইন হয়েছে। আইডি: {name}" + (f"\n⚠️ এই অনুমতিগুলো দেওয়া হয়নি: {', '.join(miss)}" if miss else ""))
        print("LOGIN OK", name)
        return
    raise SystemExit("login timed out")


def access_token():
    t = token_call({"grant_type": "refresh_token", "refresh_token": load_token()})
    if "access_token" not in t:
        owner("⚠️ টিকটক লগইন বাতিল হয়ে গেছে। GitHub-এ youtube-shorts কাজটি tiktok-login দিয়ে আবার চালান।")
        raise SystemExit(f"TikTok refresh failed: {t.get('error')}")
    if t.get("refresh_token"):
        save_token(t["refresh_token"])           # TikTok may rotate it
    return t["access_token"]


def upload(pid):
    c = cfg()
    if not c["enabled"] or not os.path.exists(TOKEN_FILE):
        print("tiktok: not set up, skipped")
        return ""
    st = load_json(STATE_FILE, {"done": {}})
    if pid in st["done"]:
        print("tiktok: already posted")
        return st["done"][pid]["publish_id"]
    path = os.path.join(WORK, pid, "short.mp4")
    size = os.path.getsize(path)
    p = http(f"{SITE}/wp-json/wp/v2/posts/{pid}?_fields=id,title")
    title = nfc(strip_tags(p["title"]["rendered"])).strip()
    caption = (f"{title}\n\nবিস্তারিত: banglarkhabor24.com/news/{pid}\n"
               "#বাংলার_খবর #মাধবপুর #হবিগঞ্জ #news #bangladesh")
    tok = access_token()
    info = api("/post/publish/creator_info/query/", {}, tok)
    opts = info.get("privacy_level_options") or ["SELF_ONLY"]
    want = "PUBLIC_TO_EVERYONE" if c["privacy"] in ("auto", "public") else "SELF_ONLY"
    privacy = want if want in opts else "SELF_ONLY"
    try:
        init = api("/post/publish/video/init/", {
            "post_info": {"title": caption[:2100], "privacy_level": privacy, "disable_duet": False,
                          "disable_comment": bool(info.get("comment_disabled")), "disable_stitch": False,
                          "video_cover_timestamp_ms": 2500},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size, "total_chunk_count": 1}}, tok)
    except RuntimeError as e:
        if "unaudited_client_can_only_post_to_private_accounts" in str(e):
            if not st.get("told_private"):
                owner("ℹ️ টিকটক: অডিট পাস হওয়ার আগে টিকটক শুধু প্রাইভেট অ্যাকাউন্টে পোস্ট করতে দেয়। "
                      "তাই আপাতত টিকটক পোস্ট বন্ধ আছে, ইউটিউব চলছে।")
                st["told_private"] = True
                save_json(STATE_FILE, st)
            print("tiktok: waiting for TikTok's app review (account is public)")
            return ""
        raise
    with open(path, "rb") as f:
        req = urllib.request.Request(init["upload_url"], data=f.read(), method="PUT", headers={
            "Content-Type": "video/mp4", "Content-Length": str(size), "Content-Range": f"bytes 0-{size-1}/{size}"})
    urllib.request.urlopen(req, timeout=300).read()
    pub = init["publish_id"]
    status = "?"
    for _ in range(30):
        time.sleep(10)
        status = api("/post/publish/status/fetch/", {"publish_id": pub}, tok).get("status", "?")
        if status in ("PUBLISH_COMPLETE", "FAILED"):
            break
    if status == "FAILED":
        raise RuntimeError("TikTok publish failed")
    st["done"][pid] = {"publish_id": pub, "at": time.time(), "day": local_now().strftime("%Y-%m-%d"), "privacy": privacy}
    save_json(STATE_FILE, st)
    log(f"tt: posted {pid} -> {pub} ({privacy}, {status})")
    owner(f"🎵 টিকটকে পোস্ট হয়েছে ({'পাবলিক' if privacy == 'PUBLIC_TO_EVERYONE' else 'প্রাইভেট'}):\n{title}")
    return pub


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "login":
        login()
    elif cmd == "upload":
        print(upload(sys.argv[2]))
