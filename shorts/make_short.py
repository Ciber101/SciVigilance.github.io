#!/usr/bin/env python3
"""Make one SciVigil short end to end with scripts. Qwen only writes the text.

  python shorts/make_short.py SLOT [--date YYYY-MM-DD] [--steps pick,media,rank,write,voice,shots,mix,render,review] [--job DIR]
SLOT: space | ai | robots | all (the three in a row).   Last line: SHORT_OK <job dir>  or  SHORT_FAILED <step>: <why>   (exit 0 / 1)

Media first, then words (Tommy, Dec 16): every line has a picture or clip of exactly what it says, or retells an
article sentence shown on a quote card. No fact cards.
Steps (each writes into the job folder, so a failed run can be resumed with --steps):
  pick    newest story for the slot from the site's explained stories, not used before          -> story.json
  media   the source articles' text and quotable sentences (source.json); what the story is about (each named
          spacecraft or mission, each thing you can see, its Lagrange point); pictures and clips of each from the
          article (.gov), NASA visualizations, the NASA library and Wikimedia Commons (PD, CC0, CC BY), kept only
          when the title names that subject; text on screen dropped (a labeled diagram of the place is kept)
                                                                                       -> img/, vid/, credits.json
  rank    shorts/rank.py: CLIP checks each item looks like its own title, not a truck, logo or slide -> rank.json
  place   (only with a kept script) pictures placed again on script.json, no Qwen    -> meta.json
  write   Qwen writes 9 to 11 lines, each naming the item (M#) or article sentence (Q#) it is shown with.
          Checked by script: the item's title shows what the line is about (Webb line: Webb; L2 line: L2), a quote
          line keeps 5 or more of the sentence's words in order, facts and numbers from the source only, no
          opinions, no first person. Up to 3 tries.                                    -> script.json, meta.json
  voice   shorts/voice.py: the classic voice (as Qwen's pipeline made it), name takes, every word checked
                                                                                       -> voice.wav, timing.json
  shots   per line its item, checked again; storyboard.jpg; any line whose picture doesn't show what it says
          stops the short here, before rendering                                       -> shots.json, plan.json
  mix     voice + music bed (SV_MUSIC folder, optional), loudness -14 LUFS             -> mix.wav
  render  shorts/render.py (template v2, article quote card)                           -> final.mp4
  review  shorts/review.py: frames, contact sheets, timeline                           -> review/
Env: SV_SHORTS_DIR (default ~/ShortsRender), SV_VOICE_DIR (default ~/ShortsRender/voicetest), SV_MUSIC.
"""
import datetime, hashlib, html, json, math, os, random, re, shutil, subprocess, sys, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
os.environ.setdefault('SV_JOB', 'shorts-writer')
import lexicon, pagetext, sv_llm, tts_normalize, writer  # noqa: E402
sys.path.insert(0, HERE)
import subject as S  # noqa: E402

HOME = os.path.expanduser('~')
SHORTS_DIR = os.environ.get('SV_SHORTS_DIR', os.path.join(HOME, 'ShortsRender'))
VOICE_DIR = os.environ.get('SV_VOICE_DIR', os.path.join(SHORTS_DIR, 'voicetest'))
USED = os.path.join(ROOT, 'work', 'shorts_used.json')
REJECTED = os.path.join(ROOT, 'work', 'shorts_rejected.json')   # stories the final gate threw out
WRITER = os.environ.get('SV_SHORTS_WRITER', 'claude')   # Tommy, Dec 17: Claude writes the shorts and checks them, no Qwen
UA = {'User-Agent': 'SciVigilShorts/1.1 (https://ciber101.github.io/SciVigilance.github.io; science news shorts) python-urllib'}
STEPS = ['pick', 'media', 'rank', 'write', 'place', 'voice', 'shots', 'mix', 'render', 'review']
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
    """Fetch, with more tries after a busy reply (Wikimedia and SVS answer 429 or 5xx when busy). Wikimedia files are
    paced a second apart: render 35 (Dec 16) lost Roman's own pictures and its 360 animation to 429s in a row."""
    import time, urllib.error
    url = re.sub(r'[^\x00-\x7f]', lambda c: urllib.parse.quote(c.group()), url)   # 'California’s' in a file name
    wm = 'wikimedia.org' in (urllib.parse.urlparse(url).hostname or '')
    for n in range(5 if wm else 3):
        if wm:
            gap = 1.2 - (time.time() - get.last); get.last = time.time()
            if gap > 0: time.sleep(gap)
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()
            return r if binary else r.decode('utf-8', 'ignore')
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or n == (4 if wm else 2): raise
            ra = e.headers.get('Retry-After', '') if e.headers else ''
            time.sleep(min(60, int(ra)) if ra.isdigit() else 5 + 10 * n); continue
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if n == (4 if wm else 2): raise
        time.sleep(3 + 7 * n)


get.last = 0.0


def why(e):
    """'HTTPError 429' rather than just 'HTTPError', so a failed download says what refused it."""
    return f"{type(e).__name__}{' ' + str(e.code) if getattr(e, 'code', None) else ''}"


# Every picture and clip a short used is kept here, so a later story on the same subject still finds it on a day
# a search comes back short (Dec 16: the L2 diagrams found on Dec 15 were not returned the next day).
LIB = os.path.join(SHORTS_DIR, 'media_library')


def lib_load():
    return jload(os.path.join(LIB, 'index.json'), []) or []


def lib_keep(job, got):
    os.makedirs(LIB, exist_ok=True)
    idx = {m['url']: m for m in lib_load() if m.get('url')}
    for m in got:
        src = os.path.join(job, m['key'] if m['key'].startswith('vid/') else os.path.join('img', m['key'] + '.jpg'))
        if not m.get('url') or not os.path.exists(src): continue
        name = hashlib.sha1(m['url'].encode()).hexdigest()[:16] + os.path.splitext(src)[1]
        if not os.path.exists(os.path.join(LIB, name)): shutil.copyfile(src, os.path.join(LIB, name))
        keep = {k: m[k] for k in ('title', 'desc', 'kw', 'credit', 'license', 'src', 'url', 'video', 'text') if k in m}
        idx[m['url']] = dict(keep, file=name, q='library')
    jsave(os.path.join(LIB, 'index.json'), list(idx.values()))


def words(s): return set(re.findall(r'[a-z0-9]{3,}', s.lower()))


# ------------------------------------------------------------------ pick
ROUNDUP = re.compile(r'video[- ]friday|round[- ]?up|\bweekly\b|this[- ]week[- ]in|\bdigest\b|newsletter|\btop[- ]\d+\b|best[- ]of|'
                     r'podcast|webinar|events?[- ]calendar|live[- ]?blog|\bquiz\b|\bepisode[- ]?\d+|\bcall[- ]for\b|\bwebcast\b|\bsale\b|\bdeals?\b|'
                     r'on[- ]this[- ]day|sets? coverage|media advisory|^multimedia:|photo[- ]of[- ]the[- ]day|image[- ]of[- ]the[- ]day|'
                     # Dec 17 (v37): a tutorial's write-up (FEAR) is talks and speakers, no one news subject
                     r'\btutorials?\b|\bworkshops?\b|\bsymposium\b|\bseminars?\b|summer[- ]school', re.I)   # episode N: a podcast's show notes
OUTLET = re.compile(r'\b(senior editor|editor[- ]in[- ]chief|columnist|column|readers|subscrib\w+|newsletter|podcast|webinar|the source|this article|the article|(?:blog|events?|next|this) post)\b(?!-)', re.I)   # Dec 17 (v22): 'The source says more Moon coverage comes next week, with an astronomy events post'


# Tommy (Dec 15): science is 'space first and foremost'. Dec 17 (v18): the newest story won and a squid venom paper came
# out, with no pictures of its own. A space story from the last 4 days now comes before any other science.
SPACE_SINCE = (datetime.date.today() - datetime.timedelta(days=4)).isoformat()


MIN_SOURCE_WORDS = 220   # different words of source text a script needs (one sentence counted once)


# Dec 17 (v30): DeepMind's own 'How Gemini 4 is helping scientists' post was the same news as v9's 'Google shares
# case studies of Gemini models' (CASP17, AlphaFold, Antigravity, Rubisco) under different words. The names and codes
# a text repeats are its fingerprint: two texts sharing 5 or more, at least half of the smaller set, are one story.
KEY_SKIP = set('the a an in on at for and but or of to with from by as it its this that these those we our they their he she his her '
               'you when while after before since during across over under into about than then there here what which who how why if '
               'each every some all most more many new one two three first last now today however also still even just not no so such '
               'both other another january february march april may june july august september october november december monday '
               'tuesday wednesday thursday friday saturday sunday image photo credit read share sign subscribe newsletter mr ms dr '
               'prof university institute science news researchers scientists research team study earth space nasa dec '
               # Dec 17 (v43): Gemini Live 1 was skipped as "the same news" as Gemini Decision 2; they shared only the
               # company and its usual places (Google, AI Studio, API, the Artificial Analysis index), like NASA for space
               'google openai microsoft meta anthropic nvidia amazon apple deepmind api studio cloud github hugging face '
               'artificial analysis index benchmark model models'.split())


SKY_EVENTS = {'full moon', 'supermoon', 'eclipse', 'solar eclipse', 'lunar eclipse', 'meteor shower', 'meteor', 'comet', 'conjunction',
              'aurora', 'blood moon', 'blue moon', 'equinox', 'solstice', 'planet parade', 'occultation'}

def story_keys(body):
    c = {}
    for m in re.finditer(r"(?<![.!?]\s)\b([A-Z][A-Za-z\d]*|[A-Za-z]*\d+[A-Za-z][A-Za-z\d]*)\b", body or ''):
        if m.start() == 0: continue
        w = m.group(1).lower()
        if len(w) < 3 or w in KEY_SKIP: continue
        c[w] = c.get(w, 0) + 1
    return {w for w, n in c.items() if n >= 2}


def same_story(a, b):
    o = a & b
    return len(o) >= 5 and len(o) >= 0.5 * max(1, min(len(a), len(b)))


ROBOT_W = re.compile(r'\b(robot\w*|humanoids?|droids?|exoskeletons?|drones?|autonomous (?:vehicles?|cars?|trucks?|machines?)|'
                     r'self-driving|manipulators?|grippers?|quadrupeds?|cobots?|embodied)\b', re.I)


# Dec 17 (v49): the robot was named SMASH, and its pictures were Super Smash Bros, a riot ('Smash McDonalds'), a 1933 tennis
# smash and an army gun sight. On the AI and robots slots a one-word name is also an everyday word or another thing's
# name, so a file found by it counts only when its title, caption or categories also say what kind of story this is.
SLOT_CTX = {
    'robots': re.compile(r'\b(robot\w*|humanoids?|androids?|exoskeletons?|quadrupeds?|cobots?|embodied|grippers?|actuators?)\b', re.I),
    'ai': re.compile(r'\b(AI|A\.I\.|artificial intelligence|machine learning|deep learning|neural|chatbots?|LLMs?|language models?|'
                     r'GPUs?|chips?|semiconductors?|software|computing|computers?|data ?cent\w*|algorithm\w*|robot\w*|smartphones?)\b', re.I)}
SLOT_Q = {'robots': 'robot', 'ai': 'AI'}


def robot_story(title, body):
    """A robots-slot story is about robots: the title says so, or the opening and the whole text keep coming back to them."""
    if ROBOT_W.search(title): return True
    w = body.split()
    return len(ROBOT_W.findall(' '.join(w[:150]))) >= 3 and len(ROBOT_W.findall(body)) * 1000 >= 12 * max(1, len(w))


def pick(job, slot):
    # a short the gate threw out after it was finished isn't used (Dec 17, v45: its story stayed in the used list)
    gone = {r.get('title') for r in jload(REJECTED, []) or []}
    used = [u for u in jload(USED, []) or [] if u.get('title') not in gone]
    old = [x.get('title', '') for x in (jload(os.path.join(ROOT, 'data', 'shorts.json'), {}) or {}).get('shorts', [])]
    par = os.path.dirname(os.path.normpath(job))
    def thrown(d):   # a test whose last story the gate threw out: that story wasn't used up (it gets its second try)
        t = (jload(os.path.join(par, d, 'story.json'), {}) or {}).get('title', '')
        return bool(t) and any(r.get('title') == t for r in jload(os.path.join(par, d, 'rejected.json'), []) or [])
    if os.path.basename(os.path.normpath(job)).startswith('short-test-'):   # Dec 17: each test run takes a story no earlier test had
        old += [(jload(os.path.join(par, d, 'story.json'), {}) or {}).get('title', '') for d in os.listdir(par)
                if d.startswith('short-test-') and os.path.join(par, d) != os.path.normpath(job) and not thrown(d)]
    seen = [words(t) for t in [u['title'] for u in used] + old if t]
    done = {t for t in [u.get('title', '') for u in used] + old if t}
    _ok = []

    def old_keys():   # the source texts of earlier tests, and of jobs whose story became a short
        if not _ok:
            for d in os.listdir(par):
                dp = os.path.join(par, d)
                if dp == os.path.normpath(job) or not os.path.isfile(os.path.join(dp, 'source.json')): continue
                if d.startswith('short-test-') and thrown(d): continue
                sj = jload(os.path.join(dp, 'source.json'), {}) or {}
                t = sj.get('story') or ''
                if d.startswith('short-test-') or t in done: _ok.append((t, story_keys(sj.get('body', '')), dp))
            _ok.append(('', set(), ''))
        return _ok
    # pages already made into a short (or a test), by url, so a reworded title of the same article is not picked again
    urls = set()
    for x in used + [x for x in (jload(os.path.join(ROOT, 'data', 'shorts.json'), {}) or {}).get('shorts', [])]:
        if isinstance(x, dict): urls |= {x.get('url')} | {y.get('url') for y in x.get('sources', []) or [] if isinstance(y, dict)}
    if os.path.basename(os.path.normpath(job)).startswith('short-test-'):
        for d in os.listdir(par):
            if d.startswith('short-test-') and os.path.join(par, d) != os.path.normpath(job):
                # a test whose story the gate threw out didn't use it up; the rejected list below decides
                thrown_u = {u for r in (jload(os.path.join(par, d, "rejected.json"), []) or []) for u in r.get("urls", [])}
                urls |= {y.get('url') for y in (jload(os.path.join(par, d, 'story.json'), {}) or {}).get('sources', []) or []} - thrown_u
    for f in SLOT_FILES[slot]:   # the slot's own stories under the site's longer titles
        urls |= {y.get('url') for st in (jload(os.path.join(ROOT, 'data', f), {}) or {}).get('stories', []) for y in st.get('sources', [])
                 if words(st['title']) and any(len(words(st['title']) & o) / max(1, len(words(st['title']))) > 0.5 for o in seen)}
    # thrown out by the gate: never again in the same job; elsewhere a story gets a second try (Dec 17: v43, v44 and v45
    # were each thrown out for a fault of the pipeline, fixed the same hour), and is dropped after its second rejection
    urls |= {u for r in (jload(os.path.join(job, 'rejected.json'), []) or []) for u in r.get('urls', [])}
    nrej = {}
    for r in jload(REJECTED, []) or []:
        for u in set(r.get('urls', [])): nrej[u] = nrej.get(u, 0) + 1
    urls |= {u for u, k in nrej.items() if k >= 2}
    cands = []
    for f in SLOT_FILES[slot]:
        for s in (jload(os.path.join(ROOT, 'data', f), {}) or {}).get('stories', []):
            if s.get('tag') not in SLOT_TAGS[slot]: continue
            if ROUNDUP.search(s.get('title', '') + ' ' + s.get('url', '') + ' ' + ' '.join(x.get('url', '') for x in s.get('sources', []) or [])):
                continue   # Dec 17: a weekly video roundup gave a script about the column, its editor and an events calendar
            if any(x.get('url') in urls for x in s.get('sources', []) or [] if isinstance(x, dict)): continue   # Dec 17 (v15): same article, reworded title
            w = words(s['title'])
            if any(len(w & o) / max(1, len(w)) > 0.5 for o in seen): continue
            rank = (1 if slot == 'space' and s.get('tag') == 'Space' and s.get('date', '') >= SPACE_SINCE else 0, s.get('date', ''))
            cands.append((rank, s))
    if not cands or slot == 'space' and not any(r[0][0] for r in cands):   # Dec 17: every story of the slot was used (or no
        # space one is left): take the newest unused one from the site's wider news list
        lt = jload(os.path.join(ROOT, 'data', 'latest.json'), {}) or {}
        pool = lt.get('robots', []) if slot == 'robots' else lt.get('ai', []) if slot == 'ai' else \
            [a for a in lt.get('articles', []) if set(a.get('tags') or []) & set(SLOT_TAGS['space'])]
        for a in pool:
            if not a.get('url') or a['url'] in urls or ROUNDUP.search(a.get('title', '') + ' ' + a['url']): continue
            w = words(a['title'])
            if any(len(w & o) / max(1, len(w)) > 0.5 for o in seen): continue
            tag = next((t for t in a.get('tags') or [] if t in SLOT_TAGS[slot]), SLOT_TAGS[slot][0])
            st = {'title': a['title'], 'tag': tag, 'date': a.get('date', ''), 'paragraphs': [a.get('summary', '')] if a.get('summary') else [],
                  'sources': [{'name': a.get('source', ''), 'url': a['url'], 'date': a.get('date', '')}]}
            if a.get('image'): st['image'] = {'url': a['image'], 'credit': a.get('source', ''), 'alt': a['title']}
            rank = (1 if slot == 'space' and tag == 'Space' and a.get('date', '') >= SPACE_SINCE else 0, a.get('date', ''))
            cands.append((rank, st))
    if not cands: raise Fail('no new story for this slot in the site data')
    cands.sort(key=lambda x: x[0], reverse=True)
    # Dec 17 (v21): a NASA photo post ('Great Egret at NASA Kennedy') had 80 words of text, so the short said one
    # paragraph over 11 lines on one crop. A story needs enough source text for a script; thin ones are remembered.
    thin_p = os.path.join(ROOT, 'work', 'shorts_thin.json'); thin = jload(thin_p, []) or []
    s = None
    for _, c in cands[:8]:
        cu = [x.get('url') for x in c.get('sources', []) or [] if isinstance(x, dict)]
        if any(u in thin for u in cu): continue
        sents = dict.fromkeys(re.sub(r'\s+', ' ', x).strip() for x in re.split(r'(?<=[.!?])\s+', source_text(job, c)['body']))
        n = len(' '.join(sents).split())
        if n >= MIN_SOURCE_WORDS and slot == 'robots' and not robot_story(c.get('title', ''), ' '.join(sents)):
            # Dec 17 (v36): NVIDIA and AWS's cloud GPU launch ('Advancing Agentic and Physical AI') took the robots slot
            print(f'  skipped (not about robots): {c["title"]}'); continue
        if n >= MIN_SOURCE_WORDS:
            # Dec 17 (v29): New Atlas's '$20,000 robot butler' was Voxel again, a week after TechCrunch's Voxel story made
            # a short. A story whose main subject an earlier short was about is skipped, unless that subject is in the news
            # all the time (Hubble, OpenAI: in 3 or more of the site's titles).
            try:
                sb = story_subjects(c, source_text(job, c)['body'])
            except Exception:
                sb = []
            mn = sb[0]['about'] if sb and sb[0]['kind'] == 'named' else ''
            # Dec 17 (v44): 'Gemini Decision 2' made test v31, then came back from another site led by 'Google'.
            # A product name of two or more words that an earlier short's title already carries is the same news.
            pn = next((x['about'] for x in sb if x['kind'] == 'named' and len(S.tok(x['about'])) >= 2 and x['about'] != mn
                       and not set(S.tok(x['about'])) <= GENERIC_NAME and any(re.search(r'(?<![\w-])' + re.escape(x['about']) + r'(?![\w-])', t, re.I)
                                                                             for t in [u.get('title', '') for u in used] + old if t)), '')
            if pn:
                print(f'  skipped (an earlier short was about {pn}): {c["title"]}'); continue
            rx_ = re.compile(r'(?<![\w-])' + re.escape(mn) + r'(?![\w-])', re.I) if mn else None
            if rx_ and not set(S.tok(mn)) <= GENERIC_NAME and any(rx_.search(t) for t in [u.get('title', '') for u in used] + old if t):
                every = [st.get('title', '') for f in SLOT_FILES[slot] for st in (jload(os.path.join(ROOT, 'data', f), {}) or {}).get('stories', [])]
                if sum(1 for t in every if rx_.search(t)) < 3:
                    print(f'  skipped (an earlier short was about {mn}): {c["title"]}'); continue
            ck = story_keys(source_text(job, c)['body'])
            dup = next((t for t, k, _ in old_keys() if same_story(ck, k)), None)
            # Dec 17 (v32): Live Science's 'Cold Moon' supermoon was v22's 'Yule Moon' (Universe Today): one sky event under
            # two names. Two stories about the same kind of sky event within 10 days are one story.
            sky = {x['about'] for x in sb if x['kind'] == 'thing' and x['about'] in SKY_EVENTS}
            if not dup and len(sky) >= 2:
                for t, _, dp in old_keys():
                    if not dp: continue
                    ost = jload(os.path.join(dp, 'story.json'), {}) or {}
                    try: dd = abs((datetime.date.fromisoformat(ost.get('date', '')[:10]) - datetime.date.fromisoformat(c.get('date', '')[:10])).days)
                    except ValueError: continue
                    if dd > 10: continue
                    try: osb = story_subjects(ost, (jload(os.path.join(dp, 'source.json'), {}) or {}).get('body', ''))
                    except Exception: continue
                    if len(sky & {x['about'] for x in osb if x['kind'] == 'thing'}) >= 2: dup = t; break
            if dup:
                print(f'  skipped (the same news as an earlier short, "{dup}"): {c["title"]}'); continue
            s = c; break
        print(f'  skipped (only {n} words of source text): {c["title"]}')
        thin = (thin + [u for u in cu if u])[-300:]; os.makedirs(os.path.dirname(thin_p), exist_ok=True); jsave(thin_p, thin)
    if s is None: raise Fail('no new story with enough source text for this slot')
    if (jload(os.path.join(job, 'story.json'), {}) or {}).get('title') not in (None, s['title']):   # Dec 17: a new story in an old job
        for f in ('script.json', 'meta.json', 'credits.json'):
            if os.path.exists(os.path.join(job, f)): os.remove(os.path.join(job, f))
    jsave(os.path.join(job, 'story.json'), s)
    print('  story:', s['title'])
    return s


