#!/usr/bin/env python3
"""Build data/xposts.json from data/x_raw.json (a saved X API v2 response for @SciVigil,
user id 1974272513917267972). X reads need auth, so the raw file is committed and refreshed
by the bot/agent; the daily workflow just rebuilds the display data from it.
Cleans raw t.co links (shown as a 'link' chip instead) and keeps full text (note_tweet when present)."""
import json, os, re
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
raw = json.load(open(os.path.join(ROOT, 'data', 'x_raw.json'), encoding='utf-8'))
media = {m['media_key']: m for m in raw.get('includes', {}).get('media', [])}
def best_video(m):
    v = [x for x in (m or {}).get('variants', []) if x.get('content_type') == 'video/mp4' and x.get('url')]
    return max(v, key=lambda x: x.get('bit_rate') or 0)['url'] if v and m.get('type') in ('video', 'animated_gif') else None
out = []
for p in raw.get('data', []):
    refs = {r['type'] for r in p.get('referenced_tweets', [])}
    if refs & {'retweeted', 'replied_to'}: continue
    text = (p.get('note_tweet') or {}).get('text') or p['text']
    urls = {u['url']: u.get('expanded_url') for u in p.get('entities', {}).get('urls', [])}
    links = [u for u in re.findall(r'https://t\.co/\w+', text)]
    text = re.sub(r'\s*https://t\.co/\w+', '', text)
    text = re.sub(r'[ \t]+\n', '\n', re.sub(r'\n{3,}', '\n\n', text)).strip()
    imgs = [media[k].get('url') or media[k].get('preview_image_url') for k in p.get('attachments', {}).get('media_keys', []) if k in media]
    vids = [best_video(media[k]) for k in p.get('attachments', {}).get('media_keys', []) if k in media]
    out.append({'id': p['id'], 'text': text, 'date': p['created_at'], 'quoted': 'quoted' in refs,
                'link': next((urls.get(l) or l for l in links if 'x.com' not in (urls.get(l) or '')), None),
                'image': next((i for i in imgs if i), None), 'video': next((v for v in vids if v), None),
                'truncated': not re.search(r'[.!?)"\u2019\u201d]$|#\w+$', text),
                'url': 'https://x.com/SciVigil/status/' + p['id']})

# Posts the n8n X bot made since then (Dec 16): x_raw.json was last saved by the old bot on Nov 21, so the site showed
# nothing newer. The bot archives every post it makes (E:\AI_Automation\archive\<name>.txt: the text, then
# "---", "Posted: <time>", "Tweet ID: <id>"; its picture in archive\images\<name>.jpg) and logs it in posted_log.jsonl
# (text, source link, picture link). Those are merged in, no X API reads needed.
import glob, hashlib, shutil, datetime
AUTO = os.environ.get('SV_X_AUTOMATION', r'E:\AI_Automation')
ARCH = os.path.join(AUTO, 'archive')
IMG = os.path.join(ROOT, 'img', 'x')


def norm(t): return re.sub(r'\W+', ' ', re.sub(r'https?://\S+', '', t or '')).strip().lower()[:120]


logged = {}
try:
    for ln in open(os.path.join(AUTO, 'posted_log.jsonl'), encoding='utf-8', errors='replace'):
        try: r = json.loads(ln)
        except Exception: continue
        if r.get('text'): logged[norm(r['text'])] = r
except OSError: pass

bot, files = [], sorted(glob.glob(os.path.join(ARCH, '*.txt')), key=os.path.getmtime, reverse=True)[:80]
for f in files:
    try: raw_t = open(f, encoding='utf-8', errors='replace').read()
    except OSError: continue
    body, _, foot = raw_t.partition('\n---\n')
    text = body.strip()
    if not text or not foot: continue
    posted = re.search(r'Posted:\s*(\S+)', foot); tid = re.search(r'Tweet ID:\s*(\d{6,})', foot)
    date = posted.group(1) if posted else datetime.datetime.utcfromtimestamp(os.path.getmtime(f)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    lg = logged.get(norm(text), {})
    link = (re.findall(r'https?://\S+', text) or [lg.get('url')])[0]
    text = re.sub(r'\s*https?://\S+', '', text).strip()
    name = os.path.splitext(os.path.basename(f))[0]
    image = lg.get('image_url') if str(lg.get('image_url') or '').startswith('https://') else None
    local = os.path.join(ARCH, 'images', name + '.jpg')
    if not image and os.path.exists(local) and os.path.getsize(local) > 2000:
        image = 'img/x/' + re.sub(r'[^\w.-]', '_', name) + '.jpg'
    bot.append({'id': tid.group(1) if tid else 'bot-' + hashlib.sha1(name.encode()).hexdigest()[:12], 'text': text,
                'date': date, 'quoted': False, 'link': link, 'image': image, 'video': None, 'truncated': False,
                'url': 'https://x.com/SciVigil/status/' + tid.group(1) if tid else 'https://x.com/SciVigil',
                '_local': local if image and image.startswith('img/x/') else None})

seen, posts = set(), []
for p in sorted(bot + out, key=lambda p: p.get('date') or '', reverse=True):
    k = norm(p['text'])
    if k in seen or p['id'] in seen: continue
    seen |= {k, p['id']}; posts.append(p)
posts = posts[:50]

# pictures of kept bot posts go in img/x (shrunk), older ones are removed
keep = set()
for p in posts:
    src = p.pop('_local', None)
    if not src: continue
    dst = os.path.join(ROOT, p['image']); keep.add(os.path.basename(dst)); os.makedirs(IMG, exist_ok=True)
    if os.path.exists(dst): continue
    try:
        from PIL import Image
        im = Image.open(src).convert('RGB'); im.thumbnail((1200, 1200)); im.save(dst, quality=82)
    except Exception:
        shutil.copy(src, dst)
for f in glob.glob(os.path.join(IMG, '*.jpg')):
    if os.path.basename(f) not in keep: os.remove(f)
for p in out: p.pop('_local', None)

json.dump({'handle': 'SciVigil', 'name': 'Science in 280', 'posts': posts},
          open(os.path.join(ROOT, 'data', 'xposts.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print('xposts', len(posts), 'from the bot archive', sum(1 for p in posts if p in bot))
