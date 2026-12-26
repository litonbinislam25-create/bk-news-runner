# daily.py build  [YYYY-MM-DD]  -> builds the edition in work/<date>/, makes PDF, sends it to the owner on Telegram with 2 buttons
# daily.py publish YYYY-MM-DD   -> uploads work/<date>/up/* to the e-paper site, creates one post per page, tells the owner
# daily.py png     YYYY-MM-DD   -> sends the page PNGs of a built edition to the owner's Telegram again (publish does this by itself)
# Code only, except ext_fill.py (outside news rewritten by a small Claude call). Secrets come from env: TELEGRAM_BOT_TOKEN, OWNER_CHAT_ID, EPAPER_USER, EPAPER_APP_PASSWORD.
import sys, os, json, glob, base64, subprocess, datetime as dt, urllib.request, urllib.parse, xmlrpc.client, time, re
HERE = os.path.dirname(os.path.abspath(__file__)); WORK = os.path.join(HERE, 'work')
EP = 'https://banglarkhabor24.com/epaper'
DH = dt.timezone(dt.timedelta(hours=6))
UA = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36', 'Accept': '*/*'}
bn = lambda s: re.sub(r'\d', lambda m: '০১২৩৪৫৬৭৮৯'[int(m.group())], str(s))


def req(url, data=None, headers=None, method=None, timeout=180):
    for i in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers={**UA, **(headers or {})}, method=method), timeout=timeout) as r:
                return json.loads(r.read() or b'null')
        except urllib.error.HTTPError as e:
            if e.code < 500 or i == 4: raise RuntimeError(f'{url} -> {e.code} {e.read()[:300]}')
        except Exception as ex:
            print('retry', url.rsplit('/', 1)[1][:40], type(ex).__name__, str(ex)[:80], flush=True)
            if i == 4: raise
        time.sleep(10 * (i + 1))


MIME = {'.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg'}


def tg(method, files=None, timeout=180, **p):
    tok = os.environ['TELEGRAM_BOT_TOKEN'].strip()
    url = f'https://api.telegram.org/bot{tok}/{method}'
    if not files:
        data = urllib.parse.urlencode({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in p.items()}).encode()
        return req(url, data)
    bnd = '----bk' + str(time.time_ns()); body = b''
    for k, v in p.items():
        v = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        body += f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, path in files.items():
        body += f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"; filename="{os.path.basename(path)}"\r\nContent-Type: {MIME.get(os.path.splitext(path)[1], "application/octet-stream")}\r\n\r\n'.encode() + open(path, 'rb').read() + b'\r\n'
    body += f'--{bnd}--\r\n'.encode()
    return req(url, body, {'Content-Type': f'multipart/form-data; boundary={bnd}'}, timeout=timeout)


def owner(): return os.environ['OWNER_CHAT_ID'].strip()


def build(day):
    E = os.path.join(WORK, day); os.makedirs(E, exist_ok=True)
    py = [sys.executable]
    D = dt.date.fromisoformat(day); M = ['জানুয়ারি', 'ফেব্রুয়ারি', 'মার্চ', 'এপ্রিল', 'মে', 'জুন', 'জুলাই', 'আগস্ট', 'সেপ্টেম্বর', 'অক্টোবর', 'নভেম্বর', 'ডিসেম্বর']
    dbn = lambda x: f'{bn(x.day)} {M[x.month - 1]}'
    again = os.environ.get('EP_UNTIL_NOW') == '1'
    if os.environ.get('NO_TELEGRAM') != '1':
        tg('sendMessage', chat_id=owner(), text=f'🛠 {dbn(D)}-এর ই-পেপার ({dbn(D - dt.timedelta(days=1))}-এর খবর দিয়ে) ' + ('আবার ' if again else '') + 'বানানো শুরু করলাম। তৈরি হলে চেক করার জন্য এখানে পাঠাবো।')
    subprocess.run(py + [os.path.join(HERE, 'auto_fetch.py'), E, day], check=True)
    plan = json.load(open(f'{E}/plan.json'))
    subprocess.run(['node', os.path.join(HERE, 'build.js'), E], check=True, env={**os.environ, 'MG': '80'})
    subprocess.run(py + [os.path.join(HERE, 'crops.py'), E], check=True)
    from PIL import Image
    pages = sorted(glob.glob(f'{E}/out/*-p*.jpg'), key=lambda f: int(f.rsplit('-p', 1)[1][:-4]))
    ims = [Image.open(f).convert('RGB').resize((1684, 2380)) for f in pages]
    pdf = f'{E}/epaper-{plan["date"].replace(".", "-")}.pdf'
    ims[0].save(pdf, save_all=True, append_images=ims[1:], resolution=150, quality=80)
    cap = open(f'{E}/caption.txt').read()
    kb = {'inline_keyboard': [[{'text': '✅ সবকিছু ঠিক আছে, পাবলিশ করো', 'callback_data': f'ep:pub:{day}'}],
                              [{'text': '✏️ কিছু ভুল আছে, সংশোধনের জন্য Claude-এ পাঠাচ্ছি', 'callback_data': f'ep:hold:{day}'}]]}
    nn = plan.get('nnews', 0); short = max(1, 22 - nn)
    if plan.get('next'): cap = f"ℹ️ আমাদের {bn(nn)}টি নিউজের সঙ্গে বাইরের সাইট থেকে {bn(plan['next'])}টি নিউজ নিজের ভাষায় লিখে (সূত্রসহ) যোগ করেছি।\n\n" + cap
    if len(pages) < 8:  # owner: few news -> fewer pages; tell how many more news are needed for 8 pages
        kb['inline_keyboard'].insert(1, [{'text': '🔄 নিউজ আপলোড করেছি, আবার বানাও', 'callback_data': f'ep:re:{day}'}])
        cap = (f'⚠️ আজ {bn(nn)}টি নিউজ ছিল, তা দিয়ে {bn(len(pages))} পাতা হয়েছে। ৮ পাতা করতে আরও প্রায় {bn(short)}টি নিউজ আপলোড করুন, '
               'তারপর "আবার বানাও" বাটনে চাপ দিন।\n\n') + cap
    if os.environ.get('NO_TELEGRAM') != '1':
        tg('sendDocument', files={'document': pdf}, chat_id=owner(), caption=cap[:1024], reply_markup=kb)
    print('built', day, len(pages), 'pages')


def publish(day):
    E = os.path.join(WORK, day); plan = json.load(open(f'{E}/plan.json')); alts = json.load(open(f'{E}/alts.json'))
    user, pw = os.environ['EPAPER_USER'].strip(), os.environ['EPAPER_APP_PASSWORD'].strip()
    auth = {'Authorization': 'Basic ' + base64.b64encode(f'{user}:{pw}'.encode()).decode()}
    title = plan['date']
    old = req(f'{EP}/wp-json/wp/v2/posts?' + urllib.parse.urlencode({'search': title, 'per_page': 20, '_fields': 'id,title'}))
    rpc = xmlrpc.client.ServerProxy(f'{EP}/xmlrpc.php', allow_none=True)
    d0 = dt.datetime.strptime(day, '%Y-%m-%d')
    def ensure_edition():  # the theme's home page shows the newest "edition" (post type) date
        eds = rpc.wp.getPosts(1, user, pw, {'post_type': 'edition', 'number': 10}, ['post_title'])
        if not any(e['post_title'] == title for e in eds):
            rpc.wp.newPost(1, user, pw, {'post_type': 'edition', 'post_status': 'publish', 'post_title': title,
                                         'post_date': xmlrpc.client.DateTime(d0.replace(hour=0, minute=5).strftime('%Y%m%dT%H:%M:%S'))})
            print('edition created', title)
    if any(p['title']['rendered'] == title for p in old):
        ensure_edition(); print('already on site', title); tg('sendMessage', chat_id=owner(), text=f'ℹ️ {title} সংখ্যা আগেই সাইটে আছে।'); return
    media = {}
    for path in sorted(glob.glob(f'{E}/up/*.jpg')):
        name = os.path.basename(path)
        j = req(f'{EP}/wp-json/wp/v2/media', open(path, 'rb').read(),
                {**auth, 'Content-Type': 'image/jpeg', 'Content-Disposition': f'attachment; filename="{name}"'}, 'POST')
        media[name] = j
        if name in alts:
            req(f'{EP}/wp-json/wp/v2/media/{j["id"]}', json.dumps({'alt_text': alts[name]}).encode(), {**auth, 'Content-Type': 'application/json'}, 'POST')
    # one post per page (theme PrintPaper reads custom fields page_name / epaper_one / epaper_one_id) via XML-RPC
    pages = sorted([k for k in media if re.search(r'-p\d+\.jpg$', k)], key=lambda k: int(k.rsplit('-p', 1)[1][:-4]))
    secs = {p['n']: p['sec'] for p in plan['pages']}
    for k in pages:
        n = int(k.rsplit('-p', 1)[1][:-4]); m = media[k]
        when = d0.replace(hour=0, minute=5 + n)
        rpc.wp.newPost(1, user, pw, {
            'post_type': 'post', 'post_status': 'publish', 'post_title': title, 'post_content': '',
            'post_date': xmlrpc.client.DateTime(when.strftime('%Y%m%dT%H:%M:%S')),
            'custom_fields': [{'key': 'page_name', 'value': f'পৃষ্ঠা {bn(n)} · {secs.get(n, "")}'},
                              {'key': 'epaper_one', 'value': m['source_url']},
                              {'key': 'epaper_one_id', 'value': str(m['id'])}]})
    ensure_edition()
    tg('sendMessage', chat_id=owner(), text=f'✅ {plan["dateBn"]}-এর ই-পেপার ({bn(len(pages))} পাতা) সাইটে প্রকাশ হয়েছে।\n{EP}/')
    print('published', title, len(pages), 'pages', len(media), 'files')
    try: send_png(day)
    except Exception as ex:  # the edition is online already; never fail the publish run for this
        print('png error', ex); tg('sendMessage', chat_id=owner(), text='⚠️ পেপার সাইটে উঠেছে, কিন্তু পাতাগুলোর এইচডি ছবি টেলিগ্রামে পাঠানো যায়নি। Claude-কে জানান।')


def send_png(day):
    """Owner 2026-12-27: after publishing, send every page as a lossless PNG. Sent as files (documents), because Telegram
    shrinks and recompresses anything sent as a photo. Each page is uploaded alone (one request may carry only 50 MB),
    then all are sent again by file_id as one album, so the owner can select the album and save it in one go."""
    E = os.path.join(WORK, day); plan = json.load(open(f'{E}/plan.json')); num = lambda f: int(re.search(r'-p(\d+)\.', f).group(1))
    files = sorted(glob.glob(f'{E}/png/*-p*.png'), key=num); png = bool(files)
    if not png: files = sorted(glob.glob(f'{E}/out/*-p*.jpg'), key=num)  # edition built before PNGs were made: the original full-size JPGs
    if not files: raise RuntimeError('no page images')
    def up(f):  # long timeout: a retry after a slow upload would leave a second copy in the chat
        t = time.time(); m = tg('sendDocument', files={'document': f}, timeout=600, chat_id=owner(), disable_notification='true')['result']
        print(os.path.basename(f), m['document'].get('mime_type'), m['document'].get('file_size'), os.path.getsize(f), f'{time.time() - t:.0f}s', flush=True)
        return m['document']['file_id'], m['message_id']
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool: done = list(pool.map(up, files))  # one by one took over 5 minutes
    ids, tmp = [d[0] for d in done], [d[1] for d in done]
    cap = (f'🖼 {plan["dateBn"]}-এর ই-পেপার, {bn(len(files))} পাতা, ' + ('এইচডি পিএনজি' if png else 'এইচডি ছবি (জেপিজি)') +
           '।\nএকসঙ্গে সেভ: একটি ফাইল চেপে ধরুন, বাকিগুলোও সিলেক্ট করুন, তারপর উপরের ⬇️ চিহ্নে চাপুন।')
    if len(ids) > 1:
        for i in range(0, len(ids), 10):
            part = [{'type': 'document', 'media': x} for x in ids[i:i + 10]]
            if i + 10 >= len(ids): part[-1]['caption'] = cap
            t0 = time.time(); tmp += [m['message_id'] for m in tg('sendMediaGroup', chat_id=owner(), media=part, disable_notification='true')['result']]; print('album', len(part), time.time() - t0, flush=True)
        for x in tmp:  # the album is there now; remove the single uploads
            try: tg('deleteMessage', chat_id=owner(), message_id=x)
            except Exception as ex: print('delete', ex)
    print('page images sent', day, len(files), 'png' if png else 'jpg')


def recards(day):
    """Replace the tap-to-read story images of an edition already on the site with cards from epaper/oneoff/<day>/."""
    user, pw = os.environ['EPAPER_USER'].strip(), os.environ['EPAPER_APP_PASSWORD'].strip()
    auth = {'Authorization': 'Basic ' + base64.b64encode(f'{user}:{pw}'.encode()).decode()}
    src = os.path.join(HERE, 'oneoff', day); new = {}
    for path in sorted(glob.glob(f'{src}/*.jpg')):
        name = os.path.basename(path); nn = name[:-4] + '-' + os.environ.get('CARD_VER', 'v2') + '.jpg'
        j = req(f'{EP}/wp-json/wp/v2/media', open(path, 'rb').read(), {**auth, 'Content-Type': 'image/jpeg', 'Content-Disposition': f'attachment; filename="{nn}"'}, 'POST')
        new[name] = j['source_url'].rsplit('/', 1)[1]
    tag = 'bk-' + dt.datetime.strptime(day, '%Y-%m-%d').strftime('%d-%m-%Y')
    pages = req(f'{EP}/wp-json/wp/v2/media?' + urllib.parse.urlencode({'search': tag + '-p', 'per_page': 20, 'context': 'edit', '_fields': 'id,source_url,alt_text'}), headers=auth)
    for m in pages:
        alt = m['alt_text']
        if not alt.startswith('BKMAP'): continue
        for a, b in new.items(): alt = re.sub(re.escape(a[:-4]) + r'(-v\d+)?\.jpg', b, alt)
        req(f'{EP}/wp-json/wp/v2/media/{m["id"]}', json.dumps({'alt_text': alt}).encode(), {**auth, 'Content-Type': 'application/json'}, 'POST')
    print('recards', day, len(new), 'cards,', len(pages), 'pages updated')


if __name__ == '__main__':
    act = sys.argv[1]
    day = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else (dt.datetime.now(DH) + dt.timedelta(hours=12)).date().isoformat()
    {'build': build, 'publish': publish, 'png': send_png, 'recards': recards}[act](day)