# ------------------------------------------------------------------ write
SYSTEM = """You write the narration for a SciVigil short: a 50 to 57 second vertical news video about one science, space, AI or robotics story.
Write it like a clear news short: line 1 states the news itself, then how and why it happened, the key numbers, and the last line says what happens next for the main subject, with its date when the source gives one. Never mention the source, the article, the website or its next post.
Use ONLY facts stated in the SOURCE TEXT. Every number, name and date must appear in it. Keep the source's own hedges with its facts: "about 1.5 million km", "could last at least 20 years", "may be", "most of", "nearly all" stay as the source has them.
NO OPINIONS EVER: no hype words (breakthrough, groundbreaking, exciting, huge, incredible, stunning and the like), no predictions, no judgments, no "this matters because". Never use should, must, need to, hope, believe, important or essential, even when the source or a quoted person does: say what was done or found instead. Say what happened, who did it, how, and what the source says comes next.
Say each fact once: a distance, date or number appears in one line only (give miles and km together in that one line). Each line makes sense heard alone: never start with "The same", "Likewise", "Similarly" or "As with", and never lean on an earlier line's words. After line 1, call the main subject by its short name (Roman, Webb, Hubble). Stay on the main subject: another company, robot or product the source mentions gets one line at most, and only where the source compares it to the main subject.
No first person (I, we, our, us). No questions to the viewer. No dashes. No star catalog codes like V3101 Cyg or AU Mic: name the object in plain words (the system, the star). Plain words a 12 year old can follow. Each line is one sentence of 8 to 20 words and names the thing it is about (the spacecraft, robot, company, place or thing) instead of it or they.
Keep every fact exactly as the source states it: the same count, singular or plural, unit and name (the source's 'the legal test' is never 'legal tests').

Return JSON only:
{"title": "YouTube title, max 70 characters, plain facts",
 "lines": [{"say": "the narration sentence", "kicker": "2 to 5 words", "headline": "1 to 4 words", "sub": "3 to 7 words or empty", "from": "the one source sentence this line is based on, copied word for word from SOURCE TEXT"}]}
9 to 11 lines, 125 to 148 words in total (the video must stay under 60 seconds; names said letter by letter, like G P T or H T T P, take longer to say, so use fewer words when the story has them).
kicker, headline and sub are shown on screen while the line is read; the headline is a short fact from the line (a number with its unit, a name, a place). They only say what that line says: no number the line doesn't say."""


# Views and judgments, checked even when the source uses the words: a quote card and the narration state facts only.
VIEW = re.compile(r"\b(should|must|ought|need(?:s|ed)? to|important|importance|makes? a difference|hope[sd]?|hopeful|believe[sd]?|"
                  r"feel[s]?|proud|excit\w*|thrill\w*|best|worst|great(?:est)?|critical(?:ly)?|essential|urgent(?:ly)?|"
                  r"wonderful|beautiful|amazing|incredible|delighted|pleased|happy|sad|worr(?:y|ied|ies)|fear[s]?|"
                  r"clearly|obviously|of course|simply|just the beginning|new era|future of|just (?=\d)|only (?=\d+ ?%)|"
                  # Dec 17 (v27): 'Social awareness may matter as much as robot dexterity and data' was the writer's view
                  r"(?:may|might|could|can|will|would) (?:matter|count)|matter(?:s|ed)? (?:as much|more|most|less)|more important|"
                  r"the real (?:challenge|problem|test)|(?:may|might|could|will|would) (?:one day|someday|eventually)|one day be|"
                  # Dec 17 (v33): 'Software releases will keep improving Stretch's throughput': a promise, not a fact
                  r"will (?:keep|continue to) (?:improv\w*|get(?:ting)? better|grow\w*|become more|advanc\w*|expand\w*)|will only get better)\b", re.I)   # v28: a prediction

# A sentence where the writers say what they hope for, not what happened
WISH = re.compile(r"\b(?:we|I)(?:'re|'m| are| am)? (?:so |very |really )?(?:excited|hop(?:e|ing)|look(?:ing)? forward|eager|wish|dream|envision|imagine)\b|"
                  r"\b(?:we|I) (?:firmly |strongly )?(?:believe|think|predict|anticipate|are confident|am confident|bet)\b|"   # v34: 'We believe that 2027 will be the year'

                  r"\b(?:is|are) (?:adamant|convinced|certain|sure)\b|\binsist(?:s|ed)? that\b|"   # v35: 'The team is adamant that resolving these ... will require'
                  r"\b(?:we|I) (?:want|would like|aim|plan) to\b|\ba future (?:with|where|in which)\b|\bwe (?:can|could) (?:imagine|picture)\b", re.I)


def view_hit(line, source=''):
    """The first view word in a line. Dec 17 (v37): the FEAR workshop's name (Formal Ethical Agents and Robots) is an
    acronym, not the feeling; a capitalized name the source writes the same way (Best Buy) is a name too."""
    for m in VIEW.finditer(line):
        w = m.group(0)
        if re.fullmatch(r'[A-Z]{2,}', w): continue
        if m.start() > 0 and w[:1].isupper() and source and re.search(r'[a-z,]\s+' + re.escape(w) + r'\b', source): continue
        return w
    return ''


def norm_q(s): return re.sub(r'\s+', ' ', re.sub(r'[“”"‘’\']', '', s)).strip().lower()



NUMW = {w: str(i) for i, w in enumerate('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen '
                                         'fifteen sixteen seventeen eighteen nineteen twenty'.split())}
NUMW.update({w: str(20 + 10 * i) for i, w in enumerate('thirty forty fifty sixty seventy eighty ninety'.split(), 1)})


def nums(s):
    """The numbers in a text, digits or words, as strings ('five' -> '5', '1,000' -> '1000')."""
    # Dec 17 (v35): the 1 of TRAPPIST-1 (or K2-18, GPT-5) is part of a name, not a count: 'any TRAPPIST-1 planet' became 1 PLANET
    out = {x.replace(',', '').rstrip('.') for x in re.findall(r'(?<![A-Za-z]-)(?<![A-Za-z])\d[\d,.]*', s)}
    out |= {NUMW[w] for w in re.findall(r'[a-z]+', s.lower()) if w in NUMW}
    return out


def fix_beats(lines, beats):
    """On screen text says only what its line says (Tommy, Dec 16: the 20 years line showed FIVE YEARS PLANNED).
    A kicker, headline or sub with a number the line doesn't say is dropped; a headline is replaced by the kicker
    when the kicker passes, else by the line's first number with the word after it. Returns the lines left unfixable."""
    bad = []
    for i, (l, b) in enumerate(zip(lines, beats)):
        have = nums(l); ok = lambda t: nums(t) <= have
        if not ok(b.get('sub', '')): b['sub'] = ''
        if not ok(b.get('headline', '')):
            if b.get('kicker') and ok(b['kicker']) and nums(b['kicker']): b['headline'], b['kicker'] = b['kicker'], ''
            else:
                m = re.search(r'(?<![A-Za-z]-)(?<![A-Za-z])\b(\d[\d,.]*\s+\w+(?:\s+(?:km|miles|years|kg))?)', l)
                if m: b['headline'] = m.group(1).rstrip('.,')
                elif b.get('kicker') and ok(b['kicker']) and said(b['kicker'], l): b['headline'], b['kicker'] = b['kicker'], ''
                else: bad.append(i + 1)
        if not ok(b.get('kicker', '')): b['kicker'] = ''
        # and only words the line says (Dec 16 frames: "Future mission", "Opposite the sun", "Webb images planets")
        if not said(b.get('sub', ''), l): b['sub'] = ''
        if not said(b.get('kicker', ''), l): b['kicker'] = ''
        if not said(b.get('headline', ''), l) and b.get('kicker'): b['headline'], b['kicker'] = b['kicker'], ''
        wd = lambda t: set(re.findall(r'[a-z0-9]+', (t or '').lower())) - SAID_SKIP
        if b.get('kicker') and wd(b['kicker']) and wd(b['kicker']) <= wd(b.get('headline', '')): b['kicker'] = ''   # EXOPLANETS over EXOPLANETS
        if b.get('sub') and wd(b['sub']) <= wd(b.get('headline', '')): b['sub'] = ''
        if nums(b.get('kicker', '')) and nums(b.get('headline', '')) and nums(b['kicker']) != nums(b['headline']): b['kicker'] = ''  # FIVE YEARS over 20 YEARS
        # the line's hedges stay on screen (Dec 16 review: 20 YEARS for "at least 20 years", "Expanding universe" for "may be accelerating")
        hl = b.get('headline', '')
        for n in sorted(nums(hl), key=len, reverse=True):
            hm = re.search(HEDGE + r'\s+(?:a\s+)?' + re.escape(n), l, re.I) or re.search(HEDGE + r'\s+[\d,.]*' + re.escape(n), l, re.I)
            if hm and not re.match(HEDGE, hl.strip(), re.I):
                b['headline'] = re.match(HEDGE, hm.group(0), re.I).group(0).upper() + ' ' + hl.strip(); break
        mod = re.search(r'\b(may|might|could)\b', l, re.I)
        if mod:
            pre = l[:mod.start()]
            for k in ('sub', 'kicker'):
                if b.get(k) and not said(b[k], pre): b[k] = ''
    return bad


SAID_SKIP = set('and the of to a an in on at by for with from is are its it as or vs too also'.split())


def said(text, line):
    """Every word of an on screen text is in its spoken line (matched on its first 5 letters, numbers by value)."""
    stem = lambda w: re.sub(r'(ing|ed|es|e|s)$', '', w)[:5] if len(w) > 3 else w
    join = lambda t: re.sub(r'([a-z])-([a-z])', r'\1\2', (t or '').lower())   # close-up is one word: "close planets" is not said
    have = {stem(w) for w in re.findall(r"[a-z0-9]+", join(line))} | nums(line)
    for w in re.findall(r"[a-z0-9]+", join(text)):
        if w in SAID_SKIP or w in nums(text): continue
        if stem(w) not in have: return False
    return True


def look_words(title):
    return {w for w in words(no_ids(title)) if w not in STOP and w not in GENERIC and not w.isdigit()}


def alike(t1, t2):
    """Two items that look the same on screen: titles that share most of their words (Roman 360 and Roman Beauty Pass)."""
    a, b = look_words(t1), look_words(t2)
    return bool(a and b) and len(a & b) / len(a | b) >= 0.5


BACKREF = re.compile(r'^\s*(the same|same goes|same is|likewise|similarly|as with|this is also|that is also|also like)\b', re.I)
DIST = re.compile(r'\b\d[\d,.]*\s*(?:million|billion|thousand)?\s*(?:miles|km|kilometers|kilometres|light[- ]years)\b|'
                  r'\b(?:a|one)\s+(?:million|billion|thousand)\s+(?:miles|km|kilometers|kilometres|light[- ]years)\b', re.I)
HEDGE = r'(?:about|around|roughly|nearly|almost|approximately|more than|over|at least|up to|as many as|as much as)'
NUMPH = r'((?:\d[\d,.]*|a|one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|fifty|hundred)\s+(?:million|billion|thousand|hundred)?\s*[a-z]+)'


def dropped_hedges(line, source):
    """Number phrases the source gives with a hedge ('about a million miles', 'at least 20 years') that the line says
    without it (Dec 16 review: 'a million miles', and '20 YEARS' for 'could persist for at least 20')."""
    out = []
    for m in re.finditer(HEDGE + r'\s+' + NUMPH, source, re.I):
        ph = re.sub(r'\s+', ' ', m.group(1).lower()).strip()
        if len(ph.split()) < 2: continue
        low = re.sub(r'\s+', ' ', line.lower())
        for k in re.finditer(re.escape(ph), low):
            before = low[max(0, k.start() - 24):k.start()]
            if not re.search(HEDGE + r'\s*$', before) and not re.search(r'\(\s*$', before):
                out.append(re.sub(r'\s+', ' ', m.group(0))); break
    return sorted(set(out))


UNIT = r'(years?|months?|days?|hours?|minutes?|km|kilometers|miles|percent|meters|feet|kg|tons|light-years)'


def autofix(lines, source):
    """Fixes the script makes itself instead of asking the writer again: the source's own words put back.
    'our planet' (quoted from NASA) is Earth; a hedge the source gives goes back in front of its number
    ('about a million miles'); a number the line ends on gets the unit the source gives it ('at least 20 years')."""
    out = []
    for l in lines:
        l = re.sub(r'\bour planet\b', 'Earth', l); l = re.sub(r'\bOur planet\b', 'Earth', l)
        for ph in dropped_hedges(l, source):
            hm = re.match(HEDGE + r'\s+(.*)$', ph, re.I)
            if hm:
                k = re.search(re.escape(hm.group(1)), l, re.I)
                if k: l = l[:k.start()] + hm.group(0).split()[0] + (' ' + hm.group(0).split()[1] if hm.group(0).lower().startswith(('more than', 'at least', 'up to', 'as many', 'as much')) else '') + ' ' + l[k.start():]
        bn = re.search(r'\b(\d[\d,.]*?)([.!]?)$', l.strip())
        if bn:
            um = re.search(r'\b' + re.escape(bn.group(1)) + r'\s+' + UNIT + r'\b', source, re.I)
            if um: l = l.strip()[:bn.start(2)] + ' ' + um.group(1) + bn.group(2)
        out.append(l)
    return out


RESEARCH_ORG = re.compile(r'\b(University|Universit\w+|Institute|College|School|Academy|Laborator\w+)\b')   # who did the research, never a rival


def off_subject(lines, title, body):
    """Lines about another company, robot or person the source only mentions for comparison (Dec 16: the Voxel short
    spent two lines on Figure AI and Sunday). One such line is allowed. Places and the outro don't count."""
    # Dec 17: a science story whose subject has no name ("Earth's oldest crystals") names the researchers' universities,
    # places and instruments; there is no named subject to stray from, so only stories about a named one are checked
    mk = S.main_keys(title, title_ents(body))
    if not mk or set(w for ph in mk for w in ph) <= GENERIC_NAME: return []   # 'Venus' alone: no named subject to stray from
    gen = {'ai', 'labs', 'lab', 'robotics', 'inc', 'corp', 'systems', 'technologies', 'dynamics', 'the'}
    def key(e): return frozenset(words(e.lower()) - STOP - gen)
    def place(e): return re.search(r"\b(in|at|outside|near|across|from)\s+(?:the\s+)?(?:(?:[A-Z][\w.]*\s)*[A-Z][\w.]*'s\s+)?" + re.escape(e), ' '.join(lines)) is not None
    def name_in_body(e):   # a word that only starts a sentence ("Researchers", "Hot") is a name only where the source capitalizes it mid-sentence
        return ' ' in e or not re.match(r'[A-Z][a-z]+$', e) or re.search(r'[a-z,]\s+' + re.escape(e) + r'\b', body) is not None
    cnt, be = {}, set(entities(body))
    for e in be:   # 'Figure' inside 'Figure AI' is not counted twice
        n = body.count(e) - sum(body.count(f) for f in be if f != e and e in f)
        cnt[key(e)] = cnt.get(key(e), 0) + max(n, 0)
    top = max(cnt.values() or [0])
    ok = {key(e) for e in title_ents(body)(title)} | {k for k, c in cnt.items() if c >= max(3, 0.4 * top)}   # its main people too
    okw = set().union(*ok) if ok else set()
    bs = re.split(r'(?<=[.!?])\s+', body)
    said = set().union(set(), *[key(e) - {'said', 'says'} for e in be if not S.OUTLET.search(e) and any(S.is_sayer(e, x) for x in bs if e in x)])
    bad = []
    for i, l in enumerate(lines):
        if i == len(lines) - 1 and re.search(r'\blike the video\b', l, re.I): continue
        es = [e for e in entities(l) if key(e) and not place(e) and name_in_body(e) and not RESEARCH_ORG.search(e)
              and not key(e) & said]   # Dec 17 (v18): the scientists the story quotes are no other subject
        if es and not any(key(e) & okw for e in es): bad.append((i, es))
    if len(bad) <= 1: return []
    return [f"lines {', '.join(str(i + 1) for i, _ in bad)} are about {', '.join(e for _, es in bad for e in es)}, not the story's "
            f"main subject; keep at most one line on them and spend the rest on the main subject"]


MAX_SYLLABLES = 305   # Dec 17 (v16): weighted for names and numbers (see spoken_syllables); was 290 plain. Dec 17 tests, voice with the outro: 259 syllables ran 53.8 s, 290 ran 57.9 s, 296 ran 59.2 s, 307 ran 62.6 s


SAY_NUM = set('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen '
              'nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion trillion point'.split())


def spoken_syllables(lines):
    """How long the lines take to say, in syllables as the voice says them (numbers, codes and spelled letters written
    out, each letter one), plus what slows the voice down: 2 for each brand or code name in capitals (DeepSeek, NGINX)
    and 0.4 for each number word. Dec 17 tests: plain text ran 5.5 syllables a second; v16, with 65 number words and
    9 brand names, ran 4.8, and 296 plain syllables took 61.7 s."""
    t = tts_normalize.normalize(' '.join(lines), [], respell=False).lower()
    ws = re.findall(r"[a-z]+", t)
    sy = sum(max(1, len(re.findall(r'[aeiouy]+', w[:-1] if len(w) > 2 and w.endswith('e') and not w.endswith('le') else w))) for w in ws)
    caps = len(re.findall(r'\b[A-Z][a-z]*[A-Z]\w*|\b[A-Z]{2,}\b', ' '.join(lines)))
    return round(sy + 2 * caps + 0.4 * sum(w in SAY_NUM for w in ws))


# a star catalog code with a constellation's short form ('V3101 Cyg', 'AU Mic', 'HD 189733 Vul'): the voice says
# 'sig' for Cyg every take (v41 story 2 failed its voice on it), so the writer names the object in plain words instead
IAU = ('And Ant Aps Aqr Aql Ara Ari Aur Boo Cae Cam Cnc CVn CMa CMi Cap Car Cas Cen Cep Cet Cha Cir Col Com CrA CrB Crv Crt Cru '
       'Cyg Del Dor Dra Equ Eri For Gem Gru Her Hor Hya Hyi Ind Lac Leo LMi Lep Lib Lup Lyn Lyr Men Mic Mon Mus Nor Oct Oph Ori Pav '
       'Peg Per Phe Pic Psc PsA Pup Pyx Ret Sge Sgr Sco Scl Sct Ser Sex Tau Tel Tri TrA Tuc UMa UMi Vel Vir Vol Vul').split()
CATALOG = re.compile(r"\b(?!(?:A|I|AI)\s)(?:[A-Z]{1,2}\d*|[A-Z]{1,4}\s?\d[\d+-]*)\s(?:" + '|'.join(x for x in IAU if x not in ('And', 'Leo')) + r")\b(?:['\u2019]s)?")


def check(out, source, outlets=()):
    errs = []
    lines = [l.strip() for l in out.get('lines', []) if isinstance(l, str) and l.strip()]
    n = sum(len(l.split()) for l in lines)
    if not 9 <= len(lines) <= 11: errs.append(f'{len(lines)} lines, need 9 to 11')
    if not 118 <= n <= 152: errs.append(f'{n} words, need 125 to 148')   # under 60 s with the outro (Dec 16: 155 words ran 60.2 s)
    sy = spoken_syllables(lines)   # Dec 17: 152 words with 'H T T P two' and 'G P T six' ran 62.6 s: what is said counts
    if sy > MAX_SYLLABLES:   # Dec 17 (v16): name the lines to cut, so the next try edits them instead of starting over
        lng = sorted(range(len(lines)), key=lambda i: -spoken_syllables([lines[i]]))[:3]
        errs.append(f'the lines take too long to say ({sy} syllables spoken, keep it under {MAX_SYLLABLES}, so cut at least {sy - MAX_SYLLABLES + 5}); '
                    f'shorten the longest lines ' + ', '.join(f'line {i + 1} ({spoken_syllables([lines[i]])})' for i in sorted(lng))
                    + ' so the video stays under 60 seconds')
    for i, l in enumerate(lines):
        if writer.FIRST_PERSON.search(l): errs.append(f'line {i + 1} uses first person')
        if not writer.opinion_free(l, source): errs.append(f'line {i + 1} has an opinion or hype word: {l}')
        if not writer.numbers_ok(l, source): errs.append(f'line {i + 1} has a number not in the source: {l}')
        if re.search(r'[—–]|\s-\s', l): errs.append(f'line {i + 1} has a dash')
        if l.endswith('?'): errs.append(f'line {i + 1} is a question')
        cc = CATALOG.search(l)
        if cc: errs.append(f'line {i + 1} uses the catalog code "{cc.group(0)}", which the voice cannot say; leave the code out and name the object in plain words (the system, the star, the white dwarf): {l}')
        vh = view_hit(l, source)
        if vh: errs.append(f'line {i + 1} states a view ("{vh}"), facts only: {l}')
        bn = re.search(r'\b(\d[\d,.]*?)[.!]?$', l.strip())   # 'persist at least 20.' where the source says 20 years (not 'Dec. 8.')
        if bn and re.search(r'\b' + re.escape(bn.group(1)) + r'\s+(years?|months?|days?|hours?|minutes?|km|kilometers|miles|percent|meters|feet|kg|tons|light-years)\b', source, re.I):
            errs.append(f'line {i + 1} ends on a bare number; say what it counts as the source does: {l}')
        if re.match(r'(Or|And|But|Nor|Because|Which)\b', l):   # Dec 17: 'Or may be impossible, because ...' is half a sentence
            errs.append(f'line {i + 1} starts with "{l.split()[0]}", so it is only part of a sentence; make each line one whole sentence with its own subject: {l}')
        if OUTLET.search(l): errs.append(f'line {i + 1} is about the publication ("{OUTLET.search(l).group(0)}"), not the story; tell the story itself: {l}')
        for o in outlets:   # Dec 17 (v20): 'Robohub says the limbs stay heavy': the site that ran it is not who found it
            if re.search(r'\b' + re.escape(o) + r"(?:['\u2019]s)?\s+(?:says?|said|reports?|reported|writes|wrote|notes|noted|explains)\b|\baccording to\s+" + re.escape(o) + r'\b', l, re.I):
                errs.append(f'line {i + 1} names the website {o} as the source; say what was found, or who found it as the source says: {l}')
        if BACKREF.match(l): errs.append(f'line {i + 1} points back to an earlier line ("{BACKREF.match(l).group(0)}"); each line must make sense alone: {l}')
        for m in re.finditer(r'\b(\d[\d.,]*)\s?(?:%|percent)\s+(faster|quicker|slower|cheaper|smaller|bigger|larger|more|less|fewer|lower|higher)\b', l, re.I):
            n_, w_ = m.group(1), m.group(2).lower()   # Dec 17 (v30): '96% less time' was said as '96 percent faster'
            said = [x.group(1).lower() for x in re.finditer(r'\b' + re.escape(n_) + r'\s?(?:%|percent|per cent)\s+(\w+)', source, re.I)]
            if said and w_ not in said:
                errs.append(f'line {i + 1} says "{n_} percent {w_}" but the source says "{n_} percent {said[0]}", which is not the same thing; '
                            f'say it as the source does: {l}')
        for ph in dropped_hedges(l, source): errs.append(f'line {i + 1} drops the source\'s hedge: the source says "{ph}": {l}')
    for i, l in enumerate(lines):   # Dec 17 (v29): 'We are excited for a future with a richer variety of sound' became
        lw = words(l.lower()) - STOP     # 'Fitter's group is working toward a richer variety of sound': a hope told as a fact
        best = max(((len(lw & (words(s.lower()) - STOP)), s) for s in writer.sentences(source)), default=(0, ''))
        if best[0] >= 4 and WISH.search(best[1]):
            errs.append(f'line {i + 1} states a view (the source only hopes, believes or predicts this: "{clip(best[1], 120)}"), facts only: {l}')
    dn = {}   # Dec 17 (v14): 12 billion light-years away and 570 light-years apart are two facts; the same distance twice is the repeat
    for i, l in enumerate(lines):
        for m in DIST.finditer(l): dn.setdefault(re.sub(r'[\s,]+', ' ', m.group(0).lower()).strip(), set()).add(i + 1)
    dist = sorted({k for v in dn.values() if len(v) > 1 for k in v})
    if dist: errs.append(f'lines {", ".join(map(str, dist))} give the same distance; say a distance once (miles and km together in one line)')
    beats = out.get('beats', [])
    if len(beats) != len(lines): errs.append(f'{len(beats)} beats for {len(lines)} lines, need one per line')
    for i, b in enumerate(beats):
        txt = ' '.join(str(b.get(k, '')) for k in ('kicker', 'headline', 'sub'))
        if not writer.numbers_ok(txt, source): errs.append(f'line {i + 1} kicker, headline or sub has a number not in the source')
        if not writer.opinion_free(txt, source): errs.append(f'line {i + 1} kicker, headline or sub has an opinion word')
        if len(str(b.get('headline', '')).split()) > 5: errs.append(f'line {i + 1} headline too long')
    for k in fix_beats(lines, beats): errs.append(f'line {k} headline has a number the line does not say')
    if len(str(out.get('title', ''))) > 90 or not out.get('title'): errs.append('title missing or too long')
    return errs, lines


