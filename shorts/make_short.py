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
  media   for every line on its own: a search built from what the line names, NASA library (space) and Wikimedia
          Commons (PD, CC0, CC BY only) pictures and clips scored against the line, only clear fits downloaded,
          anything showing text (slates, titles, contact details) dropped by shorts/textcheck.py
                                                                                       -> img/, vid/, credits.json, lines.json
  voice   shorts/voice.py: every word checked by dictionary and by ear, retakes, GPU lock -> voice.wav, timing.json
  shots   per line: best fitting clip or picture, or a SciVigil fact card when none fits -> shots.json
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
SYSTEM = """You write the narration for a SciVigil short: a 45 to 60 second vertical video about one science, space, AI or robotics news story.
Use ONLY facts stated in the SOURCE TEXT. Every number, name and date must appear in it.
NO OPINIONS EVER: no hype words (breakthrough, groundbreaking, exciting, huge, incredible, stunning and the like), no predictions, no judgments, no "this matters because". Say what happened, who did it, how, and what the source says comes next.
No first person (I, we, our, us). No questions to the viewer. No dashes. Plain words a 12 year old can follow. Each line is one sentence of 8 to 20 words and names the thing it is about (the spacecraft, robot, company, place or person) instead of it or they, so a picture of that thing can be found.
Return JSON only:
{"title": "YouTube title, max 70 characters, plain facts",
 "lines": ["8 to 10 narration sentences, 110 to 145 words in total. Line 1 states the news itself. The last line says what the source says happens next, with its date when the source gives one."],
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
    if not 8 <= len(lines) <= 10: errs.append(f'{len(lines)} lines, need 8 to 10')
    if not 105 <= n <= 150: errs.append(f'{n} words, need 110 to 145')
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
    jsave(os.path.join(job, 'script.json'), {'lines': lines})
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


def clean_html(s): return re.sub(r'\s+', ' ', html.unescape(re.sub('<[^>]+>', ' ', s or ''))).strip()


def nasa_search(q, kind='image', n=6):
    """NASA Image and Video Library: title, description and keywords of each hit (for matching), asset url."""
    try: d = json.loads(get(f'https://images-api.nasa.gov/search?media_type={kind}&q=' + urllib.parse.quote(q)))
    except Exception: return []
    out = []
    for it in d.get('collection', {}).get('items', [])[:n * 2]:
        meta = (it.get('data') or [{}])[0]
        if not meta.get('nasa_id'): continue
        out.append({'href': it.get('href'), 'title': meta.get('title', ''), 'desc': clean_html(meta.get('description', ''))[:600],
                    'kw': ' '.join(meta.get('keywords') or []), 'credit': (meta.get('center') or 'NASA').replace('JPL', 'NASA/JPL'),
                    'license': 'Public domain', 'video': kind == 'video', 'src': 'nasa'})
        if len(out) >= n: break
    return out


def nasa_asset(m):
    """Largest usable file of a NASA hit (looked up only for pictures that are going to be used)."""
    try: assets = json.loads(get(m['href']))
    except Exception: return None
    if m.get('video'):
        mp4 = [a for a in assets if a.endswith('.mp4')]
        u = next((a for k in ('~large', '~medium', '~orig') for a in mp4 if k + '.mp4' in a), None)
    else:
        u = next((a for a in assets if re.search(r'~(large|orig)\.jpe?g$', a)), None) or next((a for a in assets if a.endswith('.jpg')), None)
    return u.replace('http://', 'https://') if u else None


def commons_search(q, video=False, n=6):
    api = ('https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search&gsrnamespace=6&gsrlimit=20'
           '&prop=imageinfo&iiprop=url|extmetadata|size|mime' + ('' if video else '&iiurlwidth=2400') +
           '&gsrsearch=' + urllib.parse.quote(q + (' filetype:video' if video else ' filetype:bitmap')))
    try: pages = json.loads(get(api)).get('query', {}).get('pages', {})
    except Exception: return []
    out = []
    for p in sorted(pages.values(), key=lambda p: p.get('index', 99)):
        ii = (p.get('imageinfo') or [{}])[0]; em = ii.get('extmetadata', {})
        lic = clean_html(em.get('LicenseShortName', {}).get('value', ''))
        if not OK_LIC.match(lic) or ii.get('width', 0) < 1000: continue
        if video and ii.get('size', 0) > 250e6: continue
        if not video and 'jpeg' not in ii.get('mime', '') and 'png' not in ii.get('mime', ''): continue
        out.append({'url': ii.get('url') if video else (ii.get('thumburl') or ii['url']),
                    'title': p['title'].replace('File:', '').rsplit('.', 1)[0].replace('_', ' '),
                    'desc': clean_html(em.get('ImageDescription', {}).get('value', ''))[:600],
                    'kw': clean_html(em.get('Categories', {}).get('value', '')).replace('|', ' '),
                    'credit': clean_html(em.get('Artist', {}).get('value', '')) or 'Wikimedia Commons',
                    'license': 'PD' if 'public' in lic.lower() else lic, 'video': video, 'src': 'commons'})
        if len(out) >= n: break
    return out


def probe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height:format=duration',
                        '-of', 'json', path], capture_output=True, text=True)
    d = json.loads(r.stdout or '{}'); st = (d.get('streams') or [{}])[0]
    return st.get('width', 0), st.get('height', 0), float(d.get('format', {}).get('duration', 0) or 0)


# ---- what each line is about
STOP = set('the and for with from that this was were are has have its into over after about than their they them will would '
           'also more most said says new first been being which while where when what who whom each other such only'.split())
GENERIC = set("nasa nasas esa space agency agencies mission missions program programme image images photo photos photograph "
              "picture pictures view views credit center centre official file jpg png update news new year years".split())
PEOPLE = set("administrator press conference briefing portrait headshot speaks speaking remarks podium interview "
             "ceremony event meeting panel announces announced testifies hearing award awards woman women man men girl "
             "boy student students employee employees worker workers visitor visitors guest guests family child children "
             "people person team selfie smiling poses posing".split())
PERSON_LINE = re.compile(r"\b(said|says|told|tells|announced|announces|stated|wrote|leads|led|heads|headed|chief|CEO|founder|"
                         r"director|administrator|president|minister|astronaut|astronauts|commander|pilot|engineer|scientist|"
                         r"researcher|professor)\b", re.I)
REFER = set('it its they their them this these that those he she his her the_same'.split())
# pictures that are text or symbols, never shown
NOT_PICTURES = re.compile(r'\b(slate|logo|logos|insignia|patch|emblem|infographic|graphic|graphics|poster|screenshot|screen shot|'
                          r'document|letter|chart|diagram|fact sheet|media contact|title card|banner|flyer|brochure|seal)\b', re.I)
SENT_START = set('the a an it its this that these those they he she we in on at by for with from after before during under over '
                 'each every both all some most their there here when while once now today also and but or so if as to of '
                 'until since about between among within without through into onto per its than then next later earlier'.split())
MONTHS = set('january february march april may june july august september october november december jan feb mar apr jun jul '
             'aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday'.split())
VISUAL = set('rocket rockets booster boosters capsule spacecraft satellite satellites rover rovers lander landers telescope '
             'telescopes station astronaut astronauts crew spacesuit moon mars sun earth asteroid comet galaxy galaxies nebula '
             'star stars planet planets exoplanet volcano crater craters glacier hurricane storm aurora eclipse launch launches '
             'robot robots humanoid humanoids drone drones chip chips processor processors datacenter server servers car cars '
             'vehicle vehicles truck trucks factory laboratory lab engine engines habitat ship ships aircraft airplane jet '
             'helicopter reactor laser microscope cell cells brain dinosaur fossil whale ocean reef forest arm hand'.split())


def words(s): return set(re.findall(r'[a-z0-9]{3,}', (s or '').lower()))


def entities(text):
    """Named things in a line: Artemis II, Blue Origin, Mars Sample Return, OTV, Falcon 9 (not dates or sentence starts)."""
    out = []
    for sent in re.split(r'(?<=[.!?;:])\s+', text or ''):
        toks = re.findall(r"[\w'’.&+-]+", sent)
        cur = []
        for i, t in enumerate(toks):
            w = re.sub(r"['’]s$", '', t).strip(".'’-")
            cap = bool(re.match(r'[A-Z]', w)) or bool(re.fullmatch(r'[A-Z0-9]*[A-Z][A-Z0-9-]*', w))
            num_after = cur and re.fullmatch(r'\d+[A-Za-z]?|[IVX]{1,4}', w)  # Falcon 9, Artemis II
            joiner = cur and w.lower() in ('of', 'de') and i + 1 < len(toks) and re.match(r'[A-Z]', toks[i + 1])
            if (cap or num_after or joiner) and w.lower() not in MONTHS and not (not cur and w.lower() in SENT_START):
                cur.append(w)
            else:
                if cur: out.append(' '.join(cur))
                cur = []
            if t.endswith(("'s", "’s")) and cur: out.append(' '.join(cur)); cur = []
        if cur: out.append(' '.join(cur))
    seen, res = set(), []
    for e in out:
        e = re.sub(r'\s+(?:of|de)$', '', e).strip()
        k = e.lower()
        if k and k not in seen and words(k) - GENERIC - STOP: seen.add(k); res.append(e)
    return res


def line_contexts(lines, beats):
    """What to look for on every line: its named things (or the previous line's, for a line that names none),
    the things you can see in it (rocket, rover, robot), and the search query built from them. Script only."""
    out, prev, prev_vis = [], [], set()
    for i, ln in enumerate(lines):
        ents = entities(ln)
        vis = [w for w in re.findall(r'[a-z]+', ln.lower()) if w in VISUAL]
        first = re.findall(r"[a-z]+", ln.lower())[:2]
        # a line that goes on about the last line's subject ("It ...", "The landers ...") looks for the same thing
        refers = bool(first) and (first[0] in REFER or first[0] == 'the' and len(first) > 1 and
                                  (first[1] in prev_vis or first[1].rstrip('s') in {v.rstrip('s') for v in prev_vis}))
        inherited = not ents and bool(prev) and refers
        if inherited: ents = prev
        q = ' '.join(ents[:2])
        if vis and len(ents) < 2 and vis[0] not in q.lower(): q = (q + ' ' + vis[0]).strip()
        out.append({'line': ln, 'ents': ents, 'vis': sorted(set(vis)), 'query': q, 'inherited': inherited})
        if ents and not inherited: prev = ents
        prev_vis = set(vis) | (prev_vis if inherited else set())
    return out


def score(ctx, m):
    """How clearly a picture or clip shows what the line is about. 3 or more = shown; less = fact card.
    A named thing of the line in the picture's title: 3. In its description or keywords: 1. A visible thing
    (rocket, rover, robot) in the title: 1. The whole name (Artemis II, Blue Origin) in the title: +2."""
    title, more = m.get('title', ''), ' '.join([m.get('desc', ''), m.get('kw', '')])
    if NOT_PICTURES.search(title) or NOT_PICTURES.search(m.get('kw', '')): return -99
    st = lambda ws: {w[:-1] if len(w) > 4 and w.endswith('s') and not w.endswith('ss') else w for w in ws}  # landers = lander
    E = st(set().union(*[words(e) for e in ctx['ents']]) - GENERIC - STOP) if ctx['ents'] else set()
    T, K, V = st(words(title) - STOP), st(words(more) - STOP), st(set(ctx['vis']))
    sc = 3 * len(E & T) + len(E & (K - T)) + len(V & T) + 0.5 * len(V & (K - T))
    if any(len(e.split()) > 1 and e.lower() in title.lower() for e in ctx['ents']): sc += 2
    if words(title) & PEOPLE or re.search(r'\b(portrait|headshot)\b', more, re.I):
        # a picture of people only fits a line about a person (someone who said, leads or flies) named in its title
        names = {w.lower() for e in ctx['ents'] for w in e.split()} - GENERIC
        if not (PERSON_LINE.search(ctx['line']) and names & words(title)): return -99
    return sc


MIN_SCORE = 3


def fetch_image(m, path):
    url = m.get('url') or (nasa_asset(m) if m.get('src') == 'nasa' else None)
    if not url: return None
    try: size = save_img(get(url, 60, True), path)
    except Exception: return None
    if not size: return None
    from PIL import Image
    import textcheck
    if textcheck.has_text(Image.open(path)):
        print(f"    skipped (shows text): {clip(m['title'], 60)}"); os.remove(path); return None
    m['url'] = url; return size


def fetch_video(m, path):
    url = m.get('url') or (nasa_asset(m) if m.get('src') == 'nasa' else None)
    if not url: return None
    try:
        data = get(url, 240, True)
        if len(data) > 250e6: return None
        open(path, 'wb').write(data); w, h, dur = probe(path)
    except Exception: return None
    if w < 960 or dur < 3: os.remove(path); return None
    import textcheck
    clean = textcheck.video_clean(path, scan=min(90, dur))  # seconds with no slate, title or contact text on screen
    if not clean or clean[0][1] - clean[0][0] < 3:
        print(f"    skipped (text on screen): {clip(m['title'], 60)}"); os.remove(path); return None
    m['url'] = url; return w, h, dur, clean


def media(job, slot, story, meta):
    """Pictures and clips for every line on its own: a search built from what that line names, each hit scored
    against the line, only hits that clearly fit are downloaded, and pictures or clips showing text are dropped."""
    sys.path.insert(0, HERE)
    lines = (jload(os.path.join(job, 'script.json')) or {}).get('lines') or []
    ctxs = line_contexts(lines, meta.get('beats') or [])
    jsave(os.path.join(job, 'lines.json'), ctxs)
    os.makedirs(os.path.join(job, 'img'), exist_ok=True); os.makedirs(os.path.join(job, 'vid'), exist_ok=True)
    hits, seen_q = [], {}
    if story.get('image', {}).get('url') and re.search(r'\b(NASA|JPL|NOAA|USGS)\b', story['image'].get('credit', '')):
        hits.append({'url': story['image']['url'], 'title': story['image'].get('alt') or story['title'], 'desc': story['title'],
                     'kw': '', 'credit': story['image']['credit'], 'license': 'Public domain', 'src': 'story'})
    queries = [c['query'] for c in ctxs if c['query']] + list((meta.get('search') or [])[:3])
    for q in queries:
        if q.lower() in seen_q: continue
        seen_q[q.lower()] = 1
        found = (nasa_search(q, 'image', 8) + nasa_search(q, 'video', 4) if slot == 'space' else []) + \
                commons_search(q, False, 6) + commons_search(q, True, 3)
        for m in found: m['q'] = q; hits.append(m)
    uniq = {}
    for m in hits: uniq.setdefault(m.get('href') or m.get('url'), m)
    hits = list(uniq.values())
    # per line: the best few hits that clearly fit, downloaded until each line has 2 pictures (and a clip if one fits)
    got, nimg, nvid, tried = [], 0, 0, set()
    for li, ctx in enumerate(ctxs):
        ranked = sorted(((score(ctx, m), k) for k, m in enumerate(hits)), reverse=True)
        have_img = sum(1 for g in got if not g.get('video') and score(ctx, g) >= MIN_SCORE)
        have_vid = sum(1 for g in got if g.get('video') and score(ctx, g) >= MIN_SCORE)
        for sc, k in ranked:
            if sc < MIN_SCORE or (have_img >= 2 and have_vid >= 1): break
            m = hits[k]; key = id(m)
            if key in tried: continue
            if m.get('video'):
                if have_vid >= 1 or nvid >= 6: continue
                tried.add(key); ext = '.webm' if (m.get('url') or '').endswith('.webm') else '.mp4'
                path = os.path.join(job, 'vid', f'v{nvid + 1:02d}{ext}'); r = fetch_video(m, path)
                if r:
                    nvid += 1; have_vid += 1
                    m.update(key='vid/' + os.path.basename(path), w=r[0], h=r[1], dur=r[2], clean=r[3]); got.append(m)
            else:
                if have_img >= 2 or nimg >= 24: continue
                tried.add(key); path = os.path.join(job, 'img', f'm{nimg + 1:02d}.jpg'); size = fetch_image(m, path)
                if size:
                    nimg += 1; have_img += 1; m.update(key=f'm{nimg:02d}', w=size[0], h=size[1]); got.append(m)
        print(f"  line {li + 1}: {have_img} pictures, {have_vid} clips fit ({ctx['query'] or 'no named thing'})")
    for m in got: m.pop('href', None)
    jsave(os.path.join(job, 'credits.json'), got)
    print(f"  media: {nimg} pictures, {nvid} clips")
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
    """shorts/voice.py: every word checked by dictionary and by ear; a line still wrong after every take fails the short."""
    add_outro(job)
    vpy = next((p for p in (os.path.join(VOICE_DIR, 'venv', 'Scripts', 'python.exe'), os.path.join(VOICE_DIR, 'venv', 'bin', 'python')) if os.path.exists(p)), None)
    if not vpy: raise Fail(f'voice venv not found in {VOICE_DIR}')
    r = subprocess.run([vpy, os.path.join(HERE, 'voice.py'), job], cwd=VOICE_DIR, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=3600, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    out = (r.stdout + r.stderr).strip().splitlines()
    print('  ' + '\n  '.join(l for l in out if l.startswith(('line ', 'VOICE', '  FLAG'))))
    if any(l.startswith('VOICE_FLAGGED') for l in out):
        raise Fail('voice: a word was still said wrong after every take, see voice_report.json')
    if r.returncode != 0 or not os.path.exists(os.path.join(job, 'timing.json')): raise Fail('voice failed: ' + (out[-1] if out else '?'))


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


FIGURE = re.compile(
    r"(?:(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.?|January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?"
    r"|\$\s?\d[\d,.]*(?:\s+(?:thousand|million|billion|trillion))?"
    r"|\d[\d,.]*\s?(?:%|percent)"
    r"|\d[\d,.]*(?:\s+(?:thousand|million|billion|trillion))?\s+[a-z][a-z-]+(?:\s+[a-z][a-z-]+)?"
    r"|\b(?:19|20)\d\d\b", re.I)
UNIT_STOP = set('the a an and of to in on at by for with from is was are were has have will that this it its'.split())


def figure(line, headline=''):
    """The date or number a fact card shows for a line: 'Jan. 4, 2027', '$4.1 billion', '3 orbital vehicles'."""
    found = []
    for m in FIGURE.finditer(line):
        f = m.group(0).strip(' ,.')
        if re.search(r"[A-Z][\w'-]*\s$", line[:m.start()]) and not re.match(r'\$|[A-Z]', f): continue  # Falcon 9, Artemis 2
        ws = f.split()
        while len(ws) > 1 and ws[-1].lower() in UNIT_STOP: ws.pop()  # '3 vehicles to' -> '3 vehicles'
        f = ' '.join(ws)
        if re.fullmatch(r'\d[\d,.]*', f) and not re.fullmatch(r'(?:19|20)\d\d', f): continue
        found.append(f)
    norm = lambda x: re.sub(r'[^a-z0-9]', '', x.lower())
    for f in found:  # prefer one the headline above the card doesn't already show
        if norm(f) != norm(headline): return f
    return found[0] if found else ''


def shots(job, slot, meta, creds):
    """One shot per line: the clip or picture that best shows what the line names (a clip when it fits as well as
    the best picture), never one used before. A line that names nothing new keeps the previous picture on screen.
    No fitting picture: a SciVigil fact card with the line's date or number."""
    tim = jload(os.path.join(job, 'timing.json'))
    lines = tim['lines']; dur = round(tim['duration'], 2)
    beats = meta.get('beats') or []; qi = meta.get('quote_line', -1); q = meta.get('quote') or {}
    rnd = random.Random(hashlib.md5(job.encode()).hexdigest())
    n = len(lines) - (1 if len(lines) > 1 and lines[-1].get('text', '').strip() == OUTRO else 0)
    ctxs = line_contexts([ln.get('text', '') for ln in lines[:n]], beats)
    # each line starts when its first word is spoken, so the headline, picture and caption change together
    starts = [0.0] + [round(max(0.0, (ln['words'][0][1] if ln.get('words') else ln['start']) - 0.08), 2) for ln in lines[1:]]
    T0 = [starts[i] for i in range(n)]; T1 = [starts[i + 1] if i + 1 < n else dur for i in range(n)]
    # best fits first across the whole short: each picture or clip goes to the line it shows best, used once.
    # A clip counts half a point more than a picture (moving footage), if it has enough text-free seconds.
    pairs = []
    for i in range(n):
        if i == qi and q.get('text'): continue
        need = T1[i] - T0[i] + 0.6
        for m in creds:
            sc = score(ctxs[i], m)
            if sc < MIN_SCORE: continue
            if m.get('video'):
                if not any(c[1] - c[0] >= need for c in m.get('clean', [[0, m.get('dur', 0)]])): continue
                sc += 0.5
            pairs.append((sc, -i, m['key']))
    byk = {m['key']: m for m in creds}; given, used = {}, set()
    for sc, mi, k in sorted(pairs, reverse=True):
        if -mi in given or k in used: continue
        given[-mi] = byk[k]; used.add(k)
    sh, ovs, labels, plan = [], [], [], []
    for i in range(n):
        t0, t1 = T0[i], T1[i]; need = t1 - t0 + 0.6
        b = beats[i] if i < len(beats) and isinstance(beats[i], dict) else {}
        ctx = ctxs[i]; ovs.append([t0, t1, b.get('kicker', ''), b.get('headline', ''), b.get('sub', '')])
        if i == qi and q.get('text'):
            pics = sorted((m for m in creds if not m.get('video') and m['key'] not in used), key=lambda m: -score(ctx, m))
            bg = pics[0]['key'] if pics and score(ctx, pics[0]) >= MIN_SCORE else None
            if bg: used.add(bg)
            sh.append([t0, 'quote', bg, q['text'], '', q.get('who', '')]); labels.append([t0, t1, clip(q.get('who'), 60)])
            plan.append(f'{i + 1}: quote'); continue
        m = given.get(i)
        if m:
            if m.get('video'):
                c = next(c for c in sorted(m.get('clean', [[0, m['dur']]])) if c[1] - c[0] >= need)
                sh.append([t0, 'vfit', m['key'], round(c[0] + min(1.0, (c[1] - c[0] - need) / 2), 2)])
            else:
                sh.append([t0, 'fit', m['key'], 1.0, round(1.035 + rnd.uniform(0, 0.01), 3)])
            labels.append([t0, t1, short_credit(m)]); plan.append(f"{i + 1}: {m['key']} ({clip(m['title'], 50)})")
        elif (ctx['inherited'] and sh and sh[-1][1] in ('fit', 'vfit') and labels and
              not words(byk.get(sh[-1][2], {}).get('title', '')) & PEOPLE):
            labels[-1][1] = t1; plan.append(f'{i + 1}: same picture as line {i}')  # same subject: keep it on screen
        else:
            sh.append([t0, 'fact', figure(ctx['line'], b.get('headline', '')), ''])  # the kicker is already above it
            plan.append(f'{i + 1}: fact card ({sh[-1][2] or "topic"})')
    src = ', '.join(s['name'] for s in (meta.get('sources') or [])[:2])
    out = {'dur': dur, 'topic': TOPIC[slot], 'source': src, 'shots': sh, 'ovs': ovs, 'labels': labels}
    if n < len(lines):  # SciVigil end card comes up right after the last story line, before the outro is said
        out['outro'] = round(min(starts[n], lines[n - 1].get('end', starts[n]) + 0.15), 2)
    jsave(os.path.join(job, 'shots.json'), out)
    print('  ' + '\n  '.join(plan))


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
