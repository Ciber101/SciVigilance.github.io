#!/usr/bin/env python3
"""The only model step of the site refresh: writing.

  python scripts/writer.py summaries          -> data/summaries.json   (2 to 4 sentence explainer per news card, new cards only)
  python scripts/writer.py explainers [--force]-> data/top_stories.json, science_stories.json, ai_stories.json, robot_stories.json
                                                  (only when the last write is older than SV_EXPLAIN_HOURS, default 5.5)

Python does all the fetching, picking and checking. The model (scripts/sv_llm.py: Claude Code first, local Ollama
as fallback) only turns source text into plain sentences. Guards, same spirit as the old summarize.py:
  - stories can only cite source ids that Python gave it, so every link is a real article we read
  - any sentence with a number that is not in the cited source text is dropped
  - card summaries that copy 10+ words in a row from the source are rejected
  - blocklisted terms / urls (data/blocklist.json) are never written
If writing fails, the previous files are kept as they are."""
import argparse, concurrent.futures, datetime, html, json, os, re, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sv_llm

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
D = lambda f: os.path.join(DATA, f)
UA = {'User-Agent': 'Mozilla/5.0 (SciVigilance explainer; +https://ciber101.github.io/SciVigilance.github.io/)'}
BOILER = re.compile(r'(subscribe|newsletter|cookie|getty images|all rights reserved|sign up|advertis|written, fact-checked)', re.I)
TAGS = {'Space', 'Physics', 'Biology', 'Health', 'Earth', 'Tech', 'AI', 'Robots'}


# ---------- small helpers ----------
def load(f, default=None):
    try:
        return json.load(open(D(f), encoding='utf-8'))
    except Exception:
        return default


def save(f, obj):
    tmp = D(f) + '.tmp'
    json.dump(obj, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    os.replace(tmp, D(f))


def now_pt():
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo('America/Los_Angeles'))
    except Exception:  # Windows without tzdata: fall back to a fixed offset (PST/PDT by month)
        utc = datetime.datetime.now(datetime.timezone.utc)
        off = -7 if 3 < utc.month < 11 else -8
        return utc.astimezone(datetime.timezone(datetime.timedelta(hours=off)))


def stamp():
    t = now_pt().replace(second=0, microsecond=0)
    return t.isoformat(), t.strftime('%b %d, %Y, %I:%M %p PT').replace(' 0', ' ')


def page_text(url, limit):
    try:
        h = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20).read(1500000).decode('utf8', 'ignore')
    except Exception:
        return ''
    h = re.sub(r'<(script|style|nav|footer|header|aside|figure|form)[^>]*>.*?</\1>', ' ', h, flags=re.S | re.I)
    ps = [html.unescape(re.sub(r'<[^>]+>', ' ', p)) for p in re.findall(r'<p[^>]*>(.*?)</p>', h, re.S | re.I)]
    ps = [re.sub(r'\s+', ' ', p).strip() for p in ps]
    ps = [p for p in ps if len(p) > 80 and not BOILER.search(p)]
    return ' '.join(ps)[:limit]


def fetch_all(urls, limit):
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        return dict(zip(urls, ex.map(lambda u: page_text(u, limit), urls)))


def _meta_desc(h):
    found = {}
    for tag in re.findall(r'<meta\b[^>]*>', h[:400000], re.I):
        key = re.search(r'(?:property|name)\s*=\s*["\']([^"\']+)', tag, re.I)
        val = re.search(r'content\s*=\s*"([^"]*)"', tag, re.I) or re.search(r"content\s*=\s*'([^']*)'", tag, re.I)
        if key and val: found.setdefault(key.group(1).lower(), val.group(1))
    for k in ('og:description', 'description', 'twitter:description'):
        if found.get(k): return html.unescape(found[k])
    return ''


def page_info(url, limit):
    """The publisher's own short description (meta tags) plus the article's body text."""
    try:
        h = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20).read(1500000).decode('utf8', 'ignore')
    except Exception:
        return {'desc': '', 'body': ''}
    desc = _meta_desc(h)
    h = re.sub(r'<(script|style|nav|footer|header|aside|figure|form)[^>]*>.*?</\1>', ' ', h, flags=re.S | re.I)
    ps = [html.unescape(re.sub(r'<[^>]+>', ' ', p)) for p in re.findall(r'<p[^>]*>(.*?)</p>', h, re.S | re.I)]
    ps = [re.sub(r'\s+', ' ', p).strip() for p in ps]
    return {'desc': desc, 'body': ' '.join(p for p in ps if len(p) > 80 and not BOILER.search(p))[:limit]}