BOILER = re.compile(r'[^.!?\n]*\b(by submitting your information|terms (?:&|and) conditions|privacy policy|get full access|premium '
                    r'articles|member rewards|breaking space news|sign up (?:for|to)|newsletters?|subscribe)\b[^.!?\n]*[.!?]?', re.I)
BIO = re.compile(r"\b[A-Z][a-z]+(?: [A-Z][a-z.'\u2019-]+){1,2},? (?:\((?:she/her|he/him|they/them)\)|(?:is|was) an? (?:senior |staff |"
                 r"freelance |contributing |science |space |tech |robotics |AI )*(?:writer|reporter|editor|journalist|correspondent)\b)")


def clean_body(t):
    """Dec 17 (v18): the page text kept the sign-up box and the writer's bio ('a lost-and-found space tomato on the
    International Space Station ... working inside a spacesuit'), and the space station and spacesuits became subjects."""
    t = BOILER.sub(' ', t)
    m = next((m for m in BIO.finditer(t) if m.start() > len(t) * 0.4), None)
    if m: t = t[:m.start()]
    return re.sub(r'[ \t]+', ' ', t).strip()


def source_text(job, story):
    """The story's text and its source articles' own text (kept in source.json), and the article sentences a quote
    card can show: 10 to 40 words, a fact (a number or a name), no opinion, no first person, no quote marks."""
    p = os.path.join(job, 'source.json'); d = jload(p)
    if d and d.get('body') and d.get('story', story.get('title')) == story.get('title'):   # Dec 17: a rerun on a new story kept the old text
        d['quotes'] = [q for q in d.get('quotes', []) if quote_ok(q['text'])]  # older jobs kept page boilerplate
        d['body'] = clean_body(d['body'])
        return d
    srcs = story.get('sources', [])
    body = ' '.join(story.get('paragraphs', [])); quotes, seen = [], set()
    for s in srcs[:2]:
        info = writer.page_info(s['url'], 9000)
        body += '\n\n' + clean_body((info.get('desc', '') + ' ' + info.get('body', '')).strip())
        for snt in writer.sentences(info.get('body', '')):
            snt = re.sub(r'\s+', ' ', snt).strip()
            k = norm_q(snt)
            if k in seen or not quote_ok(snt): continue
            seen.add(k); quotes.append({'text': snt, 'source': s.get('name', ''), 'date': s.get('date') or story.get('date', '')})
    d = {'body': body, 'quotes': quotes[:16], 'story': story.get('title')}
    jsave(p, d)
    return d


MAX_QUOTES = 3
HYPE = re.compile(r'\b(breathtaking|stunning|spectacular|gorgeous|remarkable|impressive|amazing|incredible|astonishing|dazzling|'
                  r'mind-blowing|jaw-dropping|unprecedented|historic|landmark|exciting|thrilling)\b', re.I)


def media_list(creds):
    """What Qwen is shown: one line per usable picture or clip, by its cleaned title, with the items that look the same
    on screen, then how many lines each subject can fill (one per different-looking item), so the plan fits before writing."""
    rows, groups = [], {}
    for k, m in enumerate(creds):
        same = [f'M{j + 1}' for j, o in enumerate(creds) if j != k and alike(m['title'], o['title'])]
        rows.append(f"M{k + 1}: {clip(no_ids(m['title']), 90)} ({'clip' if m.get('video') else 'diagram' if m.get('text') else 'picture'})"
                    + (f" [looks like {', '.join(same[:4])}]" if same else ''))
        g = groups.setdefault(m.get('about') or '?', [0, []]); g[0] += 1
        if not any(alike(m['title'], creds[j]['title']) for j in g[1]): g[1].append(k)
    fill = '; '.join(f"{a}: {n} items, {len(d)} different-looking" for a, (n, d) in sorted(groups.items(), key=lambda x: -x[1][0]))
    return ('\n'.join(rows) + "\n\nHOW MANY LINES EACH SUBJECT CAN FILL (each item is shown once; never three look-alike items "
            f"in a row, so put a line about another subject between them): {fill}")


def quote_ok(snt):
    """An article sentence a quote card can show: 10 to 40 words, a fact, no page boilerplate, opinion or first person."""
    if not 10 <= len(snt.split()) <= 40 or not re.search(r'[.!]$', snt): return False
    snt_ = re.sub(r'\s\((?=[^)]*\d)[^()]{1,30}\)', '', snt)   # '(1.5 million km)' is fine on a card
    if re.search(r'[“”"?()]|\b(click|subscribe|newsletter|sign up|follow us|this article|read more|submitting|terms|privacy|'
                 r'cookies?|staff writer|contributing|writer|editor|ph\.?d|she/her|he/him|they/them|copyright|all rights)\b', snt_, re.I): return False
    if HYPE.search(snt) or writer.FIRST_PERSON.search(snt) or VIEW.search(snt) or writer.OPINION.search(snt): return False
    return bool(re.search(r'\d|\b[A-Z][a-z]+\s+[A-Z]', snt[1:]))


RELEASED = re.compile(r'\b(releas\w*|took|taken|captur\w*|shar\w*|unveil\w*|publish\w*|first)\b[^.]*\b(images?|pictures?|photos?|views?)\b|'
                      r'\b(images?|pictures?|photos?)\b[^.]*\b(released|taken|captured|shared|unveiled|published)\b', re.I)
LOOKS = re.compile(r'\b(observ\w*|infrared|universe|cosmos|sky|survey\w*|imag\w*|views?|see|sees|seen|study|studies|galax\w*|stars?)\b', re.I)


def fit_headlines(lines, beats, placed, creds, story, body):
    """A headline that names a thing its picture doesn't show is replaced by the line's subject that the picture does
    show (Dec 16 frames: DISTANT GALAXIES over Webb's mirror, DARK ENERGY over a dark matter map)."""
    main = S.main_keys(story['title'], title_ents(body)); sp = S.story_place(story['title'] + ' ' + body)
    title = {m['key']: m['title'] for m in creds}
    for i, (l, b, pl) in enumerate(zip(lines, beats, placed)):
        if not pl or pl.get('kind') != 'm': continue
        t = title.get(pl['key'], pl.get('title', ''))
        h = b.get('headline', '')
        hs = S.subject(h.lower(), entities, main, sp)
        if hs['kind'] == 'none' or S.shows(hs, t, l): continue
        for part in [x.strip() for x in str(pl.get('about', '')).split(',') if x.strip()]:
            ps = S.subject(part.lower(), entities, main, sp)
            if (ps['kind'] == 'none' or S.shows(ps, t, l)) and said(part, l):
                print(f'    line {i + 1}: headline {h} is not in its picture ({clip(t, 40)}), now {part.upper()}')
                b['headline'] = part.upper()
                if b.get('kicker') and not said(b['kicker'], t): b['kicker'] = ''
                if b.get('sub') and S.subject(b['sub'].lower(), entities, main, sp)['kind'] != 'none' and not S.shows(S.subject(b['sub'].lower(), entities, main, sp), t, l): b['sub'] = ''
                break


def place_lines(says, beats, shows, creds, quotes, story, body):
    """Give every line the item that shows what it says. Qwen's pick first when it shows the line's subject, else the
    best other one (fewest other spacecraft named, least used). Errors name each line that nothing shows."""
    main = S.main_keys(story['title'], title_ents(body)); sp = S.story_place(story['title'] + ' ' + body)
    errs, out, uses, nq, prevq, lastuse = [], [], {}, 0, False, {}
    for i, say in enumerate(says):
        pick = str(shows[i] if i < len(shows) else '').strip().upper()
        if pick.startswith('Q') and pick[1:].isdigit() and 0 < int(pick[1:]) <= len(quotes):
            q = quotes[int(pick[1:]) - 1]; n, hl = S.overlap(say, q['text'])
            if n < 5: errs.append(f'line {i + 1} is shown with {pick} but keeps only {n} of its words in order; keep at least 5, or show a picture')
            elif prevq: errs.append(f'lines {i} and {i + 1} are both QUOTES lines; never two in a row')
            nq += 1; prevq = True
            out.append({'kind': 'q', 'text': q['text'], 'hl': hl, 'source': q['source'], 'date': q['date'], 'about': 'article sentence'}); continue
        prevq = False
        sub = S.subject(say, entities, main, sp)
        if sub['kind'] == 'none':
            errs.append(f'line {i + 1} names nothing a picture can show; name the thing in its picture: {say}'); out.append(None); continue
        ok = [k for k, m in enumerate(creds) if S.shows(sub, m['title'], say)]
        if i == 0 and main and sub['kind'] != 'main':   # line 1 is shown with the story's own subject when it is there (Dec 16 review: Roman first seen at 48 s)
            mk = [k for k, m in enumerate(creds) if S.has(main, m['title']) and S.has(main, say)]
            if mk: ok = mk
        if not ok and sub['kind'] == 'place' and sub.get('also'):   # 'Roman reached L2' with no L2 picture: Roman, which is there
            msub = {'kind': 'main', 'about': sub['about'], 'need': sub['also'], 'also': []}
            ok = [k for k, m in enumerate(creds) if S.shows(msub, m['title'], say)]
        want = int(pick[1:]) - 1 if pick.startswith('M') and pick[1:].isdigit() else -1
        prev = out[-1]['key'] if out and out[-1] and out[-1].get('kind') == 'm' else None
        both = sub.get('also') or (main if sub['kind'] == 'place' else [])   # Roman at L2 before any L2 picture
        last2 = [o['title'] for o in out[-2:] if o and o.get('kind') == 'm']
        same3 = lambda k: len(last2) == 2 and alike(last2[0], last2[1]) and alike(creds[k]['title'], last2[1])
        cand = sorted(ok, key=lambda k: (same3(k), S.foreign(creds[k]['title'], sub, entities, main), k != want,
                                         bool(both) and not S.has(both, creds[k]['title']), uses.get(creds[k]['key'], 0), -creds[k].get('self', 0)))
        back = [k for k in cand if creds[k].get('video') and lastuse.get(creds[k]['key'], 99) <= i - 3]
        cand = [k for k in cand if not uses.get(creds[k]['key'], 0) or creds[k]['key'] == prev]  # no picture comes back later
        if not cand and back: cand = back   # a clip seen 3 or more lines ago comes back at a later stretch, a different shot
        if RELEASED.search(say):   # 'managers released images of nebulas' is not shown with another telescope's nebula (Dec 16 frames)
            cand = [k for k in cand if creds[k].get('seen') or main and S.has(main, creds[k]['title']) and re.search(r'\b(image|first light|view)', creds[k]['title'], re.I)]
        if not cand and not prevq and nq < MAX_QUOTES:   # no picture left: the article's own sentence that the line retells
            best = max(((S.overlap(say, q['text']), q) for q in quotes if not any(o and o.get('text') == q['text'] for o in out)),
                       key=lambda x: x[0][0], default=None)
            if best and best[0][0] >= 5:
                q = best[1]; nq += 1; prevq = True
                out.append({'kind': 'q', 'text': q['text'], 'hl': best[0][1], 'source': q['source'], 'date': q['date'], 'about': 'article sentence'}); continue
        if not cand and RELEASED.search(say):
            qs = [f'Q{k + 1}' for k, q in enumerate(quotes) if S.overlap(say, q['text'])[0] >= 3 or RELEASED.search(q['text'])]
            errs.append(f"line {i + 1} says images were released or taken, and MEDIA has none of those images; "
                        + (f"show it with {' or '.join(qs[:3])} and retell that sentence, or " if qs else '') + 'leave that fact out')
            out.append(None); continue
        if not cand:
            have = sorted({m['about'] for m in creds if m.get('about')})
            qs = [f'Q{k + 1}' for k, q in enumerate(quotes) if S.has(sub['need'], q['text'])]
            errs.append(f"line {i + 1} is about {sub['about']} but no picture left in MEDIA shows {sub['about']}"
                        + (' (a picture is shown once; it can stay on for the next line only)' if ok else '') + '; ' +
                        (f"show it with {' or '.join(qs)} and retell that sentence, or " if qs else '') +
                        f"rewrite it about what a picture shows ({', '.join(have[:10])})")
            out.append(None); continue
        if same3(cand[0]) and not prevq and nq < MAX_QUOTES:   # a third look-alike shot: the sentence it retells instead
            best = max(((S.overlap(say, q['text']), q) for q in quotes if not any(o and o.get('text') == q['text'] for o in out)),
                       key=lambda x: x[0][0], default=None)
            if best and best[0][0] >= 5:
                q = best[1]; nq += 1; prevq = True
                out.append({'kind': 'q', 'text': q['text'], 'hl': best[0][1], 'source': q['source'], 'date': q['date'], 'about': 'article sentence'}); continue
        if same3(cand[0]) and prev and prev in [creds[k]['key'] for k in cand]:   # a third look-alike: the picture already on screen stays on
            cand = [k for k in cand if creds[k]['key'] == prev] + [k for k in cand if creds[k]['key'] != prev]
        m = creds[cand[0]]; uses[m['key']] = uses.get(m['key'], 0) + 1; lastuse[m['key']] = i
        if same3(cand[0]) and quotes and m['key'] != prev:
            errs.append(f"lines {i - 1}, {i} and {i + 1} would all show the same looking picture ({clip(no_ids(m['title']), 50)}); "
                        f"show one of them with a QUOTES sentence it retells, or write it about something else in MEDIA")
        out.append({'kind': 'm', 'key': m['key'], 'about': sub['about'], 'title': m['title']})
    if nq > MAX_QUOTES: errs.append(f'{nq} QUOTES lines, at most {MAX_QUOTES}')
    return errs, out


def place_script(lines, creds, story, body):
    """After the script is written (Tommy, Dec 16: "writing the full script first is ideal THEN append the images"):
    each line gets a picture or clip of what it is about when one was found; a line nothing shows gets the article
    itself (a real page shot with the spoken words underlined, made in shots). Nothing here stops the short."""
    main = S.main_keys(story['title'], title_ents(body)); sp = S.story_place(story['title'] + ' ' + body)
    out, uses = [], {}
    def u(m):   # the same picture found twice (with and without a library file) counts as one: render 36 showed it twice
        return uses.get(m['key'], 0) + uses.get(re.sub(r'\W+', ' ', m['title'].lower()).strip(), 0)
    for i, say in enumerate(lines):
        sub = S.subject(say, entities, main, sp)
        ok = [k for k, m in enumerate(creds) if sub['kind'] != 'none' and S.shows(sub, m['title'], say)]
        if i == 0 and main:   # line 1 shows the story's own subject when it is there
            mk = [k for k, m in enumerate(creds) if S.has(main, m['title'])]
            if mk: ok = [k for k in ok if k in mk] or mk   # and Roman itself first, not a galaxy it imaged (sort below)
        if not ok and sub['kind'] == 'place' and sub.get('also'):   # 'Roman reached L2' with no L2 picture: Roman
            ok = [k for k, m in enumerate(creds) if S.has(sub['also'], m['title'])]
        if RELEASED.search(say):   # 'released images of nebulas': those images (Tommy, Dec 16: "it didnt show any of romans pics")
            seen = [k for k, m in enumerate(creds) if m.get('seen') and not u(m)]
            ok = sorted(seen, key=lambda k: not (sub['kind'] != 'none' and S.shows(sub, creds[k]['title'], say))) or \
                [k for k in ok if main and S.has(main, creds[k]['title']) and re.search(r'\b(image|first light|view)', creds[k]['title'], re.I)]
        elif LOOKS.search(say) and sub['kind'] in ('main', 'place', 'none'):   # a line about what it sees or observes: its own images first
            seen = [k for k, m in enumerate(creds) if m.get('seen') and not u(m)]
            if seen: ok = seen
        ok.sort(key=lambda k: (u(creds[k]), i == 0 and bool(creds[k].get('seen')), S.foreign(creds[k]['title'], sub, entities, main) if sub['kind'] != 'none' else 0, -creds[k].get('self', 0)))
        if ok:
            m = creds[ok[0]]; uses[m['key']] = uses.get(m['key'], 0) + 1
            tk = re.sub(r'\W+', ' ', m['title'].lower()).strip(); uses[tk] = uses.get(tk, 0) + 1
            out.append({'kind': 'm', 'key': m['key'], 'about': sub['about'], 'title': m['title']})
        else:
            out.append({'kind': 'a', 'about': sub['about'] or 'the article'})
    return out


LENGTH_ERR = re.compile(r'syllables spoken|words, need|lines, need')
LEAN = re.compile(r"(It|Its|They|Their|Them|This|These|That|Those|He|She|His|Her|Both|The pair|The two|Also|Instead)\b")


def trim_to_fit(lines):
    """A script too long to say by a little: the one line (not the first or last) whose loss fits it with the fewest
    syllables cut; never a line the next one leans on. None when no single line does it."""
    sy = spoken_syllables(lines); nw = lambda ls: sum(len(l.split()) for l in ls)
    if (sy <= MAX_SYLLABLES and nw(lines) <= 152) or len(lines) <= 9: return None   # Dec 17 (v23): 155 words six times over
    best = None
    for i in range(1, len(lines) - 1):
        if LEAN.match(lines[i + 1].strip()): continue
        # Dec 17 (v34): 'frontier firms rank in the top 10%' was cut, and the next line's 'The frontier gap' then meant
        # nothing. A line that brings in a word the next lines use is not cut.
        cw = lambda l: {w for w in re.findall(r"[a-z][a-z'-]{4,}", l.lower()) if w not in STOP}
        if (cw(lines[i]) & (cw(lines[i + 1]) | (cw(lines[i + 2]) if i + 2 < len(lines) else set()))) - set().union(set(), *[cw(x) for x in lines[:i]]):
            continue
        rest = lines[:i] + lines[i + 1:]
        cut = sy - spoken_syllables(rest)
        if spoken_syllables(rest) <= MAX_SYLLABLES and 118 <= nw(rest) <= 152 and (best is None or cut < best[0]): best = (cut, i)
    return best and best[1]


VIEW_ERR = re.compile(r'^line \d+ states a view')
MINOR_ERR = re.compile(r'words, need|lines, need|headline too long')


