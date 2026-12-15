#!/usr/bin/env python3
"""Make one SciVigil short end to end with scripts. Qwen only writes the text.

  python shorts/make_short.py SLOT [--date YYYY-MM-DD] [--steps pick,write,media,voice,shots,mix,render] [--job DIR]
SLOT: space | ai | robots | all (the three in a row).   Last line: SHORT_OK <job dir>  or  SHORT_FAILED <step>: <why>   (exit 0 / 1)

Steps (each writes into the job folder, so a failed run can be resumed with --steps):
  pick    newest story for the slot from the site's explained stories (data/*_stories.json, top_stories.json),
          not used before (work/shorts_used.json, data/shorts.json)                    -> story.json
  write   Qwen writes narration lines, one on-screen headline per line, an optional quote and image searches.
          Checked by script: facts and numbers from the source only, no opinions, no first person,
          quote copied word for word, length 135 to 175 words. Up to 3 tries.          -> script.json, meta.json
  media   story image + NASA images and video (space) + Wikimedia Commons (PD, CC0, CC BY only), with credits -> img/, vid/, credits.json
  voice   Chatterbox via shorts/voice_cb.py (pronunciation fixer + GPU lock)            -> voice.wav, timing.json
  shots   shot list, headlines and credit labels from timing.json                      -> shots.json
  mix     voice + music bed (SV_MUSIC folder, optional), loudness -14 LUFS             -> mix.wav
  render  shorts/render.py (template v2)                                               -> final.mp4
Env: SV_SHORTS_DIR (default ~/ShortsRender), SV_VOICE_DIR (default ~/ShortsRender/voicetest), SV_MUSIC.
"""
import datetime, hashlib, html, json, math, os, random, re, shutil, subprocess, sys, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
os.environ.setdefault('SV_JOB', 'shorts-writer')
import sv_llm, writer  # noqa: E402

HOME = os.path.expanduser('~')
SHORTS_DIR = os.environ.get('SV_SHORTS_DIR', os.path.join(HOME, 'ShortsRender'))
VOICE_DIR = os.environ.get('SV_VOICE_DIR', os.path.join(SHORTS_DIR, 'voicetest'))
USED = os.path.join(ROOT, 'work', 'shorts_used.json')
UA = {'User-Agent': 'SciVigilShorts/1.0 (science news shorts; contact via site)'}
STEPS = ['pick', 'write', 'media', 'voice', 'shots', 'mix', 'render']
SLOT_FILES = {'space': ['science_stories.json', 'top_stories.json'], 'ai': ['ai_stories.json', 'top_stories.json'],
              'robots': ['robot_stories.json', 'top_stories.json']}
SLOT_TAGS = {'space': ['Space', 'Physics', 'Earth', 'Biology', 'Health', 'Tech'], 'ai': ['AI'], 'robots': ['Robots']}
TOPIC = {'space': 'space', 'ai': 'ai', 'robots': 'robotics'}


class Fail(Exception): pass


def jload(p, default=None):
    try: return json.load(open(p, encoding='utf-8'))
    except Exception: return default