# Case matters: "US", "U.S.", "a.i. solutions", "Artemis I" and "Phase I" are not first person.
FIRST_PERSON = re.compile(
    r"\b(?:[Ww]e|[Oo]urs?|[Uu]s|[Mm]y)\b(?![.’'])|\b[Ww]e['’](?:re|ve|ll|d)\b|\bI['’](?:m|ve|ll|d)\b"
    r"|(?<![.\w])(?<!Artemis )(?<!Apollo )(?<!Gemini )(?<!Phase )(?<!Stage )(?<!Block )(?<!Type )(?<!Part )(?<!Mark )I\b(?![.\w-])"
    r"(?=\s+(?:am|was|have|had|think|believe|feel|will|would|can|could|do|did|don't|want|love|hope|guess|know|see|saw|just|really|found|got|need|mean)\b)")
JUNK = re.compile(r'(appeared first on|brought to you by|click here|read more|continue reading|sponsored|this article|this post|'
                  r'in this (video|episode|article|post)|subscribe|sign up|^by [A-Z])', re.I)


def blurb(*texts, title=''):
    """Build a card explainer from the publisher's own words: whole sentences only, no opinions, no first person,
    no promo lines, 2 to 3 sentences, at most about 70 words."""
    out, seen = [], set()
    for t in texts:
        t = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', t or ''))).strip()
        for snt in sentences(t):
            snt = snt.strip(' "“”')
            key = ' '.join(words(snt))
            if (not key or key in seen or snt.endswith(('…', '...', '[…]')) or ABBR.search(snt) or not re.search(r'[.!?]["”’)]?$', snt)
                    or snt.endswith('?') or len(words(snt)) < 5 or OPINION.search(snt) or FIRST_PERSON.search(snt)
                    or JUNK.search(snt) or re.search(r'[ÃÂ�]|â€', snt)):
                continue
            if out and len(words(' '.join(out + [snt]))) > 70: break
            seen.add(key); out.append(snt)
            if len(out) == 3: break
    s = ' '.join(out)
    return s if len(words(s)) >= 15 and ' '.join(words(s)) != ' '.join(words(title)) else ''


def words(s): return re.findall(r"[a-z0-9']+", s.lower())


def overlap(a, b, n=10):
    bw = words(b); grams = {tuple(bw[i:i + n]) for i in range(len(bw) - n + 1)}
    aw = words(a); return any(tuple(aw[i:i + n]) in grams for i in range(len(aw) - n + 1))


ABBR = re.compile(r'(?:\b(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|Mr|Mrs|Ms|Dr|Prof|St|Sr|Jr|vs|etc|Inc|Corp|Ltd|Co|No|Fig|approx|U\.S|U\.K|e\.g|i\.e)|\b[A-Z])\.$')


def sentences(s):
    s = re.sub(r'\s+([.,!?;:])', r'\1', s.strip())
    parts = re.split(r'([.!?]["”’)]?)\s+(?=[A-Z0-9"“])', s)
    out = []
    for x in (a + b for a, b in zip(parts[0::2], parts[1::2] + [''])):
        x = x.strip()
        if not x: continue
        if out and ABBR.search(out[-1]): out[-1] += ' ' + x   # "Dec. 15", "Dr. Smith", "U.S. Army" aren't sentence ends
        else: out.append(x)
    return out


def numbers_ok(sentence, source):
    src = source.replace(',', '')
    return all(n in src for n in re.findall(r'\d+(?:\.\d+)?', sentence.replace(',', '')))