def write(job, story, creds):
    """Claude writes the whole script from the article alone, like a normal news short (Tommy, Dec 16; Claude instead
    of Qwen since Dec 17: "you should be the ai doing the ai stuff"); the pictures are placed afterward (place_script,
    then shots). The script checks still run on every answer, and their findings go back for a fix."""
    src = source_text(job, story); body = src['body']
    creds = usable(job, creds)
    srcs = story.get('sources', [])
    outs = [x['name'] for x in srcs if x.get('name') and x['name'].lower() not in body.lower()]   # a site the story itself never names
    user = (f"STORY: {story['title']}\nDATE: {story.get('date', '')}\nSOURCES: {', '.join(s['name'] for s in srcs)}\n\n"
            f"SOURCE TEXT:\n{body[:14000]}")
    errs, flat, last, fails = [], {'lines': []}, None, 0
    for attempt in range(4):
        u = user + ('' if not errs else (('\n\nYOUR LAST ANSWER (edit it; keep the lines that passed):\n' + json.dumps(last, ensure_ascii=False))
                                         if last else '') + '\n\nYOUR LAST ANSWER FAILED THESE CHECKS, FIX THEM:\n- ' + '\n- '.join(errs[:14]))
        try: out, who = sv_llm.ask_json('short_script', SYSTEM, u, writer=WRITER)
        except Exception as e:   # Dec 16: the local model's engine crashed mid answer once; the next try works
            print(f'  write try {attempt + 1}: the model stopped ({str(e)[:160]}), trying again', flush=True); errs = errs or ['no answer']
            fails += 1
            if fails >= 2 and not last: raise sv_llm.LLMError(f'the writer did not answer twice: {str(e)[:200]}')   # Claude not reachable: not the story's fault
            import time; time.sleep(20); continue
        out = out or {}
        rows = [r for r in out.get('lines', []) if isinstance(r, dict) and str(r.get('say', '')).strip()]
        flat = {'title': out.get('title'), 'lines': [str(r['say']).strip() for r in rows],
                'beats': [{k: str(r.get(k, '') or '') for k in ('kicker', 'headline', 'sub', 'from')} for r in rows]}
        flat['lines'] = autofix(flat['lines'], body)
        errs, lines = check(flat, body, outs)
        errs += off_subject(flat['lines'], story['title'], body)
        if errs and all(LENGTH_ERR.search(e) for e in errs):   # Dec 17 (v16): 300 of 290 syllables four times; a script drops one line
            cut = trim_to_fit(flat['lines'])
            if cut is not None:
                t = {'title': flat['title'], 'lines': flat['lines'][:cut] + flat['lines'][cut + 1:], 'beats': flat['beats'][:cut] + flat['beats'][cut + 1:]}
                e2, _ = check(t, body, outs); e2 += off_subject(t['lines'], story['title'], body)
                if not e2: print(f'  write try {attempt + 1}: too long, line {cut + 1} left out to fit: {flat["lines"][cut]}'); flat, errs = t, []
        vl = sorted({int(m_.group(1)) - 1 for e in errs for m_ in [re.match(r'line (\d+) states a view', e)] if m_})
        if vl and 0 not in vl and len(flat['lines']) - len(vl) >= 8 and all(VIEW_ERR.search(e) or MINOR_ERR.search(e) for e in errs):
            # Dec 17 (v18): 'need to' came back in 4 of 6 tries on the last line; a line stating a view is left out
            t = {'title': flat['title'], 'lines': [l for i, l in enumerate(flat['lines']) if i not in vl],
                 'beats': [b for i, b in enumerate(flat['beats']) if i not in vl]}
            e2, _ = check(t, body, outs); e2 += off_subject(t['lines'], story['title'], body)
            if len(e2) <= 1 and all(MINOR_ERR.search(e) for e in e2):
                print(f'  write try {attempt + 1}: line {", ".join(str(i + 1) for i in vl)} states a view, left out'); flat, errs = t, e2
                if errs: break
        last = {'title': flat['title'], 'lines': [dict(b, say=l) for l, b in zip(flat['lines'], flat['beats'])]} if errs else None
        print(f'  write try {attempt + 1} ({who}): {"ok" if not errs else str(len(errs)) + " problems"}')
        for e in errs[:14]: print('    ' + e)
        if not errs: break
    minor = MINOR_ERR   # length slips are let through, nothing else
    if errs and (not flat['lines'] or len(errs) > 2 or any(not minor.search(e) for e in errs)):
        raise Fail('script failed checks: ' + '; '.join(errs[:4]))
    placed = place_script(flat['lines'], creds, story, body)
    fit_headlines(flat['lines'], flat['beats'], placed, creds, story, body)
    jsave(os.path.join(job, 'script.json'), {'lines': flat['lines']})
    meta = {'title': flat['title'], 'beats': flat['beats'], 'show': placed, 'story': story['title'], 'sources': srcs}
    jsave(os.path.join(job, 'meta.json'), meta)
    for i, (l, pl) in enumerate(zip(flat['lines'], placed)):
        print(f"  {i + 1}: {l}\n      shows {pl['key'] + ' ' + clip(pl['title'], 60) if pl['kind'] == 'm' else 'the article page'}")
    return meta


def place(job, story, creds, meta):
    """Pictures placed again on the script already written (new media, same words and voice): no Qwen call.
    write places them too, so this step is only for a run that keeps the script."""
    src = source_text(job, story); body = src['body']
    lines = jload(os.path.join(job, 'script.json'))['lines']
    if lines and lines[-1].strip() == OUTRO: lines = lines[:-1]   # the outro is added by voice, not placed
    creds = usable(job, creds)
    placed = place_script(lines, creds, story, body)
    beats = meta.get('beats') or []
    fit_headlines(lines, beats, placed, creds, story, body)
    meta = dict(meta, beats=beats, show=placed)
    jsave(os.path.join(job, 'meta.json'), meta)
    for i, (l, pl) in enumerate(zip(lines, placed)):
        print(f"  {i + 1}: {l}\n      shows {pl['key'] + ' ' + clip(pl['title'], 60) if pl['kind'] == 'm' else 'the article page'}")
    return meta


# ------------------------------------------------------------------ media
OK_LIC = re.compile(r'^(public domain|pd|cc0|cc by(?!-sa)(?!-nc)(?!-nd)[\w .-]*)$', re.I)


def save_img(data, path):
    from PIL import Image
    import io
    from PIL import ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert('RGB')  # camera photos stored sideways (Dec 16: JWST mirror)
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


def nasa_assets(m):
    """Usable files of a NASA hit, best first (looked up only for pictures that are going to be used)."""
    try: assets = json.loads(get(m['href']))
    except Exception: return []
    ext = ('.mp4',) if m.get('video') else ('.jpg', '.jpeg', '.png')
    fs = [a for a in assets if a.lower().endswith(ext)]
    rank_ = lambda a: next((i for i, k in enumerate(('~large', '~orig', '~medium')) if k in a), 3)
    return [a.replace('http://', 'https://') for a in sorted(fs, key=rank_)]


def nasa_asset(m):
    a = nasa_assets(m)
    return a[0] if a else None


ARTWORK = re.compile(r'google art project|\bpaintings?\b|\bcarpets?\b|\brugs?\b|museum collection|\btapestr', re.I)


def commons_search(q, video=False, n=6, svg=False):
    api = ('https://commons.wikimedia.org/w/api.php?action=query&format=json&generator=search&gsrnamespace=6&gsrlimit=20'
           '&prop=imageinfo&iiprop=url|extmetadata|size|mime' + ('' if video else '&iiurlwidth=1920') +
           '&gsrsearch=' + urllib.parse.quote(q + (' filetype:video' if video else ' filetype:bitmap')))
    import time; time.sleep(0.7)   # Wikimedia answers 429 to many searches in a row
    try: pages = json.loads(get(api)).get('query', {}).get('pages', {})
    except Exception as e:
        print(f'    Commons search failed ({why(e)}): {q}'); return []
    out = []
    for p in sorted(pages.values(), key=lambda p: p.get('index', 99)):
        ii = (p.get('imageinfo') or [{}])[0]; em = ii.get('extmetadata', {})
        lic = clean_html(em.get('LicenseShortName', {}).get('value', ''))
        if not OK_LIC.match(lic) or ii.get('width', 0) < 1000 and not (svg and 'svg' in ii.get('mime', '')): continue
        if video and ii.get('size', 0) > 250e6: continue
        # Dec 17 (v44): a search for 'Google' gave the Ardabil Carpet, a Google Art Project scan of a Persian rug
        if ARTWORK.search(' '.join((p.get('title', ''), clean_html(em.get('ImageDescription', {}).get('value', '')),
                                    clean_html(em.get('Categories', {}).get('value', ''))))) and not ARTWORK.search(q): continue
        if not video and 'jpeg' not in ii.get('mime', '') and 'png' not in ii.get('mime', '') and not (svg and 'svg' in ii.get('mime', '')): continue
        out.append({'url': ii.get('url') if video else (ii.get('thumburl') or ii['url']), 'orig': ii.get('url'),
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
                          r'document|letter|chart|diagram|fact sheet|media contact|title card|banner|flyer|brochure|seal|'
                          # Dec 17 (v35): 'TRAPPIST-1 Statistics Table', rows of figures, was panned with its columns cut
                          r'tables?|statistics|stats|spreadsheet|timeline|comparison|vs\.?|versus|'
                          # Dec 17 (v18): 'Magellan Data Superimposed on Pioneer Venus Data' showed as two grey strips on a blur
                          r'data superimposed|superimposed on|altimetry|radar (?:strips?|swaths?|mosaic)|swaths?|data products?|'
                          # Dec 17 (v19): 'OpenAI Codex extention for VScode', a screen of code, showed for a line about Sora
                          r'extensions?|extention|vs ?code|IDE|screen ?captures?|user interface|GUI|source code|terminal window|command line)\b', re.I)
SENT_START = set('the a an it its this that these those they he she we in on at by for with from after before during under over '
                 'each every both all some most their there here when while once now today also and but or so if as to of '
                 'until since about between among within without through into onto per its than then next later earlier'.split())
LEAD_WORD = set('astronomers researchers scientists engineers physicists biologists chemists geologists doctors experts officials '
                'study studies team teams ancient new young early distant tiny huge massive giant'.split())   # Dec 17 (v14): 'Astronomers find' as the subject
MONTHS = set('january february march april may june july august september october november december jan feb mar apr jun jul '
             'aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday'.split())
VISUAL = set('rocket rockets booster boosters capsule spacecraft satellite satellites rover rovers lander landers telescope '
             'telescopes station astronaut astronauts crew spacesuit moon mars sun earth asteroid comet galaxy galaxies nebula '
             'star stars planet planets exoplanet volcano crater craters glacier hurricane storm aurora eclipse launch launches '
             'robot robots humanoid humanoids drone drones chip chips processor processors datacenter server servers car cars '
             'vehicle vehicles truck trucks factory laboratory lab engine engines habitat ship ships aircraft airplane jet '
             'helicopter reactor laser microscope cell cells brain dinosaur fossil whale ocean reef forest arm hand'.split())


def words(s): return set(re.findall(r'[a-z0-9]{3,}', (s or '').lower()))


ORG_END = re.compile(r"Labs?|Robotics|AI|Dynamics|Technologies|Systems|Motors|Intelligence|Inc|Corp")  # Tuesday Labs, Sunday Robotics



def title_ents(body):
    """entities() for a story title, keeping only real names. Dec 17 (v18): a title-case headline ('Lightning on Venus?
    Good Question') made 'Lightning' the main subject and 'Good Question' a name to find pictures of. A title word is a
    name when the source writes it capitalized mid-sentence, or it is a code (all capitals or with digits)."""
    def f(text):
        es = entities(text)
        if not body: return es
        mid = lambda e: re.search(r"[a-z0-9,;:)’'\"“(]\s*" + re.escape(e) + r'(?![\w])', body)
        out = []
        for e in es:
            # Dec 17 (v22): 'Yule Moon Rounds Out 2026' (the headline's year made it a code): the longest start of it
            # that the source names is the name, 'Yule Moon'
            if re.search(r'\b(19|20)\d\d$', e) and len(e.split()) > 2:
                ws = e.split(); e = next((' '.join(ws[:k]) for k in range(len(ws) - 1, 0, -1) if mid(' '.join(ws[:k]))), e)
            # Dec 17 (v26): 'Inkling 2 Small With 35% Fewer Output Tokens' (the headline's digits made it a code): a
            # headline name the source never writes is cut to the longest start of it that the source does write
            # Dec 17 (v36): 'NVIDIA and AWS Bring Vera Rubin to ...' made 'AWS Bring Vera Rubin' one name, cut to 'AWS';
            # every longest run of it that the source writes is a name ('AWS' and 'Vera Rubin')
            inb = lambda x: re.search(r'(?<![\w-])' + re.escape(x) + r'(?![\w-])', body)
            parts = [e]
            if len(e.split()) > 2 and not inb(e):
                ws, parts, j = e.split(), [], 0
                while j < len(ws):
                    k = next((k for k in range(len(ws), j, -1) if inb(' '.join(ws[j:k]))), None)
                    if k is None: j += 1; continue
                    x = ' '.join(ws[j:k]); j = k
                    code = re.fullmatch(r'(?=.*[A-Z])[A-Z0-9-]{2,}|(?=.*\d)(?=.*[A-Za-z])[\w.-]+', x)
                    # the first run as before; a later run only when it is two or more words or a code ('of', '35',
                    # 'System' alone are not names)
                    if re.match(r'[A-Z0-9]', x) and not re.fullmatch(r'[\d.,%]+', x) and (not parts or len(x.split()) > 1 or code):
                        parts.append(x)
                if not parts: parts = [e]
            out += [x for x in parts if re.search(r'\d|^[A-Z0-9-]{2,}$', x) or mid(x)]
        return out
    return f

# Dec 17 (v30): 'Sixty-three pull requests merged' made 'Sixty-three' a name
NUM_WORD = re.compile(r'(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:-(?:one|two|three|four|five|six|seven|eight|nine))?|'
                      r'one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|hundreds?|thousands?|millions?|billions?|dozens?)')

def entities(text):
    """Named things in a line: Artemis II, Blue Origin, Mars Sample Return, OTV, Falcon 9 (not dates or sentence starts)."""
    out = []
    for sent in re.split(r'(?<=[.!?;:])\s+', text or ''):
        toks = re.findall(r"[\w'’.&+-]+|[(),]", sent)
        cur = []
        for i, t in enumerate(toks):
            if t in '(),':   # Dec 17 (v29): 'Well, Voxel can ...' made 'Well Voxel' a name   # Dec 17 (v27): 'Intelligent Robots and Systems (IROS)' made 'Systems IROS' a name
                if cur: out.append(' '.join(cur))
                cur = []; continue
            w = re.sub(r"['’]s$", '', t).strip(".'’-")
            cap = bool(re.match(r'[A-Z]', w)) or bool(re.fullmatch(r'[A-Z0-9]*[A-Z][A-Z0-9-]*', w))
            num_after = cur and re.fullmatch(r'\d+[A-Za-z]?|[IVX]{1,4}', w)  # Falcon 9, Artemis II
            joiner = cur and w.lower() in ('of', 'de') and i + 1 < len(toks) and re.match(r'[A-Z]', toks[i + 1])
            org = (w.lower() in MONTHS or w.lower() in SENT_START) and i + 1 < len(toks) and ORG_END.fullmatch(toks[i + 1].strip(".,'’"))
            lead = i == 0 and (w.lower() in LEAD_WORD or NUM_WORD.fullmatch(w.lower())) and not (i + 1 < len(toks) and re.match(r'[A-Z0-9]', toks[i + 1]))   # a sentence's first word, alone
            # Dec 17 (v27): a caption with no full stop ran into the next sentence: 'Naomi Fitter The keynotes were ...'
            if (cap or num_after or joiner) and not lead and (org or w.lower() not in MONTHS and not (w.lower() in SENT_START and (not cur or w in ('The', 'This', 'These', 'That', 'Those', 'It', 'Its', 'Her', 'His', 'Their', 'Our', 'We', 'They', 'He', 'She')))):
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
# people at an event, read from a title only: a Commons category ('American Astronomical Society') is no event (Dec 16:
# these words in the categories threw out Roman's own 360 and beauty pass animations)
EVENT_T = re.compile(r'\b(celebrat\w*|first light viewing|viewing party|watch party|AGU|symposium|conference|town hall|'
                     r'plaque|ceremony|signing|photo op|comic ?con|galaxycon|fan expo|convention|expo)\b', re.I)
PEOPLE_DESC = re.compile(r'\b(attendees?|audience|speaks|spoke|presents|presented|presentation|panelists?|looks? on|'
                         r'watch(es|ed)? as|guests?|employees?|crowd|applau\w*|poses?|posing)\b', re.I)
NOT_CLIPS = re.compile(r'\b(interview|lecture|talk|talks|webinar|q ?& ?a|show|episode|podcast|live|livestream|broadcast|'
                       r'countdown|news conference|hangout|vlog|music|song|parody|day|week|month)\b', re.I)
COMMON = set('sun earth moon space star stars sky planet planets rocket satellite spacecraft robot robots ai'.split())


def fetch_image(m, path, keep_text=False):
    urls = [m['url']] if m.get('url') else (nasa_assets(m)[:3] if m.get('src') == 'nasa' else [])
    if m.get('orig') and m['orig'] not in urls and urls: urls.append(m['orig'])   # the full file when the thumbnail is refused
    if not urls: return None
    lf = os.path.join(LIB, m['file']) if m.get('file') else ''
    size, url = None, urls[0]
    for url in urls:   # Dec 16: 'Roman Fornax A Dwarf Galaxy Close-Up' failed on its first file; the next size works
        try: size = save_img(open(lf, 'rb').read() if lf and os.path.exists(lf) else get(url, 60, True), path); break
        except Exception as e: err = e
    else:
        print(f"    could not download ({why(err)}): {clip(m.get('title', ''), 60)}"); return None
    if not size: return None
    from PIL import Image
    import textcheck
    if textcheck.has_text(Image.open(path), strict=True, still=True):  # big title text too ('GIANT COSMIC CAT SPOTTED!')
        if keep_text: m['text'] = True; m['url'] = url; return size  # a labeled diagram of the place (L1 to L5) is kept
        print(f"    skipped (shows text): {clip(m['title'], 60)}")
        try:   # Dec 17 (v18): a copy and the text lines found, for the review pack (were they really text?)
            sk = os.path.join(os.path.dirname(os.path.dirname(path)), 'text_skipped'); os.makedirs(sk, exist_ok=True)
            n_ = len([f for f in os.listdir(sk) if f.endswith('.jpg')])
            if n_ < 40:
                im = Image.open(path).convert('RGB'); im = im.resize((640, max(8, round(im.height * 640 / im.width))))
                nm = f"{n_:02d} {re.sub(r'[^A-Za-z0-9 ]+', '', m['title'])[:50]}"
                im.save(os.path.join(sk, nm + '.jpg'), quality=85)
                jsave(os.path.join(sk, nm + '.json'), {'title': m['title'], 'lines': textcheck.text_lines(im, big=True)})
        except Exception: pass
        os.remove(path); return None
    m['url'] = url; return size


def fetch_video(m, path):
    url = m.get('url') or (nasa_asset(m) if m.get('src') == 'nasa' else None)
    if not url: return None
    lf = os.path.join(LIB, m['file']) if m.get('file') else ''
    svs = re.search(r'\bSVS ?(\d{4,6})\b', m.get('title', '') + ' ' + (m.get('desc') or ''))
    tries = [url] + ([u for u in svs_movies(svs.group(1)) if u != url] if svs else [])
    data, err = None, None
    for u in tries:   # Commons copies of NASA animations fail on busy days; the SVS original is the same animation
        try:
            data = open(lf, 'rb').read() if lf and os.path.exists(lf) else get(u, 240, True)
            if len(data) > 250e6: data = None; continue
            url = u; break
        except Exception as e: err = e
    if not data:
        if err: print(f"    could not download clip ({why(err)}): {clip(m.get('title', ''), 60)}")
        return None
    try: open(path, 'wb').write(data); w, h, dur = probe(path)
    except Exception as e:
        print(f"    could not read clip ({why(e)}): {clip(m.get('title', ''), 60)}"); return None
    if w < 960 or dur < 3:
        print(f"    clip too small or short ({w}px, {dur:.0f} s): {clip(m.get('title', ''), 60)}"); os.remove(path); return None
    import textcheck
    clean = textcheck.video_clean(path, scan=min(90, dur))  # seconds with no slate, title or contact text on screen
    if not clean or clean[0][1] - clean[0][0] < 3:
        print(f"    skipped (text on screen): {clip(m['title'], 60)}"); os.remove(path); return None
    m['url'] = url; return w, h, dur, clean


def gov(url):
    """US government sites: their pictures and video are public domain, so the article's own media can be used."""
    h = urllib.parse.urlparse(url or '').hostname or ''
    return h.endswith('.gov') or h.endswith('.mil')


SPACEY = re.compile(r"\b(telescopes?|space|spacecraft|NASA|Goddard|JPL|galax\w*|nebula\w*|stars?|stellar|clusters?|NGC|LEDA|Abell|"
                    r"planet\w*|exoplanet\w*|orbit\w*|astronom\w*|astrophys\w*|cosmic|cosmos|universe|survey|imaged|infrared|"
                    r"satellites?|Lagrange|L2|supernova\w*|black holes?|dark (matter|energy))\b", re.I)
NASA_CREDIT = re.compile(r"\b(NASA|Goddard|JPL|Caltech/IPAC|STScI)\b")
NOT_PD_CREDIT = re.compile(r"\b(Getty|Shutterstock|AFP|Reuters|AP Photo|Alamy|Future|ESO|ESA|CSA|JAXA|SpaceX|Blue Origin|"
                           r"Roscosmos|CNSA|CC BY|Wikimedia|Tesla|Boston Dynamics|Figure|Unitree)\b", re.I)


def page_media(u, page, story, nasa_only=False):
    """Pictures and mp4 links on one page. nasa_only: a news site's page, where only figures whose caption credit
    names NASA alone (public domain) are taken, never the site's own or agency photos with other owners."""
    out = []
    title = clean_html((re.search(r'<title>(.*?)</title>', page, re.S) or [None, story.get('title', '')])[1])
    urls = []
    if nasa_only:
        for fg in re.finditer(r'<figure\b.*?</figure>', page, re.S | re.I):
            block = fg.group(0); cap = clean_html(block)
            cr = re.search(r'credit:?\s*(.{0,120})', cap, re.I)
            if not cr or not NASA_CREDIT.search(cr.group(1)) or NOT_PD_CREDIT.search(cr.group(1)): continue
            im = re.search(r'<img\b[^>]*>', block)
            if not im: continue
            tag = im.group(0); srcs = re.findall(r'(?:data-src|src)=["\']([^"\']+)', tag)
            ss = re.findall(r'(?:data-srcset|srcset)=["\']([^"\']+)', tag) + re.findall(r'srcset=["\']([^"\']+)', block)
            if ss: srcs = [ss[0].split(',')[-1].strip().split(' ')[0]] + srcs
            alt = clean_html((re.search(r'alt=["\']([^"\']*)', tag) or [None, ''])[1])
            capt = re.sub(r'\(?\s*image credit:?.*$', '', cap, flags=re.I).strip()
            if srcs: urls.append((srcs[0], alt or capt[:120] or title, capt[:400], 'NASA', True))
    else:
        for x in re.findall(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)', page):
            urls.append((x, title, story.get('title', ''), urllib.parse.urlparse(u).hostname, True))
        for im in re.finditer(r'<img\b[^>]*>', page):
            tag = im.group(0); srcs = re.findall(r'(?:src|data-src)=["\']([^"\']+)', tag)
            ss = re.findall(r'srcset=["\']([^"\']+)', tag)
            if ss: srcs = [ss[0].split(',')[-1].strip().split(' ')[0]] + srcs
            alt = clean_html((re.search(r'alt=["\']([^"\']*)', tag) or [None, ''])[1])
            for x in srcs[:1]: urls.append((x, alt or title, story.get('title', ''), urllib.parse.urlparse(u).hostname, False))
    seen = set()
    for x, alt, desc, cred, own in urls:   # own: the page's lead image or a credited figure (an <img> elsewhere must name a subject)
        x = urllib.parse.urljoin(u, html.unescape(x))
        if x in seen or not re.search(r'\.(jpe?g|png|webp)(\?|$)', x, re.I) or re.search(r'logo|icon|avatar|sprite|badge', x, re.I): continue
        seen.add(x)
        out.append({'url': x, 'title': alt, 'desc': desc, 'kw': '', 'credit': cred, 'license': 'Public domain', 'src': 'article', 'own': own})
    if not nasa_only:
        for x in list(dict.fromkeys(re.findall(r'(https?://[^"\'\s>]+\.mp4)', page)))[:3]:
            if gov(x): out.append({'url': x, 'title': title, 'desc': story.get('title', ''), 'kw': '', 'own': True,
                                   'credit': urllib.parse.urlparse(u).hostname, 'license': 'Public domain', 'video': True, 'src': 'article'})
    return out


def article_media(story, main_keys=()):
    """The story's own pictures (Tommy, Dec 16: 'it didnt show any of romans pics'): the source article's .gov media,
    the NASA-credited figures on a news site's article, and the .gov pages that article links to about the main
    subject (the NASA release with the new images)."""
    out, linked = [], []
    for src in (story.get('sources') or [])[:3]:
        u = src.get('url') if isinstance(src, dict) else None
        if not u: continue
        try: page = get(u, 30)
        except Exception: continue
        if gov(u):
            out += page_media(u, page, story)
            continue
        out += page_media(u, page, story, nasa_only=True)
        for h, txt in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page, re.S | re.I):
            h = urllib.parse.urljoin(u, html.unescape(h))
            if not gov(h) or h in linked or re.search(r'/(contact|about|privacy|careers|subscribe|newsletter)\b', h, re.I): continue
            if main_keys and not (S.has(main_keys, h.replace('-', ' ').replace('/', ' ')) or S.has(main_keys, clean_html(txt))): continue
            linked.append(h)
    for h in linked[:4]:
        try: out += [dict(m, linked=True) for m in page_media(h, get(h, 30), story)]
        except Exception: continue
    print(f"  story's own media: {len(out)} ({len(linked)} linked NASA pages)")
    return out[:30]


