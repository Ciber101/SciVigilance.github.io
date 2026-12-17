#!/usr/bin/env python3
"""Every word the voice will say, checked against a pronunciation dictionary. Script only, no AI.

The dictionary is the CMU Pronouncing Dictionary (134,000 English words with their sounds, BSD license,
scripts/lexicon/). On top of it: SciVigil's own respellings in scripts/pronounce.json.

  known(token)            is this spoken word in the dictionary or one of our respellings?
  same_sound(a, b)        do two words sound the same (their / there, two / to)?
  review(job, line, words) adds words the dictionary doesn't know to work/pronounce_review.json, so each one
                          can get a respelling in pronounce.json once; the voice check still has to hear it right.
  python scripts/lexicon.py "text"   prints every spoken word and whether it is known
"""
import datetime, gzip, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
REVIEW = os.path.join(ROOT, 'work', 'pronounce_review.json')
_CMU, _OURS = None, None


def cmu():
    global _CMU
    if _CMU is None:
        _CMU = {}
        with gzip.open(os.path.join(HERE, 'lexicon', 'cmudict.dict.gz'), 'rt', encoding='utf-8') as f:
            for row in f:
                w, _, ph = row.partition(' ')
                w = re.sub(r'\(\d+\)$', '', w).lower(); ph = re.sub(r'\d', '', ph.split('#')[0]).strip()
                if ph: _CMU.setdefault(w, set()).add(ph)
    return _CMU


def ours():
    """Words of our own respellings (nahsa, bayss, ...): known on purpose."""
    global _OURS
    if _OURS is None:
        import tts_normalize
        d = tts_normalize.load_dict(); _OURS = set()
        for k, v in d['say'].items():  # the respellings and the written names they stand for
            _OURS |= set(re.findall(r"[a-z]+(?:'[a-z]+)?", (v + ' ' + k).lower().replace('-', ' ')))
        for k, vs in d.get('alt', {}).items():
            for v in vs: _OURS |= set(re.findall(r"[a-z]+(?:'[a-z]+)?", v.lower().replace('-', ' ')))
    return _OURS


def base(t):
    return re.sub(r"'s$|s'$", '', t)


def known(t):
    t = t.lower()
    if len(t) == 1 or t.isdigit(): return True  # spelled letters (A I, O T Vs) and digits
    c = cmu(); o = ours()
    return any(x in c or x in o for x in (t, base(t), t.rstrip('s')))


def in_cmu(t):
    t = t.lower(); c = cmu()
    return any(x in c for x in (t, base(t), t.rstrip('s')))


def _merged(ph):
    # Dec 17 (v18): the voice says 'aw' and 'ah' alike (Plaut, said P L AO T, was written 'plot' in every take):
    # AO counts as AA unless an R follows (four and far stay apart)
    return re.sub(r'\bAO\b(?! R\b)', 'AA', ph)


def same_sound(a, b):
    c = cmu(); pa, pb = c.get(a.lower()), c.get(b.lower())
    return bool(pa and pb and ({_merged(x) for x in pa} & {_merged(x) for x in pb}))


def unknown_words(tokens):
    return sorted({t for t in tokens if not known(t)})


def review(job, line, words, heard_ok):
    """Remember words the dictionary doesn't know, with the line and whether the voice check heard them right:
    in the repo's work/pronounce_review.json (all runs) and in the job folder (this run)."""
    if not words: return
    for path in (REVIEW, os.path.join(job, 'pronounce_review.json')):
        try: r = json.load(open(path, encoding='utf-8'))
        except Exception: r = {}
        for w in words:
            e = r.setdefault(w, {'count': 0, 'heard_right': 0})
            e['count'] += 1; e['heard_right'] += 1 if heard_ok.get(w) else 0
            e['last_line'] = line; e['last_job'] = os.path.basename(job.rstrip('\\/')); e['date'] = datetime.date.today().isoformat()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(dict(sorted(r.items())), open(path, 'w', encoding='utf-8'), indent=1, ensure_ascii=False)


if __name__ == '__main__':
    sys.path.insert(0, HERE)
    import tts_normalize
    s = tts_normalize.normalize(' '.join(sys.argv[1:]))
    toks = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", re.sub(r'[-/]', ' ', s.lower()))
    print(s)
    for t in toks: print(('  ok   ' if known(t) else '  NEW  ') + t)