# SciVigil publishes facts only, never opinions (Tommy's rule). A sentence with one of these words is dropped
# unless the source itself uses the word (then it's the source's claim, which the prompt says to attribute).
OPINION = re.compile(r"\b(groundbreaking|ground-breaking|breakthrough|revolutionary|revolutioni[sz]e\w*|game[- ]chang\w+|exciting|excitingly|"
                     r"impressive|remarkabl[ey]|stunning|incredibl[ey]|amazing|astonishing|fascinating|mind-blowing|unprecedented|"
                     r"huge|massive|monumental|landmark|historic|thrilling|staggering|jaw-dropping|transformative|paradigm|"
                     r"major leap|giant leap|crucial|vital|importantly|significantly|notably|interestingly|"
                     r"this (could|may|might|will) (change|transform|reshape|revolution\w*|pave)|pav(e|es|ing) the way|"
                     r"why (it|this) matters|it remains to be seen|only time will tell|exciting times)\b", re.I)


def opinion_free(sentence, source):
    return all(m.group(0).lower() in source.lower() for m in OPINION.finditer(sentence))


# Quoted praise and feelings are still opinions (Tommy: "NO opinions EVER"), even when the source prints them.
QUOTED = re.compile(r"[“”\"]|\b(said|says|saying|called|calls|noted|added|told)\b", re.I)
FEEL = re.compile(r"\b(celebrat\w*|extraordinar\w*|deeply|moved|proud|honou?red|thrill\w*|delight\w*|excit\w*|historic|milestone|"
                  r"great|greatest|wonderful|beautiful|amazing|incredibl[ey]|happy|pleased|grateful|hope[sd]?|hopeful|believe[sd]?|"
                  r"important|makes? a difference|matters|never easy|demanding|challenging|tested us|best|worst|love[sd]?|"
                  r"fantastic|tremendous|excellent|outstanding|brilliant|dream|inspir\w*|honou?r)\b", re.I)


def fact_only(sentence):
    """False for a sentence that carries a view: an opinion word, or a quote that praises or expresses a feeling."""
    return not OPINION.search(sentence) and not (QUOTED.search(sentence) and FEEL.search(sentence))


def keep_checked(text, source):
    """Drop sentences with numbers the source doesn't have, or opinion words the source doesn't use."""
    kept = [s for s in sentences(re.sub(r'\s+', ' ', text or '')) if numbers_ok(s, source) and opinion_free(s, source) and fact_only(s)]
    return ' '.join(kept).strip()


def blocklist():
    b = load('blocklist.json', {}) or {}
    return [t.lower() for t in b.get('terms', []) + b.get('urls', [])]


def blocked(blob, terms): return any(t in blob.lower() for t in terms)


# ---------- card summaries ----------
SUM_SYSTEM = ("You write short explainers for the news cards of SciVigilance, a science and AI news site. "
              "You get a JSON list of items, each with an id, a headline and source text. For EACH item write 2 to 4 plain sentences "
              "in your own words, using ONLY facts in that item's source text: first what happened, then the context or next step the source states. "
              "Do not copy phrases from the source. Do not add any fact, number, name or claim that is not in the source. "
              "If the source says little, write only 2 short sentences. Write in the third person about the organization or researchers "
              "(never 'we' or 'our'). Keep tense exactly as the source: if something is planned, proposed or a study suggests it, say so; "
              "never state it as done or proven. NO OPINIONS EVER: only facts the source gives, no judgment or hype words (like groundbreaking, exciting, impressive, remarkable, huge, game changer), no predictions or takes of your own, no 'this matters because'. No headings, no lists, no quotes, no dashes, no mention of 'the article' or 'the source'. "
              "If an item's source text is too thin or off topic, use an empty string. "
              'Reply with JSON only: {"items": [{"id": "...", "s": "..."}]}')