def jsave(p, o): json.dump(o, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def get(url, timeout=30, binary=False):
    r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()
    return r if binary else r.decode('utf-8', 'ignore')


def words(s): return set(re.findall(r'[a-z0-9]{3,}', s.lower()))


# ------------------------------------------------------------------ pick
def pick(job, slot):
    used = jload(USED, [])
    old = [x.get('title', '') for x in (jload(os.path.join(ROOT, 'data', 'shorts.json'), {}) or {}).get('shorts', [])]
    seen = [words(t) for t in [u['title'] for u in used] + old]
    cands = []
    for f in SLOT_FILES[slot]:
        for s in (jload(os.path.join(ROOT, 'data', f), {}) or {}).get('stories', []):
            if s.get('tag') not in SLOT_TAGS[slot]: continue
            w = words(s['title'])
            if any(len(w & o) / max(1, len(w)) > 0.5 for o in seen): continue
            rank = (s.get('date', ''), 1 if slot == 'space' and s.get('tag') == 'Space' else 0)
            cands.append((rank, s))
    if not cands: raise Fail('no new story for this slot in the site data')
    cands.sort(key=lambda x: x[0], reverse=True)
    s = cands[0][1]
    jsave(os.path.join(job, 'story.json'), s)
    print('  story:', s['title'])
    return s


# ------------------------------------------------------------------ write
SYSTEM = """You write the narration for a SciVigil short: a 55 to 65 second vertical video about one science, space, AI or robotics news story.
Use ONLY facts stated in the SOURCE TEXT. Every number, name and date must appear in it.
NO OPINIONS EVER: no hype words (breakthrough, groundbreaking, exciting, huge, incredible, stunning and the like), no predictions, no judgments, no "this matters because". Say what happened, who did it, how, and what the source says comes next.
No first person (I, we, our, us). No questions to the viewer. No dashes. Plain words a 12 year old can follow. Each line is one sentence of 8 to 22 words.
Return JSON only:
{"title": "YouTube title, max 70 characters, plain facts",
 "lines": ["9 to 11 narration sentences, 135 to 175 words in total, first line states the news itself"],
 "beats": [{"kicker": "2 to 5 words", "headline": "1 to 4 words", "sub": "3 to 7 words or empty"}],
 "quote_line": -1,
 "quote": {"text": "", "who": ""},
 "search": ["3 to 5 short image search phrases naming the real things in the story (mission, spacecraft, instrument, place, robot, lab)"]}
"beats" has exactly one entry per line, shown on screen while that line is read; headlines are short facts from the line (a number with its unit, a name, a place).
Only if the source has a direct quote that states a measured fact or a number (not a view, feeling, hope or warning), copy it word for word into quote.text (max 30 words), name the speaker or organization in quote.who, and make line number quote_line (0 based) read that quote aloud, introduced by who said it. Otherwise quote_line is -1."""


# Views and judgments, checked even when the source uses the words: a quote card and the narration state facts only.
VIEW = re.compile(r"\b(should|must|ought|need(?:s|ed)? to|important|importance|makes? a difference|hope[sd]?|hopeful|believe[sd]?|"
                  r"feel[s]?|proud|excit\w*|thrill\w*|best|worst|great(?:est)?|critical(?:ly)?|essential|urgent(?:ly)?|"
                  r"wonderful|beautiful|amazing|incredible|delighted|pleased|happy|sad|worr(?:y|ied|ies)|fear[s]?|"
                  r"clearly|obviously|of course|simply|just the beginning|new era|future of)\b", re.I)


def norm_q(s): return re.sub(r'\s+', ' ', re.sub(r'[“”"‘’\']', '', s)).strip().lower()


def check(out, source):
    errs = []
    lines = [l.strip() for l in out.get('lines', []) if isinstance(l, str) and l.strip()]
    n = sum(len(l.split()) for l in lines)
    if not 9 <= len(lines) <= 12: errs.append(f'{len(lines)} lines, need 9 to 11')
    if not 130 <= n <= 180: errs.append(f'{n} words, need 135 to 175')
    for i, l in enumerate(lines):
        if writer.FIRST_PERSON.search(l): errs.append(f'line {i} uses first person')
        if not writer.opinion_free(l, source): errs.append(f'line {i} has an opinion or hype word: {l}')
        if not writer.numbers_ok(l, source): errs.append(f'line {i} has a number not in the source: {l}')
        if re.search(r'[—–]|\s-\s', l): errs.append(f'line {i} has a dash')
        if l.endswith('?'): errs.append(f'line {i} is a question')
        if VIEW.search(l): errs.append(f'line {i} states a view ("{VIEW.search(l).group(0)}"), facts only: {l}')
    beats = out.get('beats', [])
    if len(beats) != len(lines): errs.append(f'{len(beats)} beats for {len(lines)} lines, need one per line')
    for i, b in enumerate(beats):
        txt = ' '.join(str(b.get(k, '')) for k in ('kicker', 'headline', 'sub'))
        if not writer.numbers_ok(txt, source): errs.append(f'beat {i} has a number not in the source')
        if not writer.opinion_free(txt, source): errs.append(f'beat {i} has an opinion word')
        if len(str(b.get('headline', '')).split()) > 5: errs.append(f'beat {i} headline too long')
    q = out.get('quote') or {}; qi = out.get('quote_line', -1)
    if q.get('text'):
        if norm_q(q['text']) not in norm_q(source): errs.append('quote is not word for word from the source')
        elif VIEW.search(q['text']) or writer.OPINION.search(q['text']) or writer.FIRST_PERSON.search(q['text']) and not re.search(r'\d', q['text']):
            errs.append('quote states a view or feeling, use a quote with a measured fact or number, or none (quote_line -1)')
        elif not (isinstance(qi, int) and 0 <= qi < len(lines)): errs.append('quote_line does not point at a line')
    if len(str(out.get('title', ''))) > 90 or not out.get('title'): errs.append('title missing or too long')
    return errs, lines


def write(job, story):
    srcs = story.get('sources', [])
    body = ' '.join(story.get('paragraphs', []))
    for s in srcs[:2]:
        info = writer.page_info(s['url'], 9000)
        body += '\n\n' + (info.get('desc', '') + ' ' + info.get('body', '')).strip()
    user = f"STORY: {story['title']}\nDATE: {story.get('date', '')}\nSOURCES: {', '.join(s['name'] for s in srcs)}\n\nSOURCE TEXT:\n{body[:16000]}"
    errs, out = [], None
    for attempt in range(3):
        u = user + ('' if not errs else '\n\nYOUR LAST ANSWER FAILED THESE CHECKS, FIX THEM:\n- ' + '\n- '.join(errs[:12]))
        out, who = sv_llm.ask_json('short_script', SYSTEM, u)
        errs, lines = check(out or {}, body)
        print(f'  write try {attempt + 1} ({who}): {"ok" if not errs else str(len(errs)) + " problems"}')
        if not errs: break
    if errs:
        if not out or len(errs) > 2 or any('number' in e or 'opinion' in e or 'first person' in e or 'quote' in e for e in errs):
            raise Fail('script failed checks: ' + '; '.join(errs[:4]))
    lines = [l.strip() for l in out['lines'] if l.strip()]
    jsave(os.path.join(job, 'script.json'), {'lines': lines, 'pause': 0.22, 'cb_voice': 'default'})
    meta = {k: out.get(k) for k in ('title', 'beats', 'quote', 'quote_line', 'search')}
    meta['story'] = story['title']; meta['sources'] = srcs
    jsave(os.path.join(job, 'meta.json'), meta)
    return meta


# ------------------------------------------------------------------ media
OK_LIC = re.compile(r'^(public domain|pd|cc0|cc by(?!-sa)(?!-nc)(?!-nd)[\w .-]*)$', re.I)


def save_img(data, path):
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(data)).convert('RGB')
    if min(im.size) < 700: return None
    if max(im.size) > 2600: im.thumbnail((2600, 2600))
    im.save(path, quality=92); return im.size