def nasa_recent(q, year, n=24):
    """Newest NASA library pictures of the main subject (the images it released), skipping launch and assembly photos."""
    out = []
    for page in (1, 2):
        try: d = json.loads(get(f'https://images-api.nasa.gov/search?media_type=image&year_start={year}&page={page}&q=' + urllib.parse.quote(q)))
        except Exception: break
        for it in d.get('collection', {}).get('items', []):
            meta = (it.get('data') or [{}])[0]
            t_ = meta.get('title', '')
            if not meta.get('nasa_id') or S.STAGE.search(t_) or EVENT.search(t_) or EVENT_T.search(t_): continue
            if PEOPLE_DESC.search(clean_html(meta.get('description', ''))[:400]): continue   # people at an event, not the images
            out.append({'href': it.get('href'), 'title': meta.get('title', ''), 'desc': clean_html(meta.get('description', ''))[:600],
                        'kw': ' '.join(meta.get('keywords') or []), 'credit': (meta.get('center') or 'NASA').replace('JPL', 'NASA/JPL'),
                        'license': 'Public domain', 'video': False, 'src': 'nasa', 'own': True, 'date': meta.get('date_created', '')[:10]})
    out.sort(key=lambda m: m['date'], reverse=True)
    return out[:n]


def svs_movies(sid):
    """The mp4 files of one SVS page, 1920 wide first (4K files can pass 250 MB)."""
    try: d = json.loads(get(f'https://svs.gsfc.nasa.gov/api/{sid}', 30))
    except Exception: return []
    files = []

    def walk(x):
        if isinstance(x, dict):
            u = x.get('url')
            if isinstance(u, str) and u.lower().endswith('.mp4'): files.append((u, int(x.get('width') or 0)))
            for v in x.values(): walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
    walk(d)
    return [u for u, w in sorted(files, key=lambda f: (abs(f[1] - 1920), -f[1])) if w >= 960][:3]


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


NOT_NAME_PART = set(S.tok('chief scientist ceo founder director head its across because co author the professor dr president '
                             'what why how when where who another this that these those our their every each after before while with'))
GENERIC_NAME = set(S.tok('NASA ESA JAXA ISRO CNSA Roscosmos European Space Agency Mars Moon Earth Sun Jupiter Saturn Venus '
                          'Mercury Neptune Uranus Pluto Red Planet the US U.S.'))


HOLIDAY = re.compile(r"(?:Christmas(?: Eve| Day)?|New Year(?:'s|\u2019s)?(?: Eve| Day)?|Thanksgiving(?: Day)?|Halloween|Easter(?: Sunday)?|Hanukkah|"
                     r"Diwali|Ramadan|Eid|Valentine(?:'s|\u2019s)? Day|Independence Day|Labor Day|Memorial Day|Boxing Day|Solstice|"
                     r"(?:December|June|March|September) (?:Solstice|Equinox)|Winter Solstice|Summer Solstice)", re.I)