def summaries(max_new=None):
    max_new = max_new or int(os.environ.get('SV_MAX_NEW', '120'))
    latest = load('latest.json', {}) or {}
    items = (latest.get('articles') or []) + (latest.get('ai') or []) + (latest.get('robots') or [])
    cache = load('summaries.json', {}) or {}
    live = {a['url'] for a in items if a.get('url')}
    cache = {u: v for u, v in cache.items() if u in live}
    # A rejected draft gets up to 3 tries over later runs (the writer may have been the fallback model);
    # "too little source text" is final.
    # Empty entries from before the script-first writer (no 'v2') get one more look by the script.
    retry = lambda u: u in cache and not cache[u].get('s') and (not cache[u].get('v2') or (
        cache[u].get('why', '').startswith('rejected') and cache[u].get('tries', 1) < 3))
    todo, seen = [], set()
    for a in items:
        if a.get('url') and (a['url'] not in cache or retry(a['url'])) and a['url'] not in seen:
            seen.add(a['url']); todo.append(a)
    todo = todo[:max_new]
    if not todo:
        save('summaries.json', cache)
        print(f'summaries: nothing new ({len(cache)} cached)')
        return {'new': 0, 'writer': None}
    # 1) Script: the publisher's own description and feed text, cleaned. No model at all.
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        info = dict(zip([a['url'] for a in todo], ex.map(lambda a: page_info(a['url'], 2200), todo)))
    work, src_of = [], {}
    made = rej = gap = 0; writer = None
    for i, a in enumerate(todo):
        pi = info[a['url']]
        s = blurb(pi['desc'], a.get('summary') or '', title=a['title'])
        if s:
            cache[a['url']] = {'s': s, 'from': 'source'}; made += 1; continue
        # 2) Only when the publisher gives no usable blurb but the page has real text, local Qwen fills the gap.
        text = ((a.get('summary') or '') + ' ' + pi['body']).strip()
        if len(words(pi['body'])) < 60:
            cache[a['url']] = {'s': '', 'why': 'no usable source text', 'v2': True}; continue
        k = f'k{i}'
        src_of[k] = (a, text)
        work.append({'id': k, 'headline': a['title'], 'source_text': text})
    for c in range(0, len(work), 20):
        chunk = work[c:c + 20]
        t0 = time.time()
        try:
            out, writer = sv_llm.ask_json(f'summaries-{c // 20}', SUM_SYSTEM, json.dumps({'items': chunk}, ensure_ascii=False))
            print(f'summaries: gap batch of {len(chunk)} written by {writer} in {time.time() - t0:.0f}s', file=sys.stderr)
        except sv_llm.LLMError as ex:
            print(f'summaries: writer failed for a batch after {time.time() - t0:.0f}s, will retry next run:', ex, file=sys.stderr); continue
        got = {str(x.get('id')): x.get('s') or '' for x in (out.get('items') or []) if isinstance(x, dict)}
        for w in chunk:
            a, text = src_of[w['id']]
            s = keep_checked(got.get(w['id'], ''), text + ' ' + a['title'])
            sents = sentences(s)[:4]; s = ' '.join(sents)
            bad = (not s or len(words(s)) < 15 or overlap(s, text + ' ' + a['title'])
                   or FIRST_PERSON.search(s) or OPINION.search(s)
                   or re.search(r'\b(the article|the source|tomorrow)\b', s, re.I))
            if bad:
                tries = (cache.get(a['url']) or {}).get('tries', 0) + 1
                cache[a['url']] = {'s': '', 'why': f'rejected (empty, too short or copied) by {writer}', 'tries': tries, 'v2': True}; rej += 1
            else:
                cache[a['url']] = {'s': s}; gap += 1
    save('summaries.json', cache)
    print(f'summaries: {len(cache)} cached, {made} from the source by script, {gap} by {writer or "no model"}, {rej} rejected, {len(todo)} processed')
    return {'new': made + gap, 'writer': 'script' + (f'+{writer}' if gap else '')}