def nasa_images(q, n=4):
    try:
        d = json.loads(get('https://images-api.nasa.gov/search?media_type=image&q=' + urllib.parse.quote(q)))
    except Exception: return []
    out = []
    for it in d.get('collection', {}).get('items', [])[:12]:
        meta = (it.get('data') or [{}])[0]; nid = meta.get('nasa_id')
        if not nid: continue
        try:
            assets = json.loads(get(it['href']))
            url = next((a for a in assets if re.search(r'~(large|orig)\.jpe?g$', a)), None) or next((a for a in assets if a.endswith('.jpg')), None)
        except Exception: continue
        if url: out.append({'url': url.replace('http://', 'https://'), 'title': meta.get('title', nid), 'credit': (meta.get('center') or 'NASA').replace('JPL', 'NASA/JPL'), 'license': 'Public domain'})
        if len(out) >= n: break
    return out


def commons(q, n=4):
    api = ('https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search&gsrnamespace=6&gsrlimit=15'
           '&prop=imageinfo&iiprop=url|extmetadata|size|mime&iiurlwidth=2400&gsrsearch=' + urllib.parse.quote(q + ' filetype:bitmap'))
    try: pages = json.loads(get(api)).get('query', {}).get('pages', {})
    except Exception: return []
    out = []
    for p in sorted(pages.values(), key=lambda p: p.get('index', 99)):
        ii = (p.get('imageinfo') or [{}])[0]; em = ii.get('extmetadata', {})
        lic = html.unescape(re.sub('<[^>]+>', '', em.get('LicenseShortName', {}).get('value', ''))).strip()
        if not OK_LIC.match(lic) or ii.get('width', 0) < 1000 or 'jpeg' not in ii.get('mime', '') and 'png' not in ii.get('mime', ''): continue
        art = html.unescape(re.sub('<[^>]+>', '', em.get('Artist', {}).get('value', ''))).strip() or 'Wikimedia Commons'
        out.append({'url': ii.get('thumburl') or ii['url'], 'title': p['title'].replace('File:', '').rsplit('.', 1)[0],
                    'credit': art, 'license': 'PD' if 'public' in lic.lower() else lic})
        if len(out) >= n: break
    return out