def story_subjects(story, body):
    """What the story is about, as things a picture can show: its named spacecraft, missions and the like (title and
    the most named in the text), the things you can see it names (nebula, galaxy cluster), and its Lagrange point."""
    title = story['title']; full = title + '. ' + body
    count, name = {}, {}
    sents = re.split(r'(?<=[.!?])\s+', full)
    site_names = {x.get('name', '').lower() for x in story.get('sources', []) or [] if isinstance(x, dict) and x.get('name')}
    caps_words = {w for w in re.findall(r'\b[A-Z]{4,}\b', body) if lexicon.in_cmu(w.lower())}   # a program's answers in capitals
    caps_words = caps_words if len(caps_words) >= 3 else set()   # (one, like DART, is a name)
    for e in title_ents(body)(title) + entities(full):
        if e.lower() in S.COMMON_NAMES or S.PLACE.search(e) or S.OUTLET.search(e) or e.lower().startswith('lagrange'): continue
        if HOLIDAY.fullmatch(e): continue   # Dec 17 (v32): 'Christmas Eve' (the date of a supermoon) found a Christmas dinner photo
        if e.lower() in site_names: continue   # Dec 17 (v24): 'IEEE Spectrum', the site that ran it, was the first subject
        if re.fullmatch(r'[A-Z]{4,}(?: [A-Z]{4,})*', e) and all(w in caps_words for w in e.split()): continue   # Dec 17 (v23): ALLOW, UNKNOWN DENY
        ks = S.ent_key(e)
        if not ks: continue
        rx_ = re.compile(r'(?<![\w-])' + re.escape(e) + r'(?![\w-])')   # mentions, not counting 'Valley said'
        k = ks[0]; count[k] = count.get(k, 0) + max(1, sum(1 for x in sents if rx_.search(x) and not S.is_sayer(e, x)) // 2)
        if len(e) > len(name.get(k, '')) and S.OBJ_END.search(e) or k not in name: name[k] = e
    tk = {S.ent_key(e)[0] for e in title_ents(body)(title) if S.ent_key(e)}
    # Dec 17 (v18): 'Odyssey' named 8 times and 'Mars Odyssey' once were two names, each counted once, and neither was a
    # subject. Mentions are counted now, and a short name goes with the longer one that ends in it.
    # Dec 17 (v20): 'Current SRLs are largely experimental' made 'Current SRLs' the subject, and SRLs (named 7 times) went
    # with it. A plain word that only ever opens a sentence is not part of a name.
    def opener(e):
        w = e.split()[0]
        if len(e.split()) < 2 or not (w[:1].isupper() and w[1:].islower() and lexicon.in_cmu(w.lower())): return False
        rest = e.split(None, 1)[1]   # and the rest is a name of its own ('SRLs'), unlike 'Ding Wenchao'
        if len(re.findall(r'(?<![\w-])' + re.escape(rest) + r'(?![\w-])', full)) <= len(re.findall(r'(?<![\w-])' + re.escape(e) + r'(?![\w-])', full)): return False
        ms = list(re.finditer(r'(?<![\w-])' + re.escape(e) + r'(?![\w-])', full))
        return bool(ms) and all(re.search(r'(?:^|[.!?]["\u201d\u2019)]?\s+)$', full[:m.start()]) for m in ms)
    for k in [k for k in count if opener(name[k])]: count.pop(k); name.pop(k, None)
    short_of = {}
    for k in sorted(count, key=len):
        if len(k) != 1: continue
        big = next((k2 for k2 in count if 1 < len(k2) <= 3 and k2[-1] == k[0] and re.fullmatch(r"(?:[A-Z][\w.'-]*\s?)+", name[k2])
                    and not set(k2) & NOT_NAME_PART and not opener(name[k2])), None)
        if big: count[big] += count.pop(k); tk |= {big} if k in tk else set(); name.pop(k, None); short_of[big] = k
    # Dec 17 (v25): 'Artemis IV' (named twice) and 'NASA's Artemis program' were each counted once, so the Moon landing
    # story had no named subject. A one-word name that opens just one longer name adds its mentions to it (not its pictures).
    for k in [k for k in count if len(k) == 1]:
        if re.search(r'\b' + re.escape(name[k].lower()) + r'\b', full): continue   # a plain word ('Around 28')
        longer = [k2 for k2 in count if len(k2) == 2 and k2[0] == k[0] and not opener(name[k2])]
        if len(longer) == 1 and re.fullmatch(r'\d{1,3}|[ivx]{1,4}', longer[0][1]): count[longer[0]] += count[k]   # 'Artemis IV'
    # Dec 17 (v18): 'A dead NASA Mars orbiter' made 'NASA Mars' the subject, and NASA's Mars pictures (a rover's wheels,
    # Isaacman at Airbus) showed for the Odyssey orbiter. A name made only of agencies and planets comes after a real one.
    gen = lambda k: set(S.tok(name[k])) <= GENERIC_NAME
    named = sorted(count, key=lambda k: (gen(k), k not in tk, -count[k]))
    subs = [{'about': name[k], 'need': S.ent_key(name[k]) + ([short_of[k]] if k in short_of and not set(short_of[k]) <= GENERIC_NAME else []),
             'kind': 'named', 'q': [name[k]]}
            for k in named if (k in tk or count[k] >= 2 or S.OBJ_END.search(name[k])) and not (gen(k) and not gen(named[0]))
            and not (k not in tk and len(k) == 1 and lexicon.in_cmu(name[k].lower()) and name[k][:1].isupper() and name[k][1:].islower())][:7]
    # Dec 17 (v20): 'supernumerary robotic limbs, or SRLs': pictures are titled with the long name, not the letters
    abbr = {}
    for m in re.finditer(r"\b((?:[A-Za-z]+ ){1,4}[A-Za-z]+),? (?:or|\() ?([A-Z]{2,6})s?\b", full):
        ws = m.group(1).split()[-len(m.group(2)):]
        if len(ws) == len(m.group(2)) and ''.join(w[0] for w in ws).upper() == m.group(2): abbr[m.group(2)] = ' '.join(ws) if any(w[1:] != w[1:].lower() for w in ws) else ' '.join(ws).lower()
    for x in subs:
        ab = re.sub(r's$', '', x['about'])
        if ab in abbr:
            lf = abbr[ab]; x['about'] = lf; x['need'] = x['need'] + [tuple(S.tok(lf))]; x['q'] = list(dict.fromkeys([re.sub(r's$', '', lf), lf, ab]))
    # Dec 17 (v20): 'The Third Thumb has been developed by ...' is a thing you can show, though it is named once
    have = {tuple(x['need'][0]) if x['need'] else () for x in subs}
    for e in dict.fromkeys(entities(full)):
        if len(subs) >= 7 or len(e.split()) < 2 or opener(e) or S.OUTLET.search(e) or not S.ent_key(e) or S.ent_key(e)[0] in have: continue
        ee = re.escape(e)
        if re.search(r'\b' + ee + r'\s+(?:has been|have been|was|is|were)\s+(?:developed|built|designed|created|made|invented|engineered)\b|'
                     r'\b(?:developed|built|designed|created|invented|engineered)\s+(?:the|a|its)\s+' + ee, full):
            subs.append({'about': e, 'need': S.ent_key(e), 'kind': 'named', 'q': [e]}); have.add(S.ent_key(e)[0])
    # Dec 17 (v19): 'Python' (the language) found snake photos and 'Ultra' found other clips: a one-word name that is
    # also a plain word, and not in the title, is no subject to find pictures of
    tt = S.tok(re.sub(r'\btip of the iceberg\b|\bon the moon about\b|\bstorm of\b|\bwave of\b|\bchip(?:s|ped|ping)? (?:away|in)\b|\bchip off\b|\brocket(?:s|ed|ing) (?:up|to)\b', ' ', full, flags=re.I))  # idioms; v28: 'chip away at'
    th = [(S.SCI[i], ph, sum(tuple(tt[j:j + len(ph)]) == ph for j in range(len(tt) - len(ph) + 1))) for i, ph in enumerate(S.SCI_T)]
    th = [t for t in th if t[2]]
    # Dec 17 (v20): 'a rescue operator could ... extract an earthquake victim' made earthquake a subject
    hyp = re.compile(r'\b(could|would|might|for instance|for example|imagine|such as)\b', re.I)
    th = [t for t in th if t[2] > 1 or S.has([t[1]], title) or not all(hyp.search(x) for x in sents if S.has([t[1]], x))]
    th = [t for t in th if not any(t[0] != o[0] and t[0] in o[0] for o in th)]
    main = subs[0]['about'] if subs else ''
    # Dec 17 (v25): 'crater' on a Moon landing story found Mars craters first. On a story about the Moon (and no other
    # world), surface things are searched as the Moon's.
    nb = [b for b in S.BODIES.findall(full) if b not in ('Halley', 'Andromeda')]
    moon = len(re.findall(r'\b(?:Moon|lunar)\b', full, re.I)) >= 4 and not any(nb.count(b) >= 2 for b in set(nb))
    for word, ph, n in sorted(th, key=lambda t: -t[2])[:6]:
        lq = [f'lunar {word}', f'Moon {word}'] if moon and word in ('crater', 'volcano', 'rover', 'lander') else []
        subs.append({'about': word, 'need': [ph], 'kind': 'thing', 'q': lq + [word] + ([f'{main} {word}'] if main else [])})
    sp = S.story_place(full)
    if sp:
        n = sp if isinstance(sp, str) else ''
        need = [('lagrange',)] + ([('l' + n,)] if n else [])
        q = [f'Lagrange point {n}'.strip(), f'Sun Earth L{n}' if n else 'Sun Earth Lagrange points', 'Lagrange points']
        if n: q += [f'L{n} orbit animation', f'{main} orbit at L{n}' if main else f'L{n} halo orbit']
        subs.append({'about': f'Lagrange point {n}'.strip(), 'need': need, 'kind': 'place', 'q': q})
    return subs


def usable(job, creds):
    """Pictures and clips that look like their own title to CLIP more than like a truck, a logo or a slide of text
    (rank.py, scored against 'a picture of <title>'). Diagrams of a place were kept on purpose and only need their title."""
    rk = (jload(os.path.join(job, 'rank.json')) or {}).get('scores', {})
    st = jload(os.path.join(job, 'story.json')) or {}
    told = st.get('title', '') + ' ' + (jload(os.path.join(job, 'source.json')) or {}).get('body', '')
    # Dec 17 (v28): 'Hubble Reveals the Darker Side of Star Formation' (the Northern Coalsack) showed Hubble's Carina
    # Nebula, its dark matter map and a field of stars from the galactic bulge. On a story about one thing a telescope
    # saw, another thing it saw, or a named nebula or galaxy the story never names, is not a picture of the story.
    TEL = r'\b(Hubble|Webb|JWST|Chandra|Euclid|Spitzer|Roman|Rubin|telescope|observatory)\b'
    named = [x for x in (story_subjects(st, told[len(st.get('title', '')):]) if st.get('title') else []) if x['kind'] == 'named']
    targets = [x for x in named if not re.search(TEL, x['about'], re.I) and not set(S.tok(x['about'])) <= GENERIC_NAME]
    seen_story = bool(targets and re.search(TEL, st.get('title', ''), re.I) and S.SEEN.search(st.get('title', '')))
    def other_seen(m):
        t = m.get('title', ''); d1 = re.split(r'(?<=[.!?])\s+', (m.get('desc') or '').strip())[0] if m.get('desc') else ''
        hit = lambda: any(S.has(x['need'], t + ' ' + d1) for x in targets)
        mine_ = not seen_story and named and S.has(named[0]['need'], t)   # Roman's own first images on a story about Roman
        for o in re.findall(r"\b((?:[A-Z][\w'-]+ ){1,3}(?:Nebula|Galaxy|Cluster|Pillars)|NGC \d+|IC \d+|M ?\d{1,3}(?= )|Messier \d+)\b", t):
            o = re.sub(r'^(?:(?:The|A|An|Galaxy|Nebula|Star|Globular|Open|Dwarf|Spiral|Elliptical) )+', '', o)
            if o in ('Nebula', 'Galaxy', 'Cluster', 'Pillars') or mine_: continue
            if not re.search(r'\b' + re.escape(o.split()[0]) + r'\b', told, re.I) and not hit(): return o
        if seen_story and re.search(TEL, t, re.I) and (S.SEEN.search(t) or re.search(r'\b(images?|stars?|galax\w*|nebula\w*|clusters?|dark matter|view)\b', t, re.I)) and not hit():
            return 'another thing the telescope saw'
        return None
    out = []
    for k, m in enumerate(creds):
        r = rk.get(m['key'])
        if not r: continue
        c = r['lines'][k] if k < len(r['lines']) else 0
        m['self'] = round(c, 3); m['neg'] = round(r.get('neg', 0), 3); m['neg_what'] = r.get('neg_what')
        if empty_look(job, m): continue   # reads as a dark screen in the card
        ob = S.other_body(m['title'], told, m.get('desc', ''))   # Dec 17 (v8): 'Deimos Over Mars' showed for a line about Didymos
        if ob: print(f"    not used (shows {ob}, which the story doesn't name): {clip(m['title'], 60)}"); continue
        os_ = other_seen(m)
        if os_: print(f"    not used (shows {os_}, not the story's subject): {clip(m['title'], 60)}"); continue
        if m.get('text') or (c >= CLIP_MIN and c > r.get('neg', 0) + CLIP_MARGIN): out.append(m)
        else: print(f"    not used (looks like '{r.get('neg_what')}' {m['neg']} more than its title {m['self']}): {clip(m['title'], 60)}")
    return out


def media(job, slot, story):
    """Media first (Tommy, Dec 16): pictures and clips of what the story is about are found before a word is written.
    Searched by subject (each named spacecraft, mission, robot; each thing you can see; the Lagrange point), from the
    source article (.gov), NASA visualizations, the NASA library and Wikimedia Commons. Kept only when the title names
    the subject; anything showing text is dropped, except a diagram of the story's place (L2) whose title names it."""
    src = source_text(job, story); subs = story_subjects(story, src['body'])
    print('  subjects: ' + '; '.join(f"{x['about']} ({x['kind']})" for x in subs))
    for d_ in ('img', 'vid', 'text_skipped'):
        shutil.rmtree(os.path.join(job, d_), ignore_errors=True); os.makedirs(os.path.join(job, d_))
    first = subs[0]['about'] if subs else ''
    main_need = subs[0]['need'] if subs else ()
    hits = [dict(m, q='article') for m in article_media(story, main_need)]
    if slot == 'space' and main_need:
        yr0 = int((story.get('date') or str(datetime.date.today()))[:4])
        short = ' '.join(main_need[0])
        for q in dict.fromkeys([first, f'{short} space telescope' if 'Telescope' in first else short]):
            for m in nasa_recent(q, yr0 - 1): m['q'] = q + ' (newest)'; hits.append(m)
    if main_need and RELEASED.search(src['body']):   # the story says images were released: search for those images
        d0 = datetime.date.fromisoformat((story.get('date') or str(datetime.date.today()))[:10])
        short = ' '.join(main_need[0]).title()
        qs = [f"{first} {d0.strftime('%B %Y')}", f'{first} image', f'{short} first images', f'{short} galaxy', f'{short} nebula',
              f'{short} star cluster']
        for q in qs:
            for m in commons_search(q, False, 8) + (nasa_recent(q, d0.year - 1, 10) if slot == 'space' else []):
                m['q'] = q + ' (released)'; hits.append(m)
    if story.get('image', {}).get('url') and gov(story['image']['url']):
        hits.append({'url': story['image']['url'], 'title': story['image'].get('alt') or story['title'], 'desc': story['title'],
                     'kw': '', 'credit': story['image'].get('credit', ''), 'license': 'Public domain', 'src': 'article', 'q': 'article'})
    for x in subs:
        one = x['kind'] == 'named' and slot in SLOT_CTX and all(len(ph) == 1 for ph in x['need'])
        for q in x['q'] + ([f"{x['q'][0]} {SLOT_Q[slot]}"] if one and x['q'] else []):
            found = []
            if slot == 'space': found += svs_search(q, 8 if x['kind'] == 'place' else 4) + nasa_search(q, 'image', 8) + nasa_search(q, 'video', 3)
            found += commons_search(q, False, 6, svg=x['kind'] == 'place') + commons_search(q, True, 3)
            for m in found: m['q'] = q; hits.append(m)
    hits += [dict(m) for m in lib_load()]   # kept from earlier shorts; about() keeps only those this story is about
    uniq = {}
    for m in hits: uniq.setdefault(m.get('href') or m.get('url'), m)
    hits = list(uniq.values())
    yr = datetime.date.today().year
    if slot == 'space' and main_need and all(len(ph) == 1 for ph in main_need):
        # a one-word name ('Roman') also names other things: render 35 showed a Holy Roman Empire war flag. A file that
        # names it with nothing about space (telescope, galaxy, NASA) in its title, caption or categories is not it.
        keep = [m for m in hits if not S.has(main_need, m.get('title', '')) or m.get('own') or
                SPACEY.search(' '.join((m.get('title', ''), m.get('desc') or '', m.get('kw', ''))))]
        for m in hits:
            if m not in keep: print(f"    not this {first}: {clip(m.get('title', ''), 60)}")
        hits = keep

    def seen_by_main(m):
        """A picture the story's main subject took (Roman's Fornax A), not a picture of it: its title names the subject and
        what it saw (a galaxy, NGC 1316, 'image', 'first light'), and it is no launch, assembly or event photo."""
        t = m.get('title', '')
        if not main_need or not S.has(main_need, t) or S.STAGE.search(t) or EVENT.search(t) or EVENT_T.search(t) or NOT_PICTURES.search(t): return False
        if PEOPLE_DESC.search((m.get('desc') or '')[:400]) or words(t) & PEOPLE: return False
        return bool(S.SEEN.search(t) or re.search(r'\b(images?|first light|view|galax\w*|nebula\w*|clusters?|stars?|NGC|deep field)\b', t, re.I)
                    or any(S.has([ph], t) for ph in S.SCI_T))

    not_kind = set()
    def about(m):
        """The story subject this picture's title names, or None. No logos, slates, posters, people at events, promos."""
        t = m.get('title', ''); tk = t + ' ' + m.get('kw', '')
        if m.get('own') and PEOPLE_DESC.search((m.get('desc') or '')[:400]): return None
        if m.get('own') and m.get('linked') and subs and not any(S.has(x['need'], t + ' ' + (m.get('desc') or '')[:400]) for x in subs):
            return None   # Dec 17 (v18): a linked NASA page's lead photo (Isaacman touring Airbus) was taken as the story's own
        if m.get('own') and subs and not any(S.has(x['need'], t) for x in subs):
            # the story's own picture of what the main subject saw: its caption says what it shows ('a nebula'), and
            # it is the main subject's (Roman's) image, so the title gets both for placing and for CLIP
            ctx = (m.get('desc') or '') + ' ' + m.get('kw', '')
            seen = next((x for x in subs if x['kind'] == 'thing' and S.has(x['need'], ctx)), None)
            m['title'] = t = f"{t} ({subs[0]['about']}{' ' + seen['about'] if seen else ''} image)"
            tk = t + ' ' + m.get('kw', '')
        for x in sorted(subs, key=lambda x: ['place', 'thing', 'named'].index(x['kind'])):  # 'Roman nebula' is the nebula
            if not S.has(x['need'], t): continue
            if x['kind'] == 'place' and S.PLACE.search(t) and re.search(r'\b(diagram|graphic|chart|illustration|map)\b', t, re.I): return x
            if NOT_PICTURES.search(t) or NOT_PICTURES.search(m.get('kw', '')): return None
            if words(t) & PEOPLE or EVENT.search(tk) or EVENT_T.search(t): return None
            if m.get('video') and (NOT_CLIPS.search(t) or any(int(y) < yr - 8 for y in re.findall(r'\b(?:19|20)\d\d\b', t))): return None
            if (x['kind'] == 'named' and slot in SLOT_CTX and not m.get('own') and all(len(ph) == 1 for ph in x['need'])
                    and not SLOT_CTX[slot].search(' '.join((t, (m.get('desc') or '')[:600], m.get('kw', ''))))):
                if t not in not_kind: not_kind.add(t); print(f"    not this {x['about']} (nothing about {slot} in it): {clip(t, 60)}")
                continue
            return x
        return None
    got, per, nimg, nvid = [], {}, 0, 0
    def named(m):  # the subject's full name in the title first ('Nancy Grace Roman Space Telescope (2020)'), then the article's own
        x = about(m) or {}
        full = x.get('about', '').lower() in (m.get('title') or '').lower()
        stage = bool(S.STAGE.search(m.get('title') or ''))
        return (not m.get('seen'), not m.get('own'), stage, not full, bool(m.get('video')) is False)
    for m in hits:
        if seen_by_main(m): m['seen'] = True
    order = sorted(hits, key=named)
    nstage = {}
    titles = {}
    for m in order:
        x = about(m)
        if m.get('video') and main_need and S.has(main_need, m.get('title', '')) and not x:
            print(f"    clip not about the story's subjects: {clip(m.get('title', ''), 70)}")
        if not x: continue
        tkey = re.sub(r'\W+', ' ', (m.get('title') or '').lower()).strip()
        if titles.get(tkey, 0) >= (1 if m.get('video') else 2): continue   # the same NASA title five times (Dec 16): one or two
        n = per.setdefault(x['about'], [0, 0])
        if m.get('video'):
            if n[1] >= (5 if x['about'] == first else 3) or nvid >= 14: continue
            ext = '.webm' if (m.get('url') or '').endswith('.webm') else '.mp4'
            path = os.path.join(job, 'vid', f'v{nvid + 1:02d}{ext}'); r = fetch_video(m, path)
            if not r and S.has(main_need, m.get('title', '')): print(f"    clip not usable: {clip(m.get('title', ''), 70)}")
            if r:
                titles[tkey] = titles.get(tkey, 0) + 1
                nvid += 1; n[1] += 1
                m.update(key='vid/' + os.path.basename(path), w=r[0], h=r[1], dur=r[2], clean=r[3], about=x['about']); got.append(m)
        else:
            if n[0] >= (14 if x['about'] == first else 6) or nimg >= 50: continue
            if S.STAGE.search(m.get('title') or '') and not m.get('own'):   # launch photos: a few, not the whole budget
                if nstage.get(x['about'], 0) >= 3: continue
                nstage[x['about']] = nstage.get(x['about'], 0) + 1
            path = os.path.join(job, 'img', f'm{nimg + 1:02d}.jpg')
            size = fetch_image(m, path, keep_text=x['kind'] == 'place' and bool(S.PLACE.search(m.get('title', ''))))
            if size:
                titles[tkey] = titles.get(tkey, 0) + 1
                nimg += 1; n[0] += 1; m.update(key=f'm{nimg:02d}', w=size[0], h=size[1], about=x['about']); got.append(m)
    for m in got: m.pop('href', None)
    for x in subs: print(f"  {x['about']}: {per.get(x['about'], [0, 0])[0]} pictures, {per.get(x['about'], [0, 0])[1]} clips")
    jsave(os.path.join(job, 'credits.json'), got)
    try: lib_keep(job, got)
    except Exception as e: print(f'  media library not updated: {e}')
    # rank.py judges each item against its own title
    jsave(os.path.join(job, 'lines.json'), [{'line': 'a picture of ' + clip(no_ids(m['title']), 70), 'ents': [], 'vis': []} for m in got])
    if not got: print('  no free pictures found; every line shows the article page (and its own photos)')   # robots and AI stories (Dec 17)
    return got


def rank(job):
    """shorts/rank.py in the voice venv: CLIP scores every candidate against every line by what it shows."""
    vpy = next((p for p in (os.path.join(VOICE_DIR, 'venv', 'Scripts', 'python.exe'), os.path.join(VOICE_DIR, 'venv', 'bin', 'python')) if os.path.exists(p)), None)
    if not vpy: raise Fail(f'voice venv not found in {VOICE_DIR}')
    if not jload(os.path.join(job, 'credits.json')): print('  nothing to rank'); return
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
        sc['outro_gap'] = 0.45  # end card is on screen just before the outro line; 0.9 left a 1 s silence (Dec 16 frames)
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
    fit_length(job)


VOICE_MAX = 59.6   # timing.json length; v52's 61.3 s voice made a 60.7 s short (the review allows 60)


def fit_length(job):
    """Dec 17 (v52): Claude's 10 lines ran 61.3 s and the short was thrown out at the frame check. A voice over the limit
    loses the one line (not the first, the last or the outro, and never one the next line leans on or brings in a word
    the next lines use) whose cut fits it with the least taken out: its audio is cut from voice.wav and the later lines
    move up, so nothing is spoken again. Plain wave file work, no model."""
    import wave, array
    tp = os.path.join(job, 'timing.json'); tim = jload(tp) or {}
    L = tim.get('lines') or []
    if (tim.get('duration') or 0) <= VOICE_MAX or len(L) < 9: return
    over = tim['duration'] - VOICE_MAX
    cw = lambda l: {w for w in re.findall(r"[a-z][a-z'-]{4,}", l.lower()) if w not in STOP}
    best = None
    for i in range(1, len(L) - 2):
        nxt = L[i + 1]['text']
        if LEAN.match(nxt.strip()) or nxt.strip() == OUTRO: continue
        later = cw(nxt) | (cw(L[i + 2]['text']) if i + 2 < len(L) - 1 else set())
        if (cw(L[i]['text']) & later) - set().union(set(), *[cw(x['text']) for x in L[:i]]): continue
        cut = L[i + 1]['start'] - L[i]['start']
        if cut >= over and (best is None or cut < best[0]): best = (cut, i)
    if not best: print(f'  voice {tim["duration"]:.1f} s, over {VOICE_MAX} s, and no line can be left out'); return
    cut, i = best
    vp = os.path.join(job, 'voice.wav')
    try:
        with wave.open(vp, 'rb') as w: prm = w.getparams(); data = w.readframes(prm.nframes)
        if prm.sampwidth != 2: raise ValueError('not 16-bit')
        sr, ch = prm.framerate, prm.nchannels
        a0, a1 = int(L[i]['start'] * sr) * ch, int(L[i + 1]['start'] * sr) * ch
        smp = array.array('h', data); del smp[a0:a1]
        with wave.open(vp, 'wb') as w: w.setparams(prm); w.writeframes(smp.tobytes())
    except Exception as e:
        print(f'  voice over {VOICE_MAX} s; could not cut voice.wav ({e})'); return
    gone = L.pop(i)
    for x in L[i:]:
        x['start'] = round(x['start'] - cut, 3); x['end'] = round(x['end'] - cut, 3)
        x['words'] = [[wd, round(s0 - cut, 3), round(e0 - cut, 3)] for wd, s0, e0 in x.get('words') or []]
    tim['duration'] = round(tim['duration'] - cut, 3); jsave(tp, tim)
    for fn, key in (('script.json', 'lines'), ('meta.json', 'beats'), ('meta.json', 'show')):
        d = jload(os.path.join(job, fn)) or {}
        if isinstance(d.get(key), list) and len(d[key]) > i: del d[key][i]; jsave(os.path.join(job, fn), d)
    rp = os.path.join(job, 'voice_report.json'); rep = jload(rp)
    if isinstance(rep, list) and len(rep) > i: del rep[i]; jsave(rp, rep)
    print(f'  voice {tim["duration"] + cut:.1f} s was too long: line {i + 1} left out ({gone["text"]}), now {tim["duration"]:.1f} s')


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


def credit_title(t, n=42):
    """A title that fits the credit line, cut at a whole phrase (Dec 16: 'Artist's impression of the expected dark')."""
    t = re.sub(r'\s*\([^)]*\)\s*', ' ', t).strip()
    t = re.sub(r'\s*-\s+|\s+-\s*', ' - ', t)   # 'Animation- James Webb' is a separator, not a hyphen (Dec 16 review)
    t = re.sub(r'\b(Sun-Earth )?Lagrange Point 2\b', 'L2', t, flags=re.I)
    if len(t) > n: t = re.sub(r'(\s+(Beauty|Pass|Animation|Visualization|Video|Footage|Image|Photo|360|\d{4}))+$', '', t, flags=re.I)
    if len(t) <= n: return t.rstrip(' ,;:-')
    for sep in (' - ', ': ', ', ', ' | '):
        if sep in t and len(t.split(sep)[0]) >= 12 and len(t.split(sep)[0]) <= n: return t.split(sep)[0].strip()
    cuts = [m.start() for m in re.finditer(r' (of|around|at|from|in|with|for|on|by|during|and) ', t) if 12 <= m.start() <= n]
    if cuts: return t[:max(cuts)].rstrip(' ,;:-')   # before a phrase, so nothing is cut mid-phrase
    out = ''
    for w in t.split():
        if len(out) + len(w) + 1 > n: break
        out = (out + ' ' + w).strip()
    return out.rstrip(' ,;:-')


def short_credit(m):
    who = clip(no_ids(m.get('credit')), 34)
    lic = m.get('license', '')
    lic = '' if lic == 'source' else (', PD' if lic.lower().startswith(('pd', 'public')) else f', {lic}')
    title = credit_title(no_ids(m['title']))
    return f"{title} | {who}{lic}".strip(' |')


def storyboard(job):
    """storyboard.jpg: one row per line with its time, its words, what it is about and what is on screen (picture,
    clip frame or quote card). A row whose picture doesn't show what the line is about is marked in red."""
    from PIL import Image, ImageDraw, ImageFont
    pl = jload(os.path.join(job, 'plan.json')) or {}; rows = pl.get('lines', [])
    if not rows: return
    fd = os.path.join(HERE, 'fonts')
    fnt = lambda n, z: ImageFont.truetype(os.path.join(fd, n), z) if os.path.exists(os.path.join(fd, n)) else ImageFont.load_default()
    f1, f2 = fnt('Inter-SemiBold.otf', 26), fnt('Inter-Medium.otf', 20)
    RW, RH, TW = 1600, 230, 360
    sb = Image.new('RGB', (RW, RH * len(rows)), (16, 18, 26)); d = ImageDraw.Draw(sb)
    for k, r in enumerate(rows):
        y = k * RH; key = r.get('key'); th = None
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
            d.rectangle((10, y + 10, 10 + TW, y + RH - 10), fill=(24, 26, 38))
            d.text((24, y + 22), 'QUOTE CARD' if r['kind'] == 'quote' else r['kind'], font=f1, fill=(255, 140, 40))
            if r['kind'] == 'quote':
                d.text((24, y + 60), (r.get('source') or '')[:28], font=f2, fill=(200, 200, 210))
        bad = not r.get('match', True)
        if bad: d.rectangle((0, y, 6, y + RH - 1), fill=(230, 40, 40))
        x = TW + 30
        d.text((x, y + 12), f"{r['line']}.  {r['t0']:.1f} to {r['t1']:.1f} s   {r['kind']}" + ('   DOES NOT MATCH' if bad else ''),
               font=f1, fill=(255, 70, 70) if bad else (255, 140, 40))
        words_ = r.get('text', ''); lines_, cur = [], ''
        for w in words_.split():
            if d.textlength(cur + ' ' + w, font=f2) > RW - x - 20: lines_.append(cur); cur = w
            else: cur = (cur + ' ' + w).strip()
        lines_.append(cur)
        for j, ln in enumerate(lines_[:3]): d.text((x, y + 52 + j * 28), ln, font=f2, fill=(235, 235, 240))
        d.text((x, y + RH - 58), f"about: {r.get('about', '')}"[:110], font=f2, fill=(255, 90, 90) if bad else (150, 210, 150))
        d.text((x, y + RH - 32), f"shows: {r.get('shows', '')}"[:120], font=f2, fill=(160, 170, 190))
        d.line((0, y + RH - 1, RW, y + RH - 1), fill=(50, 55, 70))
    sb.save(os.path.join(job, 'storyboard.jpg'), quality=88)
    print('  storyboard: ' + os.path.join(job, 'storyboard.jpg'))


JUNK = re.compile(r'newsletter|terms (?:&|and) conditions|privacy policy|sign ?up|subscribe|confirmation email|aged 1[3-8] or over|'
                  r'find out more|get .{0,20}access|join the club', re.I)   # the site's own boxes, not the article (v8)


page_paragraphs = pagetext.paragraphs


def page_sentences(h):
    ps = page_paragraphs(h)
    return [(x.strip(), k) for k, p_ in enumerate(ps) if len(p_) > 60 and not JUNK.search(p_)
            for y in writer.sentences(p_) for x in re.split(r'(?<=[.!?])\s+(?=\()', y) if 6 <= len(x.split()) <= 70]   # v39: 'Claude. (Generative Threat Groups ...)' is two   # Dec 17 (v38): NVIDIA's 55-word Agility sentence held 3 lines


PAGES_V = 7   # raise when the page reading changes, so pages saved by an earlier test are read again


def article_pages(job, story):
    """The story's source articles: their pages (kept in art/) and their sentences, for the article shots."""
    d = jload(os.path.join(job, 'art', 'pages.json'))
    want = {s_['url'] for s_ in story.get('sources', [])[:3]}
    if d is not None and all('para' in x for x in d) and {x.get('url') for x in d} <= want:   # Dec 17: not another story's pages
        for x in d:   # pages read by an older reader (newsletter lines, AI summary boxes, pull quotes): read again
            if x.get('v', 1) < PAGES_V:
                try: sp_ = page_sentences(open(os.path.join(job, 'art', x['file']), encoding='utf-8').read())
                except OSError: sp_ = [(t, k) for t, k in zip(x['sentences'], x['para']) if not JUNK.search(t)]
                x['sentences'] = [a for a, _ in sp_]; x['para'] = [k for _, k in sp_]; x['v'] = PAGES_V
        return d
    os.makedirs(os.path.join(job, 'art'), exist_ok=True); d = []
    for n, s_ in enumerate(story.get('sources', [])[:3]):
        try: h = get(s_['url'], timeout=25)
        except Exception as e: print(f"    article page not read ({s_.get('name')}): {e}"); continue
        fp = os.path.join(job, 'art', f'page{n}.html'); open(fp, 'w', encoding='utf-8').write(h)
        sp_ = page_sentences(h)
        d.append({'url': s_['url'], 'name': s_.get('name', ''), 'date': s_.get('date') or story.get('date', ''), 'file': f'page{n}.html',
                  'sentences': [x for x, _ in sp_], 'para': [k for _, k in sp_], 'v': PAGES_V})
    jsave(os.path.join(job, 'art', 'pages.json'), d)
    return d


ART_SKIP = {'the', 'and', 'that', 'this', 'with', 'from', 'for', 'are', 'was', 'were', 'will', 'its', 'has', 'have', 'had', 'said',
            'says', 'say', 'wrote', 'nasa', 'roman', 'telescope', 'space', 'about', 'into', 'than', 'also', 'which', 'what', 'more'}


IRREG = {'sped': 'speed', 'led': 'lead', 'ran': 'run', 'won': 'win', 'built': 'build', 'made': 'make', 'found': 'find',
         'grew': 'grow', 'flew': 'fly', 'took': 'take', 'gave': 'give', 'sent': 'send', 'began': 'begin', 'simulator': 'simulat',
         'simulators': 'simulat', 'simulation': 'simulat', 'simulations': 'simulat'}


def stems(s): return {re.sub(r'(ing|ed|es|e|s)$', '', IRREG.get(w, w)) for w in words(s) if w not in ART_SKIP}   # dance, dancing: danc


def captions(job, pg):
    """The article's own photo captions ('Tuesday Labs' CEO Ros Shinkle with her robot, Voxel.'), credits left off."""
    try: h = open(os.path.join(job, 'art', pg['file']), encoding='utf-8').read()
    except OSError: return []
    out = []   # [caption, the photo's file name]
    for f in re.findall(r'<figure\b.*?</figure>', h, re.S | re.I):
        c = re.search(r'<figcaption\b[^>]*>(.*?)</figcaption>', f, re.S | re.I)
        im = re.search(r'<img\b[^>]*?\ssrc=["\']([^"\']+)', f, re.S | re.I)
        if not c or not im: continue
        c = re.split(r'\s*(?:Image\s+)?Credits?\s*:|\s*Photo\s*:|\s*Source\s*:', clean_html(c.group(1)), flags=re.I)[0].strip(' .(')
        fn = re.sub(r'\.\w+$', '', urllib.parse.urlparse(html.unescape(im.group(1))).path.rsplit('/', 1)[-1])
        if len(c.split()) < 4 and len(fn) >= 5:   # Dec 17 (v17): TechCrunch's lead photo has only a credit under it; the
            alt = re.search(r'\salt=["\']([^"\']{8,})["\']', f)   # photo alone (no underline), named by its alt text or file name
            c = '\u2063' + (html.unescape(alt.group(1)) if alt else ' '.join(re.findall(r'[A-Za-z]{3,}', fn)))
        if 4 <= len(c.split()) <= 30 or c.startswith('\u2063') and len(c.split()) >= 2:
            if len(fn) >= 5 and c not in [x for x, _ in out]: out.append([c, fn])
    return out


def art_cands(job, story, say, floor=0.9):
    """The article sentences (or two in a row) that say what the line says, best first. Dec 17: plain word counts put
    'tidying homes' on a sentence about AI models and a line about Voxel's beta tests on another company's; words
    that many sentences share now count for less, and a sentence naming a company or person the line doesn't is
    marked down."""
    pages = article_pages(job, story); lw = stems(say)
    allsent = [x for pg in pages for x in pg['sentences']]
    df = {}
    for x in allsent:
        for w in stems(x): df[w] = df.get(w, 0) + 1
    known = words(say) | words(story.get('title', ''))   # Dec 17: and names the script itself says on other lines
    sc_ = jload(os.path.join(job, 'script.json')) or {}
    for ln in sc_.get('lines') or []: known |= words(ln if isinstance(ln, str) else (ln.get('text') or ''))
    nums = lambda t: {x.replace(',', '').rstrip('.') for x in re.findall(r'\d[\d,.]*\d|\d', t)} - {'1', '2', '3'}
    ln_nums = nums(say); cands = []
    for pg in pages:
        ss, pa = pg['sentences'], pg.get('para') or []
        for j, snt in enumerate(ss):
            two = j + 1 < len(ss) and j + 1 < len(pa) and pa[j] == pa[j + 1] and len((snt + ' ' + ss[j + 1]).split()) <= 48   # two in one paragraph
            two = two and len(lw & stems(snt)) >= 2 and len(lw & stems(ss[j + 1])) >= 2   # only when the line says both
            for txt in ([snt] + ([snt + ' ' + ss[j + 1]] if two else [])):
                com = lw & stems(txt)
                if len(com) < 2: continue
                sc = sum(1 / df.get(w, 1) ** 0.5 for w in com)
                sc += len(ln_nums & nums(txt))   # Dec 17: the line's own figures (10,000) pick its sentence
                sc -= 0.1 * max(0, len(txt.split()) - 40)   # a long sentence shares more words by length alone
                sc -= 0.8 * sum(1 for e in entities(txt) if not ((words(e) - PHOTO_GENERIC) & known))   # v38: 'Carbon Robotics' is not known by 'robotics'
                if j and re.match(r"(?:It|Its|They|Their|He|His|She|Her)\b", txt):   # v39: Meta's 'Its teams monitored for...' won a
                    prev = [e for e in entities(ss[j - 1]) if (words(e) - PHOTO_GENERIC) - STOP]   # line about Anthropic: 'Its' is the last sentence's subject
                    if prev and not any((words(e) - PHOTO_GENERIC) & known for e in prev[:2]): sc -= 0.8
                if sc > floor: cands.append((round(sc, 2), -len(txt.split()), pg, txt, len(com)))
    cands.sort(key=lambda c: (c[0], c[1]), reverse=True)
    return cands


PHOTO_GENERIC = set('robot robots robotic robotics ai model models new image images photo getty gettyimages stock humanoid space nasa '
                    'telescope galaxy black hole holes'.split())


def said_part(txt, say, boxes):
    """Underline only as far as the line goes. Dec 17 (v45): line 1 said the robot plays 'using only onboard cameras', and
    the underline ran on through the article's 'in a breakthrough demonstration that could pave the way for massive cost
    reductions', words the short never says. A run of 4 or more words after the last word the line shares is left plain."""
    st = lambda w: re.sub(r'[^a-z0-9]', '', w.lower())[:5]
    keys = {st(w) for w in say.split() if len(st(w)) > 2 and st(w) not in STOP}
    sw = txt.split(); last, gap = None, 0
    for i, w in enumerate(sw):   # the line's words run in one stretch; 4 content words it doesn't say end that stretch
        k = st(w)
        if len(k) <= 2 or k in STOP: continue
        if k in keys: last, gap = i, 0
        elif last is not None:
            gap += 1
            if gap >= 4: break
    if last is None or len(sw) - 1 - last < 4 or len(boxes) != len(sw): return boxes
    return boxes[:last + 1] + [None] * (len(boxes) - last - 1)


def article_shot(job, story, say, used, want=None, caption=False, loose=False):
    """The real article page for a line no picture shows: the article's own sentence (or two in a row) that says what
    the line says, shot from its page (article_shot.py), its words underlined as the line is read. None if it can't
    be made. want: the sentence picked for this line across the whole script, tried first. caption: the line opens
    the short, so the article's own photo of the subject with its caption underlined comes first (Dec 17)."""
    import article_shot as A
    cands = art_cands(job, story, say, 0.35 if loose else 0.9)   # loose (Dec 17): the last choice before a line has nothing
    seen = lambda c: any(u in c[3] or c[3] in u for u in used)       # on screen: a weaker match, or a sentence shown before
    cands = sorted(cands, key=seen) if loose else [c for c in cands if not seen(c)]
    if loose and used:   # Dec 17 (v31): line 7's own sentence (in a tab panel) came out blank, so it replayed line 6's
        cands = [c for c in cands if not (used[-1] in c[3] or c[3] in used[-1])]   # crop and underline; line 6's shot stays on instead
    if want: cands.sort(key=lambda c: c[3] != want)
    tries = []
    if caption:
        keys = words(story.get('title', '')) - STOP
        # v41: line 1 underlined a how-it-works photo's caption ('In the transit method, astronomers watch for dips'):
        # a caption opens the short only when it names a named thing the title or the line names (Hera, Dimorphos)
        ek = {w for e in entities(story.get('title', '') + '. ' + say) for w in words(e)} - STOP - PHOTO_GENERIC
        for pg in article_pages(job, story):
            for c, fn in captions(job, pg):
                if not words(c) & ek: continue
                if c.startswith('\u2063'):   # a photo known only by its alt text or file name: it must name the story's own subject
                    if not (words(c) - PHOTO_GENERIC) & keys or len(words(c) & keys) < 2 or len(c.split()) > 14: continue
                if words(c) & keys and not any(c in u for u in used): tries.append((None, pg, c, fn))
    best = cands[0][0] if cands else 0
    tries += [(c[0], c[2], c[3], False) for c in cands[:4] if c[0] >= 0.75 * best]
    got = None
    for n, (sc, pg, txt, cap) in enumerate(tries[:5]):
        if got and not cap and n >= 3: break
        rel = os.path.join('art', f'shot{len(used) + 1}' + (f'_{n}' if n else '') + '.jpg')
        r = A.capture(pg['url'], open(os.path.join(job, 'art', pg['file']), encoding='utf-8').read(), txt, os.path.join(job, rel),
                      photo=cap or None)
        if not r or (cap and not r.get('fig')): continue
        if r.get('fig') or not got: got = (sc, pg, txt, rel, r)
        if r.get('fig'): break
    if not got: return None
    sc, pg, txt, rel, r = got
    r['boxes'] = said_part(txt, say, r['boxes'])
    used.append(txt)
    how = ('its photo and caption' if r['boxes'] else 'its photo, the caption not found as text') if sc is None else f'score {sc}' + (', with its photo' if r.get('fig') else '')
    print(f"    article shot for: {clip(say, 50)} -> {clip(txt, 70)} ({how})")
    return {'img': rel.replace('\\', '/'), 'boxes': r['boxes'], 'fig': r.get('fig'), 'text': txt, 'source': pg['name'], 'date': pg['date']}


def assign_sentences(job, story, says, quotes=None):
    """One article sentence per line across the whole script, best matches first, so an early line doesn't take the
    sentence a later line says exactly (Dec 17: line 2 took the beta-test sentence and line 10 got another company's)."""
    trip, para = [], {}
    quotes = quotes or {}
    # Dec 17 (v51): line 1 'released Gemini Live 1 and Gemini Live Duplex 1' underlined a sentence about a naming system
    # (score 1.66), and Claude's review threw the short out. The writer now names the source sentence each line comes
    # from; that sentence, found on the page, is that line's first choice.
    cw = lambda t: {w for w in re.findall(r"[a-z0-9][a-z0-9'-]{2,}", t.lower()) if w not in STOP}
    for i, say in says.items():
        q = (quotes.get(i) or '').strip()
        if len(q.split()) >= 5:
            for c in art_cands(job, story, q, 0.35)[:2]:
                if len(cw(q) & cw(c[3])) >= 0.6 * max(1, len(cw(q))):
                    trip.append((c[0] + 3, i, c[3]))
                    ss, pa = c[2]['sentences'], c[2].get('para') or []
                    k = next((j for j, x in enumerate(ss) if c[3].startswith(x)), None)
                    para[c[3]] = (c[2].get('url'), pa[k] if k is not None and k < len(pa) else c[3])
                    break
        for c in art_cands(job, story, say)[:6]:
            trip.append((c[0], i, c[3]))
            ss, pa = c[2]['sentences'], c[2].get('para') or []
            k = next((j for j, x in enumerate(ss) if c[3].startswith(x)), None)
            para[c[3]] = (c[2].get('url'), pa[k] if k is not None and k < len(pa) else c[3])
    trip.sort(key=lambda x: x[0], reverse=True)
    out, taken = {}, []
    for sc, i, txt in trip:
        if i in out or any(u in txt or txt in u for u in taken): continue
        out[i] = txt; taken.append(txt)
    # Dec 17: greedy gave the page's subtitle to line 4 (2.43) over line 1 (2.36), and line 1 then took a weak sentence
    # from the paragraph line 9 shows (the same crop twice). Swaps and moves now raise the total, and two lines on one
    # paragraph count against it.
    sc_of = {(i, t): sc for sc, i, t in trip}
    clash = lambda a, b: a == b or a in b or b in a
    def total(o):
        v = sum(sc_of.get((i, t), 0) for i, t in o.items())
        ks = sorted(o)
        # Dec 17 (v39): lines 2, 3 and 4 said three sentences of one paragraph in a row, and line 4 was pushed to a weak
        # sentence elsewhere; the underline moving down one paragraph is fine, only coming back to it after another crop counts
        def back(x, y):
            p_ = para.get(o[ks[x]])
            return any(para.get(o[ks[z]]) != p_ for z in range(x + 1, y)) or ks[y] - ks[x] != y - x
        return v - sum(1.0 for x in range(len(ks)) for y in range(x + 1, len(ks))
                       if para.get(o[ks[x]]) == para.get(o[ks[y]]) and not clash(o[ks[x]], o[ks[y]]) and back(x, y))
    for _ in range(3):
        better = False
        for i in list(out):
            for (j, t), _sc in sc_of.items():
                if j != i or t == out[i]: continue
                holder = next((k for k, v in out.items() if k != i and clash(v, t)), None)
                tries = []
                if holder is None: tries.append({**out, i: t})
                else:   # the line holding it takes this line's sentence, or its own best one still free
                    for (h2, t2), _s in sc_of.items():
                        if h2 != holder or clash(t2, t): continue
                        o2 = {**out, i: t, holder: t2}
                        if not any(clash(o2[a], o2[b]) for a in o2 for b in o2 if a < b): tries.append(o2)
                for o2 in tries:
                    if total(o2) > total(out) + 0.05: out = o2; better = True
        if not better: break
    taken = list(out.values())
    for i in says:   # a line with no sentence of its own takes one from a line that has a fair second choice
        if i in out: continue
        for sc, i_, txt in trip:
            if i_ != i: continue
            k = next((k for k, v in out.items() if v == txt), None)
            if k is None: continue
            own = next(x[0] for x in trip if x[1] == k and x[2] == txt)
            alt = next(((s2, t2) for s2, k2, t2 in trip if k2 == k and s2 >= 0.5 * own and not any(u in t2 or t2 in u for u in out.values())), None)
            if alt: out[k] = alt[1]; out[i] = txt; break
    # Dec 17: 'Ros Shinkle has prioritized the robot's ability to emote' and 'Voxel can dance, offer fist bumps' are one
    # sentence of the article; the second line got a sentence about a dog. Two lines in a row from one sentence now
    # share it, each underlining its own part.
    best = {i: max(((sc, t) for sc, k, t in trip if k == i), default=None) for i in says}
    for i in sorted(says):
        if i - 1 in out and best.get(i) and (best[i][1] == out[i - 1] or best[i][1] in out[i - 1]):   # or inside its two sentences (v13)
            mine = next((sc for sc, k, t in trip if k == i and t == out.get(i)), 0)
            if mine < 0.5 * best[i][0]: out[i] = out[i - 1]
    for i in sorted(says, reverse=True):   # and a line with none (or a weak one) takes the sentence of the line after it
        # Dec 17 (v34): '76% of output tokens' and '38% six months earlier, 3% a year earlier' are one sentence; line 3
        # got a sentence about occupations (score 1.4) and its underline said nothing line 3 said
        mine = next((sc for sc, k, t in trip if k == i and t == out.get(i)), 0)
        if not (i + 1 in out and best.get(i) and (best[i][1] in out[i + 1] or out[i + 1] in best[i][1]) and out.get(i - 1) != out[i + 1]): continue
        nums = lambda t: set(re.findall(r'\d+(?:\.\d+)?', t.replace(',', '')))   # the line's own numbers are in that sentence, not in its own
        lost = nums(says[i]) & nums(out[i + 1]) - nums(out.get(i, ''))
        if i not in out or mine < 0.5 * best[i][0] or lost: out[i] = out[i + 1]
    return out


def own_clause(txt, say, boxes):
    """Dec 17 (v17): 'co-founded by Arsalan Mousavian, Clemens Eppner, and Christopher Xie; Mousavian and Eppner worked
    together at Nvidia ...': the line says only the first part, and the underline ran on through the second. Of a
    sentence in parts (;), only the parts the line says are underlined."""
    parts = re.split(r'(?<=;)\s+', txt)
    if len(parts) < 2 or len(boxes) != len(txt.split()): return boxes
    sw, spans, j = stems(say), [], 0
    for p_ in parts:
        m_ = len(p_.split()); st = stems(p_); spans.append((j, j + m_, len(st & sw) >= max(2, 0.3 * len(st)))); j += m_
    if all(x[2] for x in spans) or not any(x[2] for x in spans): return boxes
    return [b if any(a_ <= q < b_ and ok for a_, b_, ok in spans) else None for q, b in enumerate(boxes)]


def split_at(txt, say_a, say_b):
    """Where the second of two lines that share one sentence starts in it: after the last word only the first line
    says, at the first word only the second says."""
    ws = txt.split(); a, b = stems(say_a), stems(say_b)
    st = [stems(w) for w in ws]
    last_a = max((j for j, x in enumerate(st) if x & (a - b)), default=-1)
    k = next((j for j in range(last_a + 1, len(ws)) if st[j] & (b - a)), None)
    return k if k and 0 < k < len(ws) else None


HOLD_MAX = 7.0  # seconds one still photo may stay on screen across lines; then a closer view of it (a second shot)
HOLD_LONG = 12.5  # a clip that keeps playing, or a labeled diagram being read, may stay this long


_EMPTY = {}


def wrong_event(title, say):
    """A title naming an event the line doesn't (a launch photo for a line about the orbit)."""
    return any(re.search(r'\b' + w, title, re.I) and not re.search(r'\b' + w, say, re.I)
               for w in ('launch', 'liftoff', 'test', 'assembl', 'construct', 'clean ?room'))


CONCEPTS = [r'\b(sky|skies|survey|field of view|wide|swath|view)', r'\b(orbit|orbits|orbiting|lagrange|l2)\b',
            r'\b(mirror|optic|optical|telescope)', r'\b(galax|cluster|nebula)', r'\b(fuel|propellant|refuel)']


def concept_hits(title, say):
    """How many of a few plain ideas the line and the title share (wide sky view and a survey visualization)."""
    return sum(1 for c in CONCEPTS if re.search(c, title, re.I) and re.search(c, say, re.I))


def diagram(m):
    """A labeled diagram: kept for its labels, or any picture of a Lagrange point (the NOIRLab L1 to L5 chart)."""
    return bool(m.get('text') or (not m.get('video') and (S.PLACE.search(m.get('title', '')) or FIG.search(m.get('title', '')))))


FIG = re.compile(r'\b(?:fig\.?|figure)\s*\d|\bet al\b', re.I)   # a figure from a paper, labels and all (v8: 'Dimorphos rays, Fig 5')


def card_dark(f, trim=True):
    """A gray frame that reads as a dark screen in the card, letterbox bars cut first (the L2 strip); the frame check's test."""
    import numpy as np
    f = f.astype(np.float32); r_ = np.where(f.max(1) > 16)[0]; c_ = np.where(f.max(0) > 16)[0]   # only true black bars
    if trim and len(r_) and len(c_): f = f[r_[0]:r_[-1] + 1, c_[0]:c_[-1] + 1]
    return bool(f.std() < 5 or f.mean() < 10 or ((f > 50).mean() < 0.02 and f.mean() < 22) or (f.shape[1] > 2.0 * f.shape[0] and f.mean() < 12))


def seg_dark(job, m, a, b):
    """True when most of the clip between a and b seconds reads dark (Dec 16: the galaxy collision animation's dark stretch).
    The whole frame is judged, black edges included: a clip on black is shown whole, so its black shows too."""
    import numpy as np
    gw, gh, n, st = 96, 54, 0, []
    for t in (a + (b - a) * x for x in (0.1, 0.4, 0.7, 0.95)):
        r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-ss', f'{t:.2f}', '-i', os.path.join(job, m['key']), '-frames:v', '1',
                            '-vf', f'scale={gw}:{gh},format=gray', '-f', 'rawvideo', '-'], capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
        if len(r.stdout) == gw * gh:
            f = np.frombuffer(r.stdout, np.uint8).reshape(gh, gw)
            n += card_dark(f, trim=False) or (f.mean() < 16 and (f > 50).mean() < 0.08)   # a dim clip reads dark on a phone (Dec 16 review: mean 13)
            st.append(f'{f.mean():.0f}/{(f > 50).mean():.3f}')
        else: n += 1; st.append('none')
    print(f"    {clip(m['title'], 40)} {a:.1f}-{b:.1f} s: mean/bright {' '.join(st)}{' dark' if n * 2 >= 4 else ''}")
    return n * 2 >= 4