# ---------- "explained" articles ----------
EXP_SYSTEM = """You are the writer for SciVigilance, a site with daily space, science, AI and robotics news. You get candidate stories, each with an id (S = science, A = AI, R = robots), source name, date, headline and the article text we fetched. Write four sets of short explained articles from them.

Rules for every story:
- Use ONLY facts stated in the cited candidates' text. Never invent numbers, names, dates, quotes or claims. Every number you write must appear in the cited text.
- Attribute claims to who made them ("NASA says", "the researchers report"). Keep tense exactly as the source: planned stays planned, a study suggests stays suggests. No speculation, no hype words.
- NO OPINIONS EVER. Only facts the sources give. No judgment or hype words (groundbreaking, exciting, impressive, remarkable, stunning, huge, major leap, game changer), no predictions, takes or "what this means" of your own. If the source gives an expert's view, attribute it to them.
- Plain, clear English for a curious general reader. Third person. No headings, lists, emoji or dashes inside sentences. You may quote one short line in quotation marks if the text has it.
- Cite 1 to 3 candidate ids per story in "sources". A story may combine candidates only if they cover the same news.
- "tag" is one of: Space, Physics, Biology, Health, Earth, Tech, AI, Robots.
- Title: a plain factual headline in sentence case, under 110 characters.

The four sets:
- "top": 4 to 6 of the biggest stories across all candidates, space first and foremost, then the most important AI, science and robot news. Each has 3 or 4 paragraphs of 60 to 110 words.
- "science": 2 to 4 stories from S ids only. Natural sciences only (space, physics, chemistry, biology, earth, medicine). No policy, economics, education, wildfire, smoke or pollution-exposure stories. 2 or 3 paragraphs of 50 to 90 words.
- "ai": 2 to 4 stories from A ids only, about AI models, research and tools. Skip funding, lawsuits and business deals. 2 or 3 paragraphs of 50 to 90 words.
- "robots": 2 to 4 stories from R ids only, about real robots, humanoids, drones or self-driving machines. 2 or 3 paragraphs of 50 to 90 words.
Prefer the newest candidates. A story can appear in "top" and in its section, but rewrite it shorter for the section.

Reply with JSON only:
{"top": [{"title": "...", "tag": "...", "sources": ["S1"], "paragraphs": ["...", "..."]}], "science": [...], "ai": [...], "robots": [...]}"""


def _related_score(a, pool):
    stop = set('the a an of to in on for and or with from by is are was be as at its it this that new how why what can could may will after over into than more most first about their they has have just out up'.split())
    k = {w for w in re.findall(r"[a-z0-9][a-z0-9'-]{2,}", a['title'].lower()) if w not in stop}
    return len({b['source'] for b in pool if b is not a and len(k & set(words(b['title'] + ' ' + b.get('summary', '')))) >= 2})


def _recent(items, days):
    cut = (now_pt().date() - datetime.timedelta(days=days)).isoformat()
    return [a for a in items if (a.get('date') or '') >= cut]


def pick_candidates():
    latest = load('latest.json', {}) or {}
    terms = blocklist()
    ok = lambda a: not blocked(a['title'] + ' ' + a['url'], terms)
    sci = [a for a in latest.get('articles', []) if 'AI' not in (a.get('tags') or []) and ok(a)]
    ai = [a for a in latest.get('ai', []) if ok(a)]
    rob = [a for a in latest.get('robots', []) if ok(a)]
    every = sci + ai + rob
    sci = sorted(_recent(sci, 3), key=lambda a: (_related_score(a, every), 'Space' in (a.get('tags') or []), a.get('ts', '')), reverse=True)[:14]
    ai = _recent(ai, 3)[:10]  # already ranked by update_news.py (frontier labs first)
    rob = _recent(rob, 4)[:8]
    cands = {}
    for prefix, lst in (('S', sci), ('A', ai), ('R', rob)):
        for i, a in enumerate(lst, 1):
            cands[f'{prefix}{i}'] = a
    return cands


def _build_story(s, cands, allowed, texts, terms, min_par, max_par):
    if not isinstance(s, dict): return None
    ids = [i for i in (s.get('sources') or []) if i in cands and i[0] in allowed][:3]
    if not ids: return None
    src_text = ' '.join(cands[i]['title'] + ' ' + (cands[i].get('summary') or '') + ' ' + texts.get(cands[i]['url'], '') for i in ids)
    pars = [keep_checked(p, src_text) for p in (s.get('paragraphs') or []) if isinstance(p, str)]
    pars = [p for p in pars if len(words(p)) >= 12][:max_par]
    title = re.sub(r'\s+', ' ', str(s.get('title') or '')).strip()
    if len(pars) < min_par or not title or not numbers_ok(title, src_text) or not opinion_free(title, src_text): return None
    tag = s.get('tag') if s.get('tag') in TAGS else ({'A': 'AI', 'R': 'Robots'}.get(ids[0][0]) or (cands[ids[0]].get('tags') or ['Space'])[0])
    story = {'title': title, 'tag': tag, 'date': max(cands[i]['date'] for i in ids), 'paragraphs': pars,
             'sources': [{'name': cands[i]['source'], 'url': cands[i]['url'], 'date': cands[i]['date']} for i in ids]}
    blob = json.dumps(story, ensure_ascii=False)
    if blocked(blob, terms) or re.search('[ÃÂ�]|â€', blob): return None
    return story, ids