def probe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height:format=duration',
                        '-of', 'json', path], capture_output=True, text=True)
    d = json.loads(r.stdout or '{}'); st = (d.get('streams') or [{}])[0]
    return st.get('width', 0), st.get('height', 0), float(d.get('format', {}).get('duration', 0) or 0)


def nasa_videos(q, n=2):
    try: d = json.loads(get('https://images-api.nasa.gov/search?media_type=video&q=' + urllib.parse.quote(q)))
    except Exception: return []
    out = []
    for it in d.get('collection', {}).get('items', [])[:10]:
        meta = (it.get('data') or [{}])[0]
        try: assets = json.loads(get(it['href']))
        except Exception: continue
        mp4 = [a for a in assets if a.endswith('.mp4')]
        url = next((a for k in ('~large', '~medium', '~orig') for a in mp4 if k + '.mp4' in a), None)
        if url: out.append({'url': url.replace('http://', 'https://'), 'title': meta.get('title', ''),
                            'credit': (meta.get('center') or 'NASA').replace('JPL', 'NASA/JPL'), 'license': 'Public domain', 'video': True})
        if len(out) >= n: break
    return out


def commons_videos(q, n=2):
    api = ('https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search&gsrnamespace=6&gsrlimit=10'
           '&prop=imageinfo&iiprop=url|extmetadata|size|mime&gsrsearch=' + urllib.parse.quote(q + ' filetype:video'))
    try: pages = json.loads(get(api)).get('query', {}).get('pages', {})
    except Exception: return []
    out = []
    for p in sorted(pages.values(), key=lambda p: p.get('index', 99)):
        ii = (p.get('imageinfo') or [{}])[0]; em = ii.get('extmetadata', {})
        lic = html.unescape(re.sub('<[^>]+>', '', em.get('LicenseShortName', {}).get('value', ''))).strip()
        if not OK_LIC.match(lic) or ii.get('width', 0) < 1000 or ii.get('size', 0) > 300e6: continue
        art = html.unescape(re.sub('<[^>]+>', '', em.get('Artist', {}).get('value', ''))).strip() or 'Wikimedia Commons'
        out.append({'url': ii['url'], 'title': p['title'].replace('File:', '').rsplit('.', 1)[0], 'credit': art,
                    'license': 'PD' if 'public' in lic.lower() else lic, 'video': True})
        if len(out) >= n: break
    return out