def bright_start(job, m, need, done):
    """Where in the clip a shot of `need` seconds starts: in a text-free stretch, after what was shown, not dark."""
    tries = []
    for cc in sorted(m.get('clean', [[0, m['dur']]])):
        lo = max(cc[0], done); hi = cc[1] - need
        if hi < lo: continue
        first = round(lo + (min(1.0, (cc[1] - cc[0] - need) / 2) if not done else 0), 2)
        tries += [first] + [round(lo + k * (hi - lo) / 5, 2) for k in range(6)]
    for st in list(dict.fromkeys(tries))[:10]:
        if not seg_dark(job, m, st, st + need): return st
    return None


def shown_look(im):
    """A gray still as the frame check sees it: whole in the media card with a blurred copy around it, 136 by 144."""
    import numpy as np
    from PIL import ImageFilter
    cw, ch = 136, 144
    s_ = max(cw / im.width, ch / im.height)
    bg = im.resize((max(cw, round(im.width * s_)), max(ch, round(im.height * s_))))
    bg = bg.crop(((bg.width - cw) // 2, (bg.height - ch) // 2, (bg.width - cw) // 2 + cw, (bg.height - ch) // 2 + ch)).filter(ImageFilter.GaussianBlur(6))
    fg = im.copy(); fg.thumbnail((cw, ch)); bg.paste(fg, ((cw - fg.width) // 2, (ch - fg.height) // 2))
    return np.asarray(bg)


def empty_look(job, m):
    """True for a picture that is nearly all empty black once its bars are cut (the faint L2 orbit animation that
    opened the Dec 16 render). Such a picture is used only when nothing else shows the line."""
    k = (job, m['key'])
    if k in _EMPTY: return _EMPTY[k]
    import numpy as np
    g = None
    try:
        if m.get('video'):
            p = os.path.join(job, m['key']); gw, gh = 96, 54
            r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', p, '-vf', f"fps={12 / max(1.0, float(m.get('dur') or 12)):.4f},scale={gw}:{gh},format=gray", '-frames:v', '12',
                                '-f', 'rawvideo', '-'], capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
            a = np.frombuffer(r.stdout, np.uint8); n = len(a) // (gw * gh)
            if n: g = a[:n * gw * gh].reshape(n, gh, gw)
        else:
            from PIL import Image
            p = next((os.path.join(job, 'img', m['key'] + e) for e in ('.jpg', '.png', '.jpeg', '.webp', '')
                      if os.path.exists(os.path.join(job, 'img', m['key'] + e))), None)
            if p:
                im = Image.open(p).convert('L'); im.thumbnail((256, 256)); g = [np.asarray(im)]
                g.append(shown_look(im))
    except Exception:
        g = None

    dark = lambda f: card_dark(f, trim=f.shape != (144, 136))   # the picture as the card shows it keeps its blurred sides
    # nearly empty, or faint on black for most of a clip (Dec 16: the galaxy collision animation, the L2 orbit animation)
    # a still also fails when it reads dark as the card shows it, at the frame check's scale (v41: the OSIRIS-APEX
    # orbit diagram, faint lines on black, passed alone and failed the frame check once shown whole in the card)
    _EMPTY[k] = bool(g is not None and len(g) and (sum(dark(f) for f in g) * 2 >= len(g) or (not m.get('video') and dark(g[-1]))))
    if _EMPTY[k]: print(f"    nearly empty or faint on black, not used: {clip(m['title'], 60)}")
    return _EMPTY[k]


def pill(job, slot):
    """The topic pill: the space slot also takes other science stories (v42: an Arctic bacterium showed SPACE)."""
    if slot != 'space': return TOPIC[slot]
    st = jload(os.path.join(job, 'story.json'), {}) or {}
    return 'space' if (st.get('tag') or 'Space') == 'Space' else 'science'


def shots(job, slot, meta, creds):
    """One shot per line, from the item the line was written for (meta.json 'show'): the picture or clip whose title
    shows what the line says, or the article quote card. A clip too short for its line gives way to another picture of
    the same subject. A line that keeps the same item as the line before keeps it on screen. No fact cards. Any line
    whose picture doesn't show what it says stops the short here, at the storyboard, before anything is rendered."""
    tim = jload(os.path.join(job, 'timing.json'))
    lines = tim['lines']
    lastw = (lines[-1].get('words') or [[None, 0, lines[-1]['end']]])[-1][2]
    dur = round(min(lines[-1]['end'], lastw) + 0.1, 2)  # the video ends right after the last word (0.9 s tail on Dec 16)
    beats = meta.get('beats') or []; show = meta.get('show') or []
    if fix_beats([ln.get('text', '') for ln in lines], beats): raise Fail('shots: a headline has a number its line does not say; run write again')
    n = len(lines) - (1 if len(lines) > 1 and lines[-1].get('text', '').strip() == OUTRO else 0)
    if len(show) != n: raise Fail(f'shots: {len(show)} picked items for {n} lines; run write again')
    rnd = random.Random(hashlib.md5(job.encode()).hexdigest())
    starts = [0.0] + [round(max(0.0, (ln['words'][0][1] if ln.get('words') else ln['start']) - 0.08), 2) for ln in lines[1:]]
    T0 = [starts[i] for i in range(n)]; T1 = [starts[i + 1] if i + 1 < n else dur for i in range(n)]
    byk = {m['key']: m for m in creds}
    story = jload(os.path.join(job, 'story.json')) or {'title': meta.get('story', '')}
    body = (jload(os.path.join(job, 'source.json')) or {}).get('body', '')
    main = S.main_keys(story['title'], title_ents(body)); sp = S.story_place(story['title'] + ' ' + body)
    bsents = re.split(r'(?<=[.!?])\s+', body)
    speakers = {w for e in entities(body) if ' ' in e and any(S.is_sayer(e, x) for x in bsents if e in x) for w in [e]}

    def face(m):
        """A picture of a person: a portrait or headshot, or a photo named after someone the story quotes."""
        t = m.get('title', '')
        return bool(words(t) & PEOPLE or re.search(r'\b(portrait|headshot)\b', t, re.I) or any(n in t for n in speakers)
                    or re.fullmatch(r"[A-Z][a-z'-]+(?: [A-Z]\.)? [A-Z][a-z'-]+(?: \(\d+\))?(?: \(cropped\))?(?: (?:at|in) .+)?", t.strip()))
    ok_items = usable(job, list(creds))
    sh, ovs, labels, plan, vend, bad, uses, art_used = [], [], [], [], {}, [], {}, []

    froms = {i: (b or {}).get('from', '') for i, b in enumerate(meta.get('beats') or []) if isinstance(b, dict)}
    want = assign_sentences(job, story, {i: lines[i].get('text', '') for i in range(n) if (show[i] or {}).get('kind') == 'a'}, froms)

    def article(i, t0, t1, say, about, loose=False):   # the real article page, scrolling, its words underlined as they are said
        w_ = lines[i].get('words') or [[None, t0, t1]]
        prev = sh[-1] if sh and sh[-1][1] == 'article' and plan and plan[-1]['line'] == i else None   # the line before's article shot
        k = split_at(want[i], lines[i - 1].get('text', ''), say) if prev and want.get(i) and plan[-1].get('text') == want[i] else None
        if k:   # the same sentence: the line before underlines its part, this line the rest
            nb = list(prev[3]); prev[3] = [b if j < k else None for j, b in enumerate(nb)]
            sh.append([t0, 'article', prev[2], [b if j >= k else None for j, b in enumerate(nb)], round(max(0.0, w_[0][1] - t0), 2),
                       round(max(0.5, w_[-1][2] - t0), 2), prev[6], prev[7], prev[8]])
            labels.append([t0, t1, ''])
            plan.append({'line': i + 1, 'kind': 'article', 'key': None, 'about': about or 'the article', 'source': prev[6], 'text': want[i],
                         'shows': f"{prev[6]} article page, the rest of line {i}'s sentence: {want[i]}", 'match': True})
            return True
        a = article_shot(job, story, say, art_used, want.get(i), caption=i == 0 and not loose, loose=loose)
        if not a: return False
        if i == 0 and want.get(0) and a['text'] != want[0]:   # Dec 17 (v17): line 1 shows the lead photo, so the sentence kept for
            rest = {k: lines[k].get('text', '') for k in range(1, n) if (show[k] or {}).get('kind') == 'a'}   # it is free: line 8
            want.clear(); want.update(assign_sentences(job, story, rest, froms))   # got a weak one while line 1's matched it
        if a['boxes'] and not k:
            a['boxes'] = own_clause(a['text'], say, a['boxes'])
        sh.append([t0, 'article', a['img'], a['boxes'], round(max(0.0, w_[0][1] - t0), 2), round(max(0.5, w_[-1][2] - t0), 2), a['source'], a['date'], a.get('fig')])
        labels.append([t0, t1, ''])
        plan.append({'line': i + 1, 'kind': 'article', 'key': None, 'about': about or 'the article', 'source': a['source'], 'text': a['text'],
                     'shows': f"{a['source']} article page{' with its photo' if a.get('fig') else ''}: {a['text']}", 'match': True})
        return True

    for i in range(n):
        t0, t1 = T0[i], T1[i]; need = t1 - t0 + 0.6
        b = beats[i] if i < len(beats) and isinstance(beats[i], dict) else {}
        ovs.append([t0, t1, b.get('kicker', ''), b.get('headline', ''), b.get('sub', '')])
        say = lines[i].get('text', ''); it = show[i] or {}
        if it.get('kind') == 'a' and article(i, t0, t1, say, it.get('about')): continue
        if i == 0 and it.get('kind') != 'q':   # Dec 17 (v8): line 1 showed an orbit chart while the article had Hera's photo of
            tk = [w for e in entities(story['title']) for w in [e.lower()] if len(w) > 2]   # both asteroids; its own photo opens
            nk = lambda t: sum(1 for w in tk if w in t.lower())                                # when it names more of the story
            capn = max((nk(c) for pg in article_pages(job, story) for c, _ in captions(job, pg)), default=0)
            m0 = byk.get(it.get('key'))
            if capn >= 2 and capn > (nk(m0['title']) if m0 else 0) and article(i, t0, t1, say, it.get('about')): continue
        if it.get('kind') == 'q':
            sh.append([t0, 'quote', None, it['text'], it['hl'], it.get('source', ''), it.get('date', '')])
            plan.append({'line': i + 1, 'kind': 'quote', 'key': None, 'about': 'quoting the article', 'source': it.get('source'),
                         'shows': f"{it.get('source')}: {it['text']}", 'match': S.overlap(say, it['text'])[0] >= 5})
            if not plan[-1]['match']: bad.append(i + 1)
            continue
        sub = S.subject(say, entities, main, sp)
        prev = plan[-1]['key'] if plan and plan[-1]['kind'] in ('fit', 'vfit', 'same', 'detail') else None
        if prev and prev in byk and byk[prev].get('video') and sh and sh[-1][1] == 'vfit':
            st0 = sh[-1][3]; run_ = st0 + (t1 - sh[-1][0]) + 0.6   # a clip kept on for this line must stay text free
            if not any(cc[0] <= st0 + 0.01 and cc[1] >= run_ for cc in byk[prev].get('clean', [])): prev = None
        clip_ok = lambda m: not m.get('video') or any(cc[1] - max(cc[0], vend.get(m['key'], 0) if m['key'] != prev else 0) >= need
                                                    for cc in m.get('clean', [[0, m.get('dur', 0)]]))
        recent = {p_.get('key') for p_ in plan[-2:]}
        shown_t = [byk[k_]['title'] for k_ in uses if k_ in byk]   # v8: two copies of 'The Orbit of Asteroid Didymos' on lines 1 and 5
        twin = lambda m: m['key'] != prev and not uses.get(m['key'], 0) and any(alike(m['title'], t_) for t_ in shown_t)
        cands = [m for m in ok_items if S.shows(sub, m['title'], say) and (not uses.get(m['key'], 0) or m['key'] == prev
                 or (m.get('video') and m['key'] == it.get('key') and m['key'] not in recent))   # a clip the line was written for comes back at a later stretch
                 and not (m['key'] == (plan[-1]['key'] if plan else None) and m['key'] != prev) and not twin(m)]
        mine = byk.get(it.get('key'))   # the item the line was written for is always a choice (Dec 16: line 1 written for Roman got the L2 chart)
        if mine and mine in ok_items and mine not in cands and (not uses.get(mine['key'], 0) or mine['key'] == prev) and not twin(mine) \
                and not (mine['key'] == (plan[-1]['key'] if plan else None) and mine['key'] != prev):
            cands.append(mine)
        alt = set()   # a line about the story's place (Roman's orbit) may show the spacecraft that is there
        if sub['kind'] == 'place' and main and sub.get('also'):
            fresh = [m for m in cands if not uses.get(m['key'], 0) and not empty_look(job, m)]
            if not fresh:
                later = {x.get('key') for x in show[i + 1:] if x}
                more = [m for m in ok_items if m not in cands and S.shows({'kind': 'main', 'about': '', 'need': main, 'also': []}, m['title'], say)
                        and not uses.get(m['key'], 0) and m['key'] != (plan[-1]['key'] if plan else None)]
                more.sort(key=lambda m: (m['key'] in later, wrong_event(m['title'], say), -concept_hits(m['title'], say)))
                cands += more[:6]; alt = {m['key'] for m in more[:6]}
        held = (t1 - sh[-1][0]) if prev and sh else 0
        lastt = [byk[p_['key']]['title'] for p_ in plan[-2:] if p_.get('key') in byk]
        same3 = lambda m: len(lastt) == 2 and alike(lastt[0], lastt[1]) and alike(m['title'], lastt[1])
        detail = False   # one still never holds over 7 s: a fresh picture of the same thing, else a closer view of it
        if prev and held > HOLD_MAX:
            fresh = [c for c in cands if c['key'] != prev and not uses.get(c['key'], 0) and clip_ok(c) and not empty_look(job, c) and not same3(c)]
            pm = byk.get(prev, {})
            if fresh: cands = fresh
            elif face(pm): cands = [c for c in cands if c['key'] != prev]   # Dec 17 (v19): never a closer view of a face
            elif not pm.get('video') and not diagram(pm): detail = True
        cands.sort(key=lambda m: (same3(m), empty_look(job, m), bool(uses.get(m['key'], 0)) and m['key'] != prev, m['key'] in alt,
                                  m['key'] != it.get('key'), not clip_ok(m), S.foreign(m['title'], sub, entities, main),
                                  uses.get(m['key'], 0), -m.get('self', 0)))  # the item the line was written for first
        while True:   # a clip is used only where its stretch on screen is not dark
            m = cands[0] if cands and clip_ok(cands[0]) else next((c for c in cands if not c.get('video')), None)
            if not m or not m.get('video') or m['key'] == prev: break
            st_ = bright_start(job, m, need, vend.get(m['key'], 0))
            if st_ is not None: m['_st'] = st_; break
            print(f"    dark on screen, not used: {clip(m['title'], 60)}"); cands = [c for c in cands if c is not m]
        if not m and article(i, t0, t1, say, sub['about']): continue
        if not m and prev and sh and sh[-1][1] in ('fit', 'vfit') and t1 - sh[-1][0] <= HOLD_LONG:   # the picture on screen stays on
            labels[-1][1] = t1
            if byk.get(prev, {}).get('video'): vend[prev] = max(vend.get(prev, 0), sh[-1][3] + (t1 - sh[-1][0]) + 0.6)
            plan.append({'line': i + 1, 'kind': 'same', 'key': prev, 'about': sub['about'], 'shows': byk[prev]['title'], 'match': True, 'src': byk[prev].get('src')})
            continue
        # Dec 17 (v8): a clip that turned out dark and a line with no sentence of its own stopped the run. Last choices
        # before nothing: the article page with its closest sentence, then the shot before stays on.
        if not m and article(i, t0, t1, say, sub['about'], loose=True): continue
        if not m and sh and plan and sh[-1][1] in ('fit', 'vfit', 'article'):
            labels[-1][1] = t1; pk = plan[-1].get('key')
            if pk in byk and byk[pk].get('video'): vend[pk] = max(vend.get(pk, 0), sh[-1][3] + (t1 - sh[-1][0]) + 0.6)
            plan.append({**plan[-1], 'line': i + 1, 'kind': 'same' if sh[-1][1] != 'article' else 'article', 'about': sub['about'],
                         'shows': plan[-1]['shows'] + ' (stays on)', 'match': True, 'text': None})
            continue
        if not m:
            bad.append(i + 1)
            plan.append({'line': i + 1, 'kind': 'none', 'key': None, 'about': sub['about'] or 'nothing named', 'shows': 'nothing shows it', 'match': False})
            sh.append([t0, 'quote', None, say, '', '', '']); labels.append([t0, t1, '']); continue
        if detail and m['key'] == prev and not m.get('video'):
            sh.append([t0, 'fit', m['key'], 1.24, round(1.28 + rnd.uniform(0, 0.01), 3)]); labels.append([t0, t1, short_credit(m)])
            plan.append({'line': i + 1, 'kind': 'detail', 'key': m['key'], 'about': sub['about'], 'shows': m['title'] + ' (closer view)',
                         'match': True, 'src': m.get('src')})
            continue
        if m['key'] == prev and sh and sh[-1][1] in ('fit', 'vfit'):
            labels[-1][1] = t1  # the same item as the line before: it stays on screen
            if m.get('video'): vend[m['key']] = max(vend.get(m['key'], 0), sh[-1][3] + (t1 - T0[i - 1]) + 0.6)
            plan.append({'line': i + 1, 'kind': 'same', 'key': m['key'], 'about': sub['about'], 'shows': m['title'], 'match': True, 'src': m.get('src')})
            continue
        uses[m['key']] = uses.get(m['key'], 0) + 1
        if m.get('video'):
            st_ = m.pop('_st', None)
            if st_ is None: st_ = bright_start(job, m, need, vend.get(m['key'], 0)) or 0.0
            vend[m['key']] = st_ + need
            sh.append([t0, 'vfit', m['key'], st_]); at = st_ + (t1 - t0) / 2
        else:
            if diagram(m): sh.append([t0, 'fit', m['key'], 1.0, 1.0, 1])   # a labeled diagram is shown whole, nothing cut
            else: sh.append([t0, 'fit', m['key'], 1.0, round(1.035 + rnd.uniform(0, 0.01), 3)])
            at = None
        labels.append([t0, t1, short_credit(m)])
        plan.append({'line': i + 1, 'kind': sh[-1][1], 'key': m['key'], 'about': sub['about'], 'shows': clip(no_ids(m['title']), 90),
                     'match': True, 'src': m.get('src'), 'clip_self': m.get('self'), 'not_this': m.get('neg'), 'at': at})
        if not m.get('video') and t1 - t0 > HOLD_MAX and not (diagram(m) and not any(   # a long line on one still (Dec 16: 8.6 s):
                not c.get('video') and c is not m and not uses.get(c['key'], 0) and not empty_look(job, c) for c in cands)):
            mid = round(t0 + (t1 - t0) / 2, 2)                              # a second picture of the same thing, else a closer view
            two = next((c for c in cands if c is not m and not c.get('video') and not uses.get(c['key'], 0) and not empty_look(job, c)
                        and not alike(c['title'], m['title'])), None)
            if two:   # a diagram gets a second picture or stays whole: a closer view of a labeled figure cut its labels (v8)
                uses[two['key']] = 1
                sh.append([mid, 'fit', two['key'], 1.0, 1.0, 1] if diagram(two) else [mid, 'fit', two['key'], 1.0, round(1.035 + rnd.uniform(0, 0.01), 3)])
                labels[-1][1] = mid; labels.append([mid, t1, short_credit(two)])
            elif not diagram(m):
                sh.append([mid, 'fit', m['key'], 1.24, round(1.28 + rnd.uniform(0, 0.01), 3)])
            if two or not diagram(m):
                plan[-1]['split'] = [mid, (two or m)['key'], clip(no_ids((two or m)['title']), 90) + ('' if two else ' (closer view)')]
    for p_ in plan:
        print(f"  {p_['line']}: {p_['kind']} {p_.get('key') or ''} | about {p_['about']} | shows {clip(p_['shows'], 80)}"
              + ('' if p_['match'] else '   DOES NOT MATCH'))
    jsave(os.path.join(job, 'plan.json'), {'lines': [{**p_, 'text': lines[p_['line'] - 1].get('text', ''), 't0': T0[p_['line'] - 1],
                                                     't1': T1[p_['line'] - 1]} for p_ in plan]})
    src = ', '.join(s['name'] for s in (meta.get('sources') or [])[:2])
    out = {'dur': dur, 'topic': pill(job, slot), 'source': src, 'shots': sh, 'ovs': ovs, 'labels': labels}
    if n < len(lines):  # SciVigil end card comes up right after the last story line, before the outro is said
        out['outro'] = round(min(starts[n], lines[n - 1].get('end', starts[n]) + 0.15), 2)
    jsave(os.path.join(job, 'shots.json'), out)
    storyboard(job)
    if bad: raise Fail(f"shots: nothing on screen shows what line {', '.join(map(str, bad))} says (storyboard.jpg)")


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
             {'space': '#space #science #shorts' if pill(job, slot) == 'space' else '#science #shorts', 'ai': '#AI #tech #shorts', 'robots': '#robotics #robots #shorts'}[slot]]
    open(os.path.join(job, 'desc.txt'), 'w', encoding='utf-8').write('\n'.join(desc))
    used = jload(USED, []); used.append({'title': meta.get('story', ''), 'sources': [{'url': x.get('url')} for x in srcs if isinstance(x, dict)], 'slot': slot, 'job': job, 'date': datetime.date.today().isoformat()})
    os.makedirs(os.path.dirname(USED), exist_ok=True); jsave(USED, used[-300:])


FINAL_REVIEW = """You are the last check on a finished SciVigil short before it can go out. Nobody else will watch it, so a problem
you let through is seen by the public. Look at every picture file listed (use Read on each one) and the texts below.

The files: lineNN.jpg shows line NN of the narration at three moments (start, middle, end), left to right. end.jpg
is the last frame (the end card).

Reject the short for any of these, which a viewer would notice:
1. A fact in the narration that the SOURCE TEXT does not state (a number, name, date or claim), or a fact changed.
2. An opinion, hype word, prediction or judgment in the narration (SciVigil rule: no opinions ever). The source's own
   facts about plans ("launches in 2027") are fine; "this could change everything" is not.
3. A picture or clip that shows something other than what its line is about (a Mars photo on a Moon line, a different
   robot or product, an unrelated person). Article page shots are fine when the page is the story's article.
4. An article page shot whose underlined words are not what the line says, or that shows clutter: ads, cookie or sign up
   boxes, buttons, menus, share rows, comment sections, cut off or overlapping text, a blank or broken page.
5. Text that overlaps or covers other text, a picture cut off badly, a black or empty frame, a picture with a watermark,
   logo slate or title card burned in.
6. An end card that does not show the SciVigil site, or the last picture showing through it.
Small things that a viewer would not notice are not reasons to reject (a slightly loose crop, a picture that is related
but general, like a rocket photo on a line about the rocket's mission).

Return JSON only: {"pass": true or false, "problems": ["line N: what is wrong, in a few plain words", ...]}
"problems" is empty when it passes."""


def final_review(job, story):
    """Claude looks at the finished short (each line's frames, the end card) and the source once, and passes or rejects
    it (Tommy, Dec 17: 20 in a row with no issues). A rejected short is thrown out by the gate and the next story made."""
    from PIL import Image
    rv = os.path.join(job, 'review'); cd = os.path.join(rv, 'claude'); shutil.rmtree(cd, ignore_errors=True); os.makedirs(cd)
    tl = jload(os.path.join(rv, 'timeline.json'), {}) or {}
    frames = sorted((float(m_.group(1)), f) for f in os.listdir(os.path.join(rv, 'frames')) for m_ in [re.match(r't([\d.]+)\.jpg$', f)] if m_)
    if not frames or not tl.get('lines'): raise Fail('final review: no frames or timeline')
    near = lambda t: os.path.join(rv, 'frames', min(frames, key=lambda x: abs(x[0] - t))[1])
    lines, files = tl['lines'], []
    for ln in lines:
        if ln['text'].strip() == OUTRO: continue
        ts = [ln['start'] + 0.6, (ln['start'] + ln['end']) / 2, max(ln['start'] + 0.6, ln['end'] - 0.3)]
        ims = [Image.open(near(t)).convert('RGB') for t in ts]
        w, h = 360, int(360 * ims[0].height / ims[0].width)
        sheet = Image.new('RGB', (3 * w + 8, h), (40, 40, 48))
        for k, im in enumerate(ims): sheet.paste(im.resize((w, h)), (k * (w + 4), 0))
        fn = f"line{ln['n']:02d}.jpg"; sheet.save(os.path.join(cd, fn), quality=88); files.append(fn)
    Image.open(os.path.join(rv, 'frames', frames[-1][1])).convert('RGB').save(os.path.join(cd, 'end.jpg'), quality=88); files.append('end.jpg')
    src = jload(os.path.join(job, 'source.json'), {}) or {}
    plan = {p_['line']: p_ for p_ in jload(os.path.join(job, 'plan.json'), {}).get('lines', []) if isinstance(p_, dict) and 'line' in p_} if os.path.exists(os.path.join(job, 'plan.json')) else {}
    def shows(n):
        p_ = plan.get(n) or {}
        return p_.get('shows') or p_.get('kind') or ''
    script = '\n'.join(f"{ln['n']}. {ln['text']}" + (f"   [shows: {clip(str(shows(ln['n'])), 90)}]" if shows(ln['n']) else '') for ln in lines)
    u = (f"STORY: {story.get('title', '')}\nSOURCES: {', '.join(x.get('name', '') + ' ' + x.get('url', '') for x in story.get('sources', []) if isinstance(x, dict))}\n\n"
         f"NARRATION (line number, words said, what the plan put on screen):\n{script}\n\nPICTURE FILES (in the current folder): {', '.join(files)}\n\n"
         f"SOURCE TEXT:\n{(src.get('body') or '')[:14000]}")
    out = sv_llm.claude_json(FINAL_REVIEW, u, timeout=1200, name='short_review', read_dir=cd)
    probs = [str(x) for x in (out or {}).get('problems') or []]
    jsave(os.path.join(rv, 'claude_review.json'), {'pass': bool((out or {}).get('pass')), 'problems': probs})
    print(f"  CLAUDE REVIEW {'pass' if out.get('pass') and not probs else 'REJECT'}" + ''.join('\n    ' + p_ for p_ in probs), flush=True)
    if not out.get('pass'): raise Fail('final review: ' + '; '.join(probs)[:250])


def main(argv):
    if argv and argv[0] == 'all':  # the daily three, one after another; one failure doesn't stop the others
        bad = []
        for sl in ('space', 'ai', 'robots'):
            print(f'##### {sl}', flush=True)
            if main([sl] + argv[1:]) != 0: bad.append(sl)
        print(f"SHORT_FAILED {','.join(bad)}" if bad else 'SHORT_OK all 3'); return 1 if bad else 0
    slot = argv[0] if argv and argv[0] in SLOT_FILES else None
    if not slot: print(__doc__); return 2
    opt = {argv[i]: argv[i + 1] for i in range(1, len(argv) - 1) if argv[i].startswith('--') and argv[i] not in ('--plan-only', '--no-gate')}
    date = opt.get('--date', datetime.date.today().isoformat())
    job = opt.get('--job') or os.path.join(SHORTS_DIR, f'short-{date}-{slot}')
    steps = opt.get('--steps', ','.join(STEPS)).split(',')
    if '--plan-only' in argv: steps = [x for x in steps if x not in ('mix', 'render', 'review')]  # stop at the storyboard
    os.makedirs(job, exist_ok=True)
    os.environ['SV_JOB'] = os.path.basename(os.path.normpath(job))   # names the job in work/claude_usage.jsonl
    # Dec 17 (Tommy: "20 videos in a row with no issues"): the final gate. A story whose script fails its checks, or
    # whose finished short fails the frame check, is thrown out and the next story is made instead, up to 3 stories.
    if 'pick' in steps and '--no-gate' not in argv:
        rej_p = os.path.join(job, 'rejected.json')
        for n_ in range(3):
            code, why_ = run_once(job, slot, steps)
            if code == 0: print('SHORT_OK ' + job); return 0
            if not why_: return code
            st_ = jload(os.path.join(job, 'story.json'), {}) or {}
            rej = jload(rej_p, []) or []
            rej.append({'title': st_.get('title', ''), 'urls': [x.get('url') for x in st_.get('sources', []) or [] if isinstance(x, dict)], 'why': why_[:300]})
            jsave(rej_p, rej)
            jsave(USED, [u for u in jload(USED, []) or [] if not (u.get('job') == job and u.get('title') == rej[-1]['title'])])
            g = (jload(REJECTED, []) or []) + [rej[-1]]; os.makedirs(os.path.dirname(REJECTED), exist_ok=True); jsave(REJECTED, g[-300:])
            print(f'  GATE thrown out ({why_[:200]}): {st_.get("title", "")}', flush=True)
        print(f'SHORT_FAILED gate: 3 stories thrown out, last: {why_[:200]}'); return 1
    code, why_ = run_once(job, slot, steps)
    if code == 0: print('SHORT_OK ' + job)
    return code


def run_once(job, slot, steps):
    """One story through the steps. Returns (0, '') when it passes; (1, why) when the story is to blame and the next one
    can be tried; (1, '') when something else broke (no story left, render or mix failed), which another story won't fix."""
    step = '?'
    try:
        story = jload(os.path.join(job, 'story.json')); meta = jload(os.path.join(job, 'meta.json')); creds = jload(os.path.join(job, 'credits.json'))
        for step in STEPS:
            if step not in steps: continue
            print(f'== {step}', flush=True)
            if step == 'pick': story = pick(job, slot)
            elif step == 'media': creds = media(job, slot, story)
            elif step == 'write': meta = write(job, story, creds)
            elif step == 'rank': rank(job)
            elif step == 'place':
                if 'write' not in steps: meta = place(job, story, creds, meta)
            elif step == 'voice': voice(job)
            elif step == 'shots': shots(job, slot, meta, creds)
            elif step == 'mix': mix(job)
            elif step == 'render': render(job); finish(job, slot, meta, creds)
            elif step == 'review':
                r = subprocess.run([sys.executable, os.path.join(HERE, 'review.py'), job], capture_output=True, text=True, encoding='utf-8', errors='replace')
                outl = (r.stdout + r.stderr).strip().splitlines() or ['review: no output']
                for l in outl[:-1]:
                    if l.strip().startswith('CHECK '): print('  ' + l.strip())
                print('  ' + outl[-1])
                if not outl[-1].startswith('REVIEW_OK'):
                    probs = '; '.join(l.strip()[6:] for l in outl if l.strip().startswith('CHECK '))
                    raise Fail('frame check: ' + (probs or outl[-1])[:250])
                if WRITER == 'claude': final_review(job, story)
    except (Fail, sv_llm.LLMError) as e:
        print(f'SHORT_FAILED {step}: {e}', flush=True)
        return 1, ('' if step in ('pick', 'mix', 'render') or isinstance(e, sv_llm.LLMError) and 'cut off' not in str(e) else f'{step}: {e}')
    except Exception as e:
        print(f'SHORT_FAILED {step}: {type(e).__name__}: {e}', flush=True); return 1, ''
    return 0, ''


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