def explainers(force=False):
    hours = float(os.environ.get('SV_EXPLAIN_HOURS', '11.5'))  # twice a day keeps model use low
    old = load('top_stories.json', {}) or {}
    try:
        age = (now_pt() - datetime.datetime.fromisoformat(old['updated'])).total_seconds() / 3600
    except Exception:
        age = 999
    if not force and age < hours:
        print(f'explainers: last written {age:.1f}h ago, next after {hours}h')
        return {'changed': False, 'top_changed': False, 'writer': None}
    cands = pick_candidates()
    if len(cands) < 4:
        print('explainers: too few fresh candidates; keeping old files'); return {'changed': False, 'top_changed': False, 'writer': None}
    texts = fetch_all([a['url'] for a in cands.values()], 5000)
    cands = {k: a for k, a in cands.items() if len(texts.get(a['url'], '')) >= 500}  # unreadable pages can't back any facts
    plan = [('top', 'top_stories.json', 'SAR', 2, 4, 4, 6), ('science', 'science_stories.json', 'S', 1, 4, 1, 6),
            ('ai', 'ai_stories.json', 'A', 1, 4, 1, 6), ('robots', 'robot_stories.json', 'R', 1, 4, 1, 6)]

    # One small call per set instead of one huge one: each finishes in a few minutes, the four run side by side,
    # and one failing set no longer throws away the other three.
    def write_set(key, allowed):
        blocks = [f"[{k}] {a['source']} | {a['date']} | {a['title']}\n{texts[a['url']]}" for k, a in cands.items() if k[0] in allowed]
        if not blocks:
            return key, {}, None
        msg = (f'Write ONLY the "{key}" set this time. Reply with JSON only: {{"{key}": [...]}}\n\nCandidates:\n\n' + '\n\n'.join(blocks))
        t0 = time.time()
        try:
            out, writer = sv_llm.ask_json(f'explainers-{key}', EXP_SYSTEM, msg)
            print(f'explainers: {key} written by {writer} in {time.time() - t0:.0f}s', file=sys.stderr)
            return key, out, writer
        except sv_llm.LLMError as ex:
            print(f'explainers: {key} writer failed after {time.time() - t0:.0f}s; keeping old file:', ex, file=sys.stderr)
            return key, {}, None

    workers = 1 if sv_llm.MODE == 'ollama' else 4  # one local model works best one job at a time
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        outs = {k: (o, w) for k, o, w in ex.map(lambda p: write_set(p[0], p[2]), plan)}
    writers = sorted({w for _, w in outs.values() if w})
    terms = blocklist(); iso, pt = stamp(); res = {'changed': False, 'top_changed': False, 'writer': '+'.join(writers) or None}
    for key, fname, allowed, min_par, max_par, lo, hi in plan:
        stories, titles = [], set()
        for s in (outs[key][0] or {}).get(key) or []:
            built = _build_story(s, cands, allowed, texts, terms, min_par, max_par)
            if not built or built[0]['title'].lower() in titles: continue
            story, ids = built
            if key != 'top':
                img = cands[ids[0]].get('image')
                if img and img.startswith('https://'):
                    story['image'] = {'url': img, 'credit': cands[ids[0]]['source'], 'alt': story['title']}
            titles.add(story['title'].lower()); stories.append(story)
        stories = stories[:hi]
        if len(stories) < lo:
            print(f'explainers: {key} has {len(stories)} usable stories (need {lo}); keeping old {fname}'); continue
        prev = load(fname, {}) or {}
        new = {'updated': iso, 'updated_pt': pt, 'stories': stories}
        if key == 'top' and prev.get('audio') and [s['paragraphs'] for s in prev.get('stories', [])] == [s['paragraphs'] for s in stories]:
            new['audio'] = prev['audio']
        save(fname, new)
        res['changed'] = True
        if key == 'top': res['top_changed'] = True
        print(f'explainers: wrote {fname} with {len(stories)} stories')
    return res


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('what', choices=['summaries', 'explainers'])
    ap.add_argument('--force', action='store_true')
    a = ap.parse_args()
    r = summaries() if a.what == 'summaries' else explainers(a.force)
    print(json.dumps(r))