def media(job, slot, story, meta):
    os.makedirs(os.path.join(job, 'img'), exist_ok=True)
    found = []
    # the story's own picture only when it is US government work (public domain); publisher photos are not ours to use
    if story.get('image', {}).get('url') and re.search(r'\b(NASA|JPL|NOAA|USGS)\b', story['image'].get('credit', '')):
        found.append({'url': story['image']['url'], 'title': story['image'].get('alt', story['title']),
                      'credit': story['image']['credit'], 'license': 'Public domain'})
    for q in (meta.get('search') or [])[:5]:
        for m in (nasa_images(q, 3) if slot == 'space' else []) + commons(q, 3): m['q'] = q; found.append(m)
    got, seen = [], set()
    for m in found:
        if m['url'] in seen or len(got) >= 12: continue
        seen.add(m['url']); key = f'm{len(got) + 1:02d}'
        try: size = save_img(get(m['url'], 60, True), os.path.join(job, 'img', key + '.jpg'))
        except Exception: size = None
        if size: m.update(key=key, w=size[0], h=size[1]); got.append(m)
    os.makedirs(os.path.join(job, 'vid'), exist_ok=True); vids = []
    for q in (meta.get('search') or [])[:4]:
        for m in (nasa_videos(q, 2) if slot == 'space' else []) + commons_videos(q, 1): m['q'] = q; vids.append(m)
    for m in vids:
        if m['url'] in seen or sum(1 for g in got if g.get('video')) >= 4: continue
        seen.add(m['url']); n = sum(1 for g in got if g.get('video')) + 1
        ext = '.mp4' if m['url'].endswith('.mp4') else '.webm'; path = os.path.join(job, 'vid', f'v{n:02d}{ext}')
        try:
            data = get(m['url'], 180, True)
            if len(data) > 300e6: continue
            open(path, 'wb').write(data); w, h, dur = probe(path)
        except Exception: continue
        if w >= 960 and dur >= 4: m.update(key='vid/' + os.path.basename(path), w=w, h=h, dur=dur); got.append(m)
    if sum(1 for g in got if not g.get('video')) < 3: raise Fail(f'only {len(got)} usable images found')
    jsave(os.path.join(job, 'credits.json'), got)
    print(f"  media: {sum(1 for g in got if not g.get('video'))} images, {sum(1 for g in got if g.get('video'))} videos")
    return got


# ------------------------------------------------------------------ voice
OUTRO = 'Like the video if you want.'  # last spoken line of every short (Tommy, Dec 15)


def add_outro(job):
    p = os.path.join(job, 'script.json'); sc = jload(p)
    if sc and sc.get('lines'):
        if sc['lines'][-1].strip() != OUTRO: sc['lines'].append(OUTRO)
        sc['outro_gap'] = 1.3  # end card is on screen about a second before the outro line
        sc['outro_say'] = 'Like the video, if you want.'  # comma and period: read as a statement, not a question
        sc['outro_exaggeration'] = 0.55  # a little more lift than the story lines, so it sounds encouraging
        jsave(p, sc)


