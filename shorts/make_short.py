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
STEPS = ['pick', 'write', 'media', 'rank', 'voice', 'shots', 'mix', 'render', 'review']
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
No first person (I, we, our, us). No questions to the viewer. No dashes. Plain words a 12 year old can follow. Each line is one sentence of 8 to 20 words and names the thing it is about (the spacecraft, robot, company, place or person) instead of it or they, so a picture of that thing can be found.
Return JSON only:
{"title": "YouTube title, max 70 characters, plain facts",
 "lines": ["9 to 11 narration sentences, 140 to 165 words in total. Line 1 states the news itself. The last line says what the source says happens next, with its date when the source gives one."],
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
    if not 9 <= len(lines) <= 11: errs.append(f'{len(lines)} lines, need 9 to 11')
    if not 135 <= n <= 170: errs.append(f'{n} words, need 140 to 165')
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
    if EVENT.search(title + ' ' + m.get('kw', '')) and not EVENT.search(ctx['line']): return -99  # truck arrivals, media days
    if m.get('video') and (NOT_CLIPS.search(title) or any(int(y) < datetime.date.today().year - 8 for y in re.findall(r'\b(?:19|20)\d\d\b', title))):
        return -99  # promos, interviews, talks and old footage are not shown for a news line
    st = lambda ws: {w[:-1] if len(w) > 4 and w.endswith('s') and not w.endswith('ss') else w for w in ws}  # landers = lander
    E = st(set().union(*[words(e) for e in ctx['ents']]) - GENERIC - STOP) if ctx['ents'] else set()
    T, K, V = st(words(title) - STOP), st(words(more) - STOP), st(set(ctx['vis']))
    sc = 3 * len((E - COMMON) & T) + len(E & COMMON & T) + len(E & (K - T)) + len(V & T) + 0.5 * len(V & (K - T))
    if any(len(e.split()) > 1 and e.lower() in title.lower() for e in ctx['ents']): sc += 2
    if words(title) & PEOPLE or re.search(r'\b(portrait|headshot)\b', more, re.I):
        # a picture of people only fits a line about a person (someone who said, leads or flies) named in its title
        names = {w.lower() for e in ctx['ents'] for w in e.split()} - GENERIC
        if not (PERSON_LINE.search(ctx['line']) and names & words(title)): return -99
    return sc


MIN_SCORE = 3      # keyword score for a candidate to be judged by eye (CLIP) at all; see rank.py
CAND_SCORE = 1     # downloaded as a candidate when it shares at least a name or a visible thing with a line
CLIP_MIN = float(os.environ.get('SV_CLIP_MIN', 0.20))     # how much a picture must look like its line (CLIP cosine)
CLIP_MARGIN = float(os.environ.get('SV_CLIP_MARGIN', 0.03))  # ... and more than like any "not this" prompt
EVENT = re.compile(r'\b(arrival|arrives|arrived|media day|encapsulat\w*|ceremony|promo|promos|trailer|teaser|unboxing|'
                   r'shipping|shipped|transport\w*|truck|offload\w*|briefing|panel|award\w*|visit\w*|tour|reception|'
                   r'ribbon|groundbreaking|signing|exhibit\w*|booth|open house|parade|rally)\b', re.I)
NOT_CLIPS = re.compile(r'\b(interview|lecture|talk|talks|webinar|q ?& ?a|show|episode|podcast|live|livestream|broadcast|'
                       r'countdown|news conference|hangout|vlog|music|song|parody|day|week|month)\b', re.I)
COMMON = set('sun earth moon space star stars sky planet planets rocket satellite spacecraft robot robots ai'.split())


def fetch_image(m, path):
    url = m.get('url') or (nasa_asset(m) if m.get('src') == 'nasa' else None)
    if not url: return None
    try: size = save_img(get(url, 60, True), path)
    except Exception: return None
    if not size: return None
    from PIL import Image
    import textcheck
    if textcheck.has_text(Image.open(path), strict=True):  # big title text too ('GIANT COSMIC CAT SPOTTED!')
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


def gov(url):
    """US government sites: their pictures and video are public domain, so the article's own media can be used."""
    h = urllib.parse.urlparse(url or '').hostname or ''
    return h.endswith('.gov') or h.endswith('.mil')


def article_media(story):
    """The source article's own pictures and video (og:image, figures, mp4 links), only from .gov pages."""
    out = []
    for src in (story.get('sources') or [])[:3]:
        u = src.get('url') if isinstance(src, dict) else None
        if not gov(u): continue
        try: page = get(u, 30).decode('utf-8', 'replace')
        except Exception: continue
        title = clean_html((re.search(r'<title>(.*?)</title>', page, re.S) or [None, story.get('title', '')])[1])
        urls = re.findall(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)', page)
        for im in re.finditer(r'<img\b[^>]*>', page):
            tag = im.group(0); srcs = re.findall(r'(?:src|data-src)=["\']([^"\']+)', tag)
            ss = re.findall(r'srcset=["\']([^"\']+)', tag)
            if ss: srcs = [ss[0].split(',')[-1].strip().split(' ')[0]] + srcs
            alt = clean_html((re.search(r'alt=["\']([^"\']*)', tag) or [None, ''])[1])
            for x in srcs[:1]: urls.append((x, alt))
        vids = re.findall(r'(https?://[^"\'\s>]+\.mp4)', page)
        seen = set()
        for x in urls:
            x, alt = (x if isinstance(x, tuple) else (x, title))
            x = urllib.parse.urljoin(u, html.unescape(x))
            if x in seen or not re.search(r'\.(jpe?g|png|webp)(\?|$)', x, re.I) or re.search(r'logo|icon|avatar|sprite|badge', x, re.I): continue
            seen.add(x)
            out.append({'url': x, 'title': alt or title, 'desc': story.get('title', ''), 'kw': '', 'credit': urllib.parse.urlparse(u).hostname,
                        'license': 'Public domain', 'src': 'article'})
        for x in list(dict.fromkeys(vids))[:3]:
            if gov(x): out.append({'url': x, 'title': title, 'desc': story.get('title', ''), 'kw': '', 'credit': urllib.parse.urlparse(u).hostname,
                                   'license': 'Public domain', 'video': True, 'src': 'article'})
    return out[:16]


def svs_search(q, n=4):
    """NASA Scientific Visualization Studio: visualizations and animations (heliosphere, L1, orbits, magnetic fields).
    The page data is walked for any image or movie file of at least 1000 px, whatever its layout."""
    res = None
    for api in (f'https://svs.gsfc.nasa.gov/api/search/?search={urllib.parse.quote(q)}',
                f'https://svs.gsfc.nasa.gov/api/search?query={urllib.parse.quote(q)}'):
        try: res = json.loads(get(api, 30)); break
        except Exception: continue
    if res is None: return []
    items = res.get('results', res) if isinstance(res, dict) else res
    out = []
    for it in (items or [])[:n]:
        if not isinstance(it, dict) or not it.get('id'): continue
        try: d = json.loads(get(f"https://svs.gsfc.nasa.gov/api/{it['id']}", 30))
        except Exception: continue
        title = clean_html(d.get('title') or it.get('title') or ''); desc = clean_html(d.get('description') or '')[:600]
        files = []

        def walk(x):
            if isinstance(x, dict):
                u = x.get('url')
                if isinstance(u, str) and re.search(r'\.(jpe?g|png|tif|mp4|mov)$', u, re.I) and (x.get('width') or 1000) >= 1000:
                    files.append((u, int(x.get('width') or 0)))
                for v in x.values(): walk(v)
            elif isinstance(x, list):
                for v in x: walk(v)
        walk(d)
        img = sorted((f for f in files if re.search(r'\.(jpe?g|png)$', f[0], re.I)), key=lambda f: -f[1])
        mov = sorted((f for f in files if f[0].lower().endswith('.mp4')), key=lambda f: -f[1])
        base = {'title': title, 'desc': desc, 'kw': ' '.join(d.get('keywords') or []) if isinstance(d.get('keywords'), list) else '',
                'credit': "NASA's Scientific Visualization Studio", 'license': 'Public domain', 'src': 'svs'}
        if img: out.append({**base, 'url': img[0][0]})
        if mov: out.append({**base, 'url': mov[0][0], 'video': True})
    return out


def media(job, slot, story, meta):
    """Candidates for every line: the source article's own media (.gov), NASA visualizations (SVS), the NASA library
    and Wikimedia Commons, searched with what each line names. Everything that shares a name or a visible thing
    with a line is downloaded (pictures or video stretches showing text are dropped); rank.py then judges by eye."""
    sys.path.insert(0, HERE)
    lines = (jload(os.path.join(job, 'script.json')) or {}).get('lines') or []
    ctxs = line_contexts(lines, meta.get('beats') or [])
    jsave(os.path.join(job, 'lines.json'), ctxs)
    os.makedirs(os.path.join(job, 'img'), exist_ok=True); os.makedirs(os.path.join(job, 'vid'), exist_ok=True)
    hits = article_media(story)
    print(f'  article: {len(hits)} pictures and clips')
    if story.get('image', {}).get('url') and gov(story['image']['url']):
        hits.append({'url': story['image']['url'], 'title': story['image'].get('alt') or story['title'], 'desc': story['title'],
                     'kw': '', 'credit': story['image'].get('credit', ''), 'license': 'Public domain', 'src': 'article'})
    # each line's query, each named thing on its own (James Webb Space Telescope, Hubble Space Telescope), the story's searches
    each = [e for c in ctxs for e in c['ents'] if words(e) - GENERIC - STOP - COMMON]
    queries = list(dict.fromkeys(q for q in [c['query'] for c in ctxs if c['query']] + each + list((meta.get('search') or [])[:4])))
    n_svs = 0
    for q in queries:
        found = []
        if slot == 'space':
            sv = svs_search(q); n_svs += len(sv)
            found += sv + nasa_search(q, 'image', 8) + nasa_search(q, 'video', 4)
        found += commons_search(q, False, 6) + commons_search(q, True, 3)
        for m in found: m['q'] = q; hits.append(m)
    if slot == 'space': print(f'  NASA visualizations: {n_svs}')
    uniq = {}
    for m in hits: uniq.setdefault(m.get('href') or m.get('url'), m)
    hits = list(uniq.values())
    trusted = lambda m: m.get('src') in ('article', 'svs')  # on the story by where they come from
    got, nimg, nvid, tried = [], 0, 0, set()
    for li, ctx in enumerate(ctxs):
        ranked = sorted(((10 if trusted(m) and score(ctx, m) > -99 else score(ctx, m), k) for k, m in enumerate(hits)), reverse=True)
        have = sum(1 for g in got if score(ctx, g) >= CAND_SCORE or trusted(g))
        for sc, k in ranked:
            if sc < CAND_SCORE or have >= 8: break
            m = hits[k]
            if id(m) in tried: continue
            tried.add(id(m))
            if m.get('video'):
                if nvid >= 8: continue
                ext = '.webm' if (m.get('url') or '').endswith('.webm') else '.mp4'
                path = os.path.join(job, 'vid', f'v{nvid + 1:02d}{ext}'); r = fetch_video(m, path)
                if r:
                    nvid += 1; have += 1
                    m.update(key='vid/' + os.path.basename(path), w=r[0], h=r[1], dur=r[2], clean=r[3]); got.append(m)
            else:
                if nimg >= 36: continue
                path = os.path.join(job, 'img', f'm{nimg + 1:02d}.jpg'); size = fetch_image(m, path)
                if size:
                    nimg += 1; have += 1; m.update(key=f'm{nimg:02d}', w=size[0], h=size[1]); got.append(m)
        print(f"  line {li + 1}: {have} candidates ({ctx['query'] or 'no named thing'})")
    for m in got: m.pop('href', None)
    jsave(os.path.join(job, 'credits.json'), got)
    print(f"  media: {nimg} pictures, {nvid} clips to judge")
    if not got: raise Fail('media: no pictures found for any line')
    return got


def rank(job):
    """shorts/rank.py in the voice venv: CLIP scores every candidate against every line by what it shows."""
    vpy = next((p for p in (os.path.join(VOICE_DIR, 'venv', 'Scripts', 'python.exe'), os.path.join(VOICE_DIR, 'venv', 'bin', 'python')) if os.path.exists(p)), None)
    if not vpy: raise Fail(f'voice venv not found in {VOICE_DIR}')
    r = subprocess.run([vpy, os.path.join(HERE, 'rank.py'), job], cwd=VOICE_DIR, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=3600, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
    out = (r.stdout + r.stderr).strip().splitlines()
    if not any(l.startswith('RANK_OK') for l in out):
        raise Fail('rank: pictures could not be judged: ' + ' | '.join(out[-4:]))
    print('  ' + next(l for l in out if l.startswith('RANK_OK')))


# ------------------------------------------------------------------ voice
OUTRO = 'Like the video if you want.'  # last spoken line of every short (Tommy, Dec 15)


def add_outro(job):
    p = os.path.join(job, 'script.json'); sc = jload(p)
    if sc and sc.get('lines'):
        if sc['lines'][-1].strip() != OUTRO: sc['lines'].append(OUTRO)
        sc['outro_gap'] = 0.9  # end card is on screen just before the outro line, with no long silence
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
    ms, pos = [], 0
    while (m := FIGURE.search(line, pos)):  # a skipped match must not hide the date right after it ('point 2 on Dec. 8')
        ms.append(m); pos = m.start() + 1
    for m in ms:
        if any(o.start() < m.start() < o.end() for o in ms if o is not m and o.start() < m.start()) and m.start() > 0 and not line[m.start() - 1].isspace(): continue
        f = m.group(0).split(',')[0].strip(' ,.') if not re.match(r'[A-Z][a-z]+\.?\s+\d', m.group(0)) else m.group(0).strip(' ,.')
        if re.search(r'\b(point|phase|stage|flight|level|block|pad|number|no\.?)\s$', line[:m.start()], re.I): continue
        if m.start() and line[m.start() - 1].isalpha(): continue  # the 2 of L2, the 9 of B9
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


def fact_text(line, headline=''):
    """What a fact card shows: the line's date or number; with none, the line's main name or thing. Never blank."""
    f = figure(line, headline)
    if f: return f
    norm = lambda x: re.sub(r'[^a-z0-9]', '', x.lower())
    for e in sorted(entities(line), key=len, reverse=True):
        if norm(e) != norm(headline) and norm(e) not in norm(headline): return e
    ws = [w for w in re.findall(r"[A-Za-z][\w'-]+", line) if w.lower() not in STOP and len(w) > 3]
    return ' '.join(ws[-3:]) or clip(line, 30)


def assign(W):
    """Rows to columns, at most one each, with the largest total weight (Hungarian method). W: rows x cols."""
    n, m = len(W), len(W[0]) if W else 0
    if not n or not m: return []
    big = max(max(r) for r in W) + 1
    size = max(n, m)
    C = [[(big - W[i][j]) if i < n and j < m else big for j in range(size)] for i in range(size)]
    u, v, p, way = [0.0] * (size + 1), [0.0] * (size + 1), [0] * (size + 1), [0] * (size + 1)
    for i in range(1, size + 1):
        p[0] = i; j0 = 0; minv = [float('inf')] * (size + 1); usedc = [False] * (size + 1)
        while True:
            usedc[j0] = True; i0 = p[j0]; delta = float('inf'); j1 = 0
            for j in range(1, size + 1):
                if not usedc[j]:
                    cur = C[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]: minv[j] = cur; way[j] = j0
                    if minv[j] < delta: delta = minv[j]; j1 = j
            for j in range(size + 1):
                if usedc[j]: u[p[j]] += delta; v[j] -= delta
                else: minv[j] -= delta
            j0 = j1
            if p[j0] == 0: break
        while True:
            j1 = way[j0]; p[j0] = p[j1]; j0 = j1
            if not j0: break
    return [(p[j] - 1, j - 1) for j in range(1, size + 1) if p[j] and p[j] - 1 < n and j - 1 < m]


def storyboard(job):
    """storyboard.jpg: one row per line with its time, its words and what is on screen (picture, clip frame or
    fact card) with source and scores, so the picks can be checked before a render."""
    from PIL import Image, ImageDraw, ImageFont
    pl = jload(os.path.join(job, 'plan.json')) or {}; rows = pl.get('lines', [])
    if not rows: return
    fd = os.path.join(HERE, 'fonts')
    fnt = lambda n, z: ImageFont.truetype(os.path.join(fd, n), z) if os.path.exists(os.path.join(fd, n)) else ImageFont.load_default()
    f1, f2 = fnt('Inter-SemiBold.otf', 26), fnt('Inter-Medium.otf', 20)
    RW, RH, TW = 1600, 230, 360
    sb = Image.new('RGB', (RW, RH * len(rows)), (16, 18, 26)); d = ImageDraw.Draw(sb)
    for k, r in enumerate(rows):
        y = k * RH; key = r.get('key')
        th = None
        try:
            if key and key.startswith('vid/'):
                fr = os.path.join(job, 'work_frame.jpg')
                subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-ss', f"{r.get('at') or 1:.2f}", '-i', os.path.join(job, key), '-frames:v', '1', fr], stdin=subprocess.DEVNULL)
                th = Image.open(fr).convert('RGB')
            elif key:
                th = Image.open(os.path.join(job, 'img', key + '.jpg')).convert('RGB')
        except Exception: th = None
        if th:
            th.thumbnail((TW, RH - 20)); sb.paste(th, (10, y + 10))
        else:
            d.rectangle((10, y + 10, 10 + TW, y + RH - 10), fill=(30, 40, 70))
            d.text((20, y + 20), ('FACT CARD: ' + str(r.get('text_card') or r.get('text', ''))[:24]) if r['kind'] == 'fact' else r['kind'], font=f1, fill=(255, 140, 40))
        x = TW + 30
        d.text((x, y + 12), f"{r['line']}.  {r['t0']:.1f} to {r['t1']:.1f} s   {r['kind']}", font=f1, fill=(255, 140, 40))
        words_ = r.get('text', ''); lines_, cur = [], ''
        for w in words_.split():
            if d.textlength(cur + ' ' + w, font=f2) > RW - x - 20: lines_.append(cur); cur = w
            else: cur = (cur + ' ' + w).strip()
        lines_.append(cur)
        for j, ln in enumerate(lines_[:4]): d.text((x, y + 52 + j * 28), ln, font=f2, fill=(235, 235, 240))
        if r.get('title') is not None:
            d.text((x, y + RH - 58), f"{r.get('src')}: {r.get('title')}"[:110], font=f2, fill=(160, 170, 190))
            d.text((x, y + RH - 32), f"looks like the line {r.get('clip')} | looks like '{r.get('not_this_what')}' {r.get('not_this')} | title words {r.get('keywords')}",
                   font=f2, fill=(160, 170, 190))
        d.line((0, y + RH - 1, RW, y + RH - 1), fill=(50, 55, 70))
    sb.save(os.path.join(job, 'storyboard.jpg'), quality=88)
    print('  storyboard: ' + os.path.join(job, 'storyboard.jpg'))


def shots(job, slot, meta, creds):
    """One shot per line: the clip or picture that best shows what the line names (a clip when it fits as well as
    the best picture), never one used before. A line that names nothing new keeps the previous picture on screen.
    No fitting picture: a SciVigil fact card with the line's date or number."""
    tim = jload(os.path.join(job, 'timing.json'))
    lines = tim['lines']; dur = round(lines[-1]['end'] + 0.1, 2)  # the video ends right after the last word
    beats = meta.get('beats') or []; qi = meta.get('quote_line', -1); q = meta.get('quote') or {}
    rnd = random.Random(hashlib.md5(job.encode()).hexdigest())
    n = len(lines) - (1 if len(lines) > 1 and lines[-1].get('text', '').strip() == OUTRO else 0)
    ctxs = line_contexts([ln.get('text', '') for ln in lines[:n]], beats)
    # each line starts when its first word is spoken, so the headline, picture and caption change together
    starts = [0.0] + [round(max(0.0, (ln['words'][0][1] if ln.get('words') else ln['start']) - 0.08), 2) for ln in lines[1:]]
    T0 = [starts[i] for i in range(n)]; T1 = [starts[i + 1] if i + 1 < n else dur for i in range(n)]
    rk = (jload(os.path.join(job, 'rank.json')) or {}).get('scores', {})
    byk = {m['key']: m for m in creds}
    story_w = set().union(set(), *[words(e) for c in ctxs for e in c['ents']]) - GENERIC - STOP - COMMON
    allents = [e for c in ctxs for e in c['ents'] if words(e) - GENERIC - STOP - COMMON]
    main = max(allents, key=lambda e: (sum(e.lower() in c['line'].lower() or bool(words(e) & words(c['line'])) for c in ctxs), -allents.index(e))) if allents else ''

    def on_story(m):
        """The source article's own media, or a NASA visualization whose title names something the story names
        (not Trojan asteroids or a cosmic cat for a Roman telescope story)."""
        return m.get('src') == 'article' or (m.get('src') == 'svs' and bool(words(m.get('title', '')) & story_w))

    def fits(i, m):
        """(fits, CLIP score, keyword score): a picture fits a line when it looks like the line (CLIP) more than
        like any 'not this' prompt and isn't ruled out by its title (people, events, promos)."""
        kw = score(ctxs[i], m)
        r = rk.get(m['key'])
        if kw <= -99 or not r or not (kw >= MIN_SCORE or on_story(m)): return False, 0.0, kw
        c = r['lines'][i]
        if m.get('video') and not any(cc[1] - cc[0] >= T1[i] - T0[i] + 0.6 for cc in m.get('clean', [[0, m.get('dur', 0)]])):
            return False, c, kw
        return (c >= CLIP_MIN and c > r['neg'] + CLIP_MARGIN), c, kw

    # every line gets the best picture it can have while the most lines get one (assignment, each used once)
    slots = [i for i in range(n) if not (i == qi and q.get('text'))]
    F = {(i, m['key']): fits(i, m) for i in slots for m in creds}
    W = [[(1000 + 100 * F[i, m['key']][1] + 2 * min(F[i, m['key']][2], 6) + (1 if m.get('video') else 0)) if F[i, m['key']][0] else 0
          for m in creds] for i in slots]
    given = {}
    for r_, c_ in assign(W):
        if W[r_][c_] > 0: given[slots[r_]] = creds[c_]
    used = {m['key']: 1 for m in given.values()}
    # a line with nothing of its own: the best fitting picture from a line at least two away (each shown 3 times at most)
    for i in slots:
        if i in given: continue
        opts = [(F[i, k][1], k) for k in used if used[k] < 3 and F[i, k][0] and
                all(abs(i - j) >= 2 for j, g in given.items() if g['key'] == k)]
        if opts:
            k = max(opts)[1]; given[i] = byk[k]; used[k] += 1
            continue
        # no figure to show either ('view wide swath' is no fact card): the story's main subject, already shown,
        # stays a picture for this line (Roman for a Roman story), never on the next line, 3 times at most
        if figure(ctxs[i]['line']): continue
        subj = words(main) - GENERIC - STOP - COMMON if main else set()
        opts = [(rk[k]['lines'][i] if k in rk else 0, k) for k in used if used[k] < 3 and subj & words(byk[k].get('title', ''))
                and all(abs(i - j) >= 2 for j, g in given.items() if g['key'] == k)]
        if opts:
            k = max(opts)[1]; given[i] = byk[k]; used[k] += 1
    sh, ovs, labels, plan, vend = [], [], [], [], {}
    for i in range(n):
        t0, t1 = T0[i], T1[i]; need = t1 - t0 + 0.6
        b = beats[i] if i < len(beats) and isinstance(beats[i], dict) else {}
        ctx = ctxs[i]; ovs.append([t0, t1, b.get('kicker', ''), b.get('headline', ''), b.get('sub', '')])
        if i == qi and q.get('text'):
            pics = sorted((m for m in creds if not m.get('video') and m['key'] not in used and fits(i, m)[0]), key=lambda m: -fits(i, m)[1])
            bg = pics[0]['key'] if pics else None
            if bg: used[bg] = 1
            sh.append([t0, 'quote', bg, q['text'], '', q.get('who', '')]); labels.append([t0, t1, clip(q.get('who'), 60)])
            plan.append({'line': i + 1, 'kind': 'quote', 'key': bg, 'clip': fits(i, byk[bg])[1] if bg else None}); continue
        m = given.get(i)
        if m:
            ok_, c, kw = fits(i, m); r = rk.get(m['key'], {})
            if m.get('video'):
                cc = next(cc for cc in sorted(m.get('clean', [[0, m['dur']]])) if cc[1] - cc[0] >= need)
                st_ = round(cc[0] + min(1.0, (cc[1] - cc[0] - need) / 2), 2)
                later = [c_ for c_ in sorted(m.get('clean', [])) if c_[1] - max(c_[0], vend.get(m['key'], 0)) >= need]
                if m['key'] in vend and later: st_ = round(max(later[0][0], vend[m['key']]), 2)  # shown again: the next stretch
                vend[m['key']] = st_ + need
                sh.append([t0, 'vfit', m['key'], st_]); at = st_ + (t1 - t0) / 2
            else:
                sh.append([t0, 'fit', m['key'], 1.0, round(1.035 + rnd.uniform(0, 0.01), 3)]); at = None
            labels.append([t0, t1, short_credit(m)])
            plan.append({'line': i + 1, 'kind': sh[-1][1], 'key': m['key'], 'title': clip(m.get('title', ''), 70), 'src': m.get('src'),
                         'clip': round(c, 3), 'not_this': round(r.get('neg', 0), 3), 'not_this_what': r.get('neg_what'), 'keywords': kw, 'at': at})
        elif (ctx['inherited'] and sh and sh[-1][1] in ('fit', 'vfit') and labels):
            labels[-1][1] = t1; plan.append({'line': i + 1, 'kind': 'same', 'key': sh[-1][2]})  # same subject: keep it on screen
        else:
            sh.append([t0, 'fact', fact_text(ctx['line'], b.get('headline', '')), ''])  # the kicker is already above it
            plan.append({'line': i + 1, 'kind': 'fact', 'text_card': sh[-1][2]})
    for p_ in plan:
        print('  {line}: {kind} {key}'.format(line=p_['line'], kind=p_['kind'], key=p_.get('key') or p_.get('text_card') or '') +
              (f" clip {p_['clip']} vs not-this {p_['not_this']} ({p_['not_this_what']}), {p_['src']}: {p_['title']}" if p_.get('title') is not None else ''))
    jsave(os.path.join(job, 'plan.json'), {'lines': [{**p_, 'text': ctxs[p_['line'] - 1]['line'], 't0': T0[p_['line'] - 1], 't1': T1[p_['line'] - 1]}
                                                    for p_ in plan], 'clip_min': CLIP_MIN})
    src = ', '.join(s['name'] for s in (meta.get('sources') or [])[:2])
    out = {'dur': dur, 'topic': TOPIC[slot], 'source': src, 'shots': sh, 'ovs': ovs, 'labels': labels}
    if n < len(lines):  # SciVigil end card comes up right after the last story line, before the outro is said
        out['outro'] = round(min(starts[n], lines[n - 1].get('end', starts[n]) + 0.15), 2)
    jsave(os.path.join(job, 'shots.json'), out)
    storyboard(job)


# ------------------------------------------------------------------ mix
def mix(job):
    v = os.path.join(job, 'voice.wav'); out = os.path.join(job, 'mix.wav')
    dur = jload(os.path.join(job, 'shots.json'))['dur'] + 0.6
    md = os.environ.get('SV_MUSIC', os.path.join(SHORTS_DIR, 'music'))
    tracks = sorted(f for f in os.listdir(md) if f.lower().endswith(('.mp3', '.wav', '.m4a', '.flac'))) if os.path.isdir(md) else []
    if tracks:
        t = os.path.join(md, tracks[int(hashlib.md5(job.encode()).hexdigest(), 16) % len(tracks)])
        fc = (f'[1:a]volume=0.12,afade=t=in:d=0.8,afade=t=out:st={max(0, dur - 2.0):.2f}:d=2.0[m];'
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
    opt = {argv[i]: argv[i + 1] for i in range(1, len(argv) - 1) if argv[i].startswith('--') and argv[i] != '--plan-only'}
    date = opt.get('--date', datetime.date.today().isoformat())
    job = opt.get('--job') or os.path.join(SHORTS_DIR, f'short-{date}-{slot}')
    steps = opt.get('--steps', ','.join(STEPS)).split(',')
    if '--plan-only' in argv: steps = [x for x in steps if x not in ('mix', 'render', 'review')]  # stop at the storyboard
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
            elif step == 'rank': rank(job)
            elif step == 'voice': voice(job)
            elif step == 'shots': shots(job, slot, meta, creds)
            elif step == 'mix': mix(job)
            elif step == 'render': render(job); finish(job, slot, meta, creds)
            elif step == 'review':
                r = subprocess.run([sys.executable, os.path.join(HERE, 'review.py'), job], capture_output=True, text=True, encoding='utf-8', errors='replace')
                print('  ' + ((r.stdout + r.stderr).strip().splitlines() or ['review: no output'])[-1])
    except (Fail, sv_llm.LLMError) as e:
        print(f'SHORT_FAILED {step}: {e}'); return 1
    except Exception as e:
        print(f'SHORT_FAILED {step}: {type(e).__name__}: {e}'); return 1
    print('SHORT_OK ' + job)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