def voice(job):
    add_outro(job)
    vpy = next((p for p in (os.path.join(VOICE_DIR, 'venv', 'Scripts', 'python.exe'), os.path.join(VOICE_DIR, 'venv', 'bin', 'python')) if os.path.exists(p)), None)
    if not vpy: raise Fail(f'voice venv not found in {VOICE_DIR}')
    r = subprocess.run([vpy, os.path.join(HERE, 'voice_cb.py'), job], cwd=VOICE_DIR, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=3600, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    tail = (r.stdout + r.stderr).strip().splitlines()[-6:]
    print('  ' + '\n  '.join(tail))
    if r.returncode != 0 or not os.path.exists(os.path.join(job, 'timing.json')): raise Fail('voice failed: ' + (tail[-1] if tail else '?'))
    if any(l.startswith('VOICE_FLAGGED') for l in tail): print('  voice has flagged lines, see voice_report.json (kept the best take)')


# ------------------------------------------------------------------ shots
def clip(s, n):
    """Shorten to n chars at a word boundary (never mid word)."""
    s = re.sub(r'\s+', ' ', s or '').strip()
    if len(s) <= n: return s
    cut = s[:n + 1].rsplit(' ', 1)[0].rstrip(' ,;:|-_(')
    cut = re.sub(r'(\s+(?:a|an|and|at|by|for|from|in|of|on|or|the|to|with))+$', '', cut, flags=re.I)
    return cut if len(cut) >= n // 3 else s[:n].rstrip()


def no_ids(s):
    """Drop photo and file ID numbers from a title or credit: 'Around Marshall (0600977)' -> 'Around Marshall'."""
    s = re.sub(r'\s*[\(\[](?![12]\d{3}[\)\]])[^\)\]]*\d{4,}[^\)\]]*[\)\]]', '', s or '')
    s = re.sub(r'\s*[\(\[](?=[^\s\)\]]*\d{3})(?=[^\s\)\]]*[A-Za-z])[^\s\)\]]+[\)\]]', '', s)  # code-like [S120-E-007]
    s = re.sub(r'\b(?![12]\d{3}\b)(?=[\w-]*\d{4,})[\w-]{4,}\b', '', s)  # jsc2023e012345, KSC-20231201-PH, 0600977 (years stay)
    s = re.sub(r'\.(jpe?g|png|tiff?|gif|webp)\b', '', s, flags=re.I)
    return re.sub(r'\s{2,}', ' ', re.sub(r'\s+([,;:|])', r'\1', s)).strip(' ,;:-_|')


def short_credit(m):
    who = clip(no_ids(m.get('credit')), 34)
    lic = m.get('license', '')
    lic = '' if lic == 'source' else (', PD' if lic.lower().startswith(('pd', 'public')) else f', {lic}')
    title = re.sub(r'[^\w)\]"\'.!?]+$', '', clip(no_ids(m['title']), 40))  # no stray comma or dash before the bar
    return f"{title} | {who}{lic}".strip(' |')


STOP = set('the and for with from that this was were are has have its into over after about than their they them will would also more most said says new first'.split())


GENERIC = set("nasa nasas esa space agency agencies mission missions program programme image images photo photos photograph "
              "picture view credit center centre official file jpg png update news".split())
PEOPLE = set("administrator press conference briefing portrait headshot speaks speaking remarks podium interview "
             "ceremony event meeting panel announces announced testifies hearing".split())


def match_score(text, m):
    """How well a picture or clip fits a narration line: shared words with its title count double, with its search once.
    Generic words (NASA, space, mission) don't count, and a picture of someone speaking only fits a line that names them."""
    tw = words(text) - STOP - GENERIC; title = m.get('title', '')
    sc = 2 * len(tw & (words(title) - STOP - GENERIC)) + len(tw & (words(m.get('q', '')) - STOP - GENERIC))
    if words(title) & PEOPLE:
        names = lambda x: {w.lower() for w in re.findall(r"\b[A-Z][a-z]{2,}\b", x)} - STOP - GENERIC - PEOPLE
        if not names(text) & names(title): sc -= 4
    return sc


def best(items, text, used, need=None, min_score=0):
    pool = [m for m in items if (need is None or m.get('dur', 0) >= need)]
    scored = sorted(pool, key=lambda m: (m['key'] in used, -match_score(text, m)))
    for m in scored:
        if match_score(text, m) >= min_score and m['key'] not in used: return m
    return None if min_score else (scored[0] if scored else None)


def shots(job, slot, meta, creds):
    tim = jload(os.path.join(job, 'timing.json'))
    lines = tim['lines']; dur = round(tim['duration'], 2)
    beats = meta.get('beats') or []; qi = meta.get('quote_line', -1); q = meta.get('quote') or {}
    rnd = random.Random(hashlib.md5(job.encode()).hexdigest())
    sh, ovs, labels = [], [], []
    imgs = [m for m in creds if not m.get('video')]; vids = [m for m in creds if m.get('video')]; used = set()
    # each line starts when its first word is spoken, so the headline, picture and caption change together
    starts = [0.0] + [round(max(0.0, (ln['words'][0][1] if ln.get('words') else ln['start']) - 0.08), 2) for ln in lines[1:]]
    # the spoken outro keeps the last picture and headline on screen; only its caption is new
    n = len(lines) - (1 if len(lines) > 1 and lines[-1].get('text', '').strip() == OUTRO else 0)
    for i, ln in enumerate(lines[:n]):
        t0 = starts[i]; t1 = starts[i + 1] if i + 1 < n else dur
        b = beats[i] if i < len(beats) else {}
        text = ' '.join([ln.get('text', ''), b.get('kicker', ''), b.get('headline', ''), b.get('sub', '')])
        need = t1 - t0 + 0.6
        # a clip only when its own title names something in this line (no stray press conference footage)
        v = best(vids, text, used, need, min_score=2) if i != qi else None
        if v:
            used.add(v['key']); ss = round(max(0.0, min(3.0, v['dur'] - need)), 2)
            # landscape clips sit in the media card under the headline, so text never covers a face
            sh.append([t0, 'vid' if v['w'] / v['h'] < 1.0 else 'vfit', v['key'], ss])
            labels.append([t0, t1, short_credit(v)])
        elif i == qi and q.get('text'):
            m = best(imgs, text, used); used.add(m['key'])
            sh.append([t0, 'quote', m['key'], q['text'], '', q.get('who', '')])
            labels.append([t0, t1, clip(q.get('who'), 60)])
        else:
            m = best(imgs, text, used); used.add(m['key'])
            if m['w'] / m['h'] > 1.25 and m['w'] >= 1600 and i % 2 == 0:
                a = [round(0.42 + rnd.uniform(-0.05, 0.05), 3), 0.5]; b2 = [round(0.58 + rnd.uniform(-0.05, 0.05), 3), 0.5]
                if i % 4 == 0: a, b2 = b2, a
                sh.append([t0, 'pan', m['key'], a, b2, 1.15, 1.2])
            else:
                sh.append([t0, 'fit', m['key'], 1.0, round(1.05 + rnd.uniform(0, 0.03), 3)])
            labels.append([t0, t1, short_credit(m)])
        ovs.append([t0, t1, b.get('kicker', ''), b.get('headline', ''), b.get('sub', '')])
    src = ', '.join(s['name'] for s in (meta.get('sources') or [])[:2])
    out = {'dur': dur, 'topic': TOPIC[slot], 'source': src, 'shots': sh, 'ovs': ovs, 'labels': labels}
    if n < len(lines):  # SciVigil end card comes up right after the last story line, before the outro is said
        out['outro'] = round(min(starts[n], lines[n - 1].get('end', starts[n]) + 0.15), 2)
    jsave(os.path.join(job, 'shots.json'), out)


# ------------------------------------------------------------------ mix
def mix(job):
    v = os.path.join(job, 'voice.wav'); out = os.path.join(job, 'mix.wav')
    dur = jload(os.path.join(job, 'shots.json'))['dur'] + 2.2
    md = os.environ.get('SV_MUSIC', os.path.join(SHORTS_DIR, 'music'))
    tracks = sorted(f for f in os.listdir(md) if f.lower().endswith(('.mp3', '.wav', '.m4a', '.flac'))) if os.path.isdir(md) else []
    if tracks:
        t = os.path.join(md, tracks[int(hashlib.md5(job.encode()).hexdigest(), 16) % len(tracks)])
        fc = (f'[1:a]volume=0.12,afade=t=in:d=0.8,afade=t=out:st={dur - 2.5:.2f}:d=2.5[m];'
              f'[0:a]apad[v];[v][m]amix=inputs=2:duration=first:normalize=0,atrim=0:{dur:.2f},loudnorm=I=-14:TP=-1.5[o]')
        cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-i', v, '-stream_loop', '-1', '-i', t, '-filter_complex', fc, '-map', '[o]', '-ar', '48000', out]
    else:
        print('  no music folder, voice only')
        cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-i', v, '-af', f'apad,atrim=0:{dur:.2f},loudnorm=I=-14:TP=-1.5', '-ar', '48000', out]
    if subprocess.run(cmd).returncode != 0: raise Fail('mix failed')


def render(job):
    r = subprocess.run([sys.executable, os.path.join(HERE, 'render.py'), job], capture_output=True, text=True)
    last = (r.stdout.strip().splitlines() or ['?'])[-1]
    if r.returncode != 0 or not last.startswith('RENDER_OK'): raise Fail('render: ' + last + ' ' + r.stderr[-300:])


def finish(job, slot, meta, creds):
    srcs = meta.get('sources') or []
    desc = [meta.get('story', ''), '']
    for s in srcs: desc.append(f"Source: {s['name']}: {s['url']}")
    who = sorted({re.sub(r'\s+', ' ', c.get('credit') or '') for c in creds if c.get('credit')})
    desc += ['', 'Images: ' + '; '.join(who)[:400], '',
             {'space': '#space #science #shorts', 'ai': '#AI #tech #shorts', 'robots': '#robotics #robots #shorts'}[slot]]
    open(os.path.join(job, 'desc.txt'), 'w', encoding='utf-8').write('\n'.join(desc))
    used = jload(USED, []); used.append({'title': meta.get('story', ''), 'slot': slot, 'job': job, 'date': datetime.date.today().isoformat()})
    os.makedirs(os.path.dirname(USED), exist_ok=True); jsave(USED, used[-300:])


def main(argv):
    if argv and argv[0] == 'all':  # the daily three, one after another; one failure doesn't stop the others
        bad = []
        for sl in ('space', 'ai', 'robots'):
            print(f'##### {sl}', flush=True)
            if main([sl] + argv[1:]) != 0: bad.append(sl)
        print(f"SHORT_FAILED {','.join(bad)}" if bad else 'SHORT_OK all 3'); return 1 if bad else 0
    slot = argv[0] if argv and argv[0] in SLOT_FILES else None
    if not slot: print(__doc__); return 2
    opt = {argv[i]: argv[i + 1] for i in range(1, len(argv) - 1) if argv[i].startswith('--')}
    date = opt.get('--date', datetime.date.today().isoformat())
    job = opt.get('--job') or os.path.join(SHORTS_DIR, f'short-{date}-{slot}')
    steps = opt.get('--steps', ','.join(STEPS)).split(',')
    os.makedirs(job, exist_ok=True)
    step = '?'
    try:
        story = jload(os.path.join(job, 'story.json')); meta = jload(os.path.join(job, 'meta.json')); creds = jload(os.path.join(job, 'credits.json'))
        for step in STEPS:
            if step not in steps: continue
            print(f'== {step}', flush=True)
            if step == 'pick': story = pick(job, slot)
            elif step == 'write': meta = write(job, story)
            elif step == 'media': creds = media(job, slot, story, meta)
            elif step == 'voice': voice(job)
            elif step == 'shots': shots(job, slot, meta, creds)
            elif step == 'mix': mix(job)
            elif step == 'render': render(job); finish(job, slot, meta, creds)
    except (Fail, sv_llm.LLMError) as e:
        print(f'SHORT_FAILED {step}: {e}'); return 1
    except Exception as e:
        print(f'SHORT_FAILED {step}: {type(e).__name__}: {e}'); return 1
    print('SHORT_OK ' + job)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
