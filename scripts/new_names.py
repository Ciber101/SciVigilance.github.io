#!/usr/bin/env python3
"""New names the voice had to guess, collected through the week and mailed to Tommy once a week to check.

A guess is a word the voice says without a known sound: a word in neither the CMU dictionary nor
scripts/pronounce.json, or a capital-letter name the script decided on its own to read as letters or as a word.
Each one is kept with how it was said and the line it came from. Names later added to pronounce.json drop off.

  note(flags, unknown, line, where)    called by the voice scripts (shorts, site audio) for every line they say
  python scripts/new_names.py list     prints what is waiting
  python scripts/new_names.py mail     prints the mail for the names not mailed yet:
                                       NEW_NAMES_OK <count> then the mail text, or NEW_NAMES_NONE
  python scripts/new_names.py sent     marks those names mailed (n8n runs it after the mail went out)
Kept in work/new_names.json. Script only, no AI.
"""
import datetime, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
STORE = os.path.join(ROOT, 'work', 'new_names.json')
sys.path.insert(0, HERE)


def _load():
    try: return json.load(open(STORE, encoding='utf-8'))
    except Exception: return {}


def _save(d):
    os.makedirs(os.path.dirname(STORE), exist_ok=True)
    json.dump(dict(sorted(d.items(), key=lambda x: x[0].lower())), open(STORE, 'w', encoding='utf-8'), indent=1, ensure_ascii=False)


def _listed():
    import tts_normalize
    D = tts_normalize.load_dict()
    return {k.lower() for k in D['say']} | {w.lower() for w in D['word']} | {w.lower() for w in D['spell']}


def note(flags, unknown, line, where):
    """flags: (word, why) pairs from tts_normalize.normalize; unknown: spoken words not in any dictionary."""
    try:
        import tts_normalize
        items = []
        for w, why in flags or []:
            if 'acronym' in why: items.append((w, f'as a word: {w.capitalize()}'))
            elif 'model or part' in why: items.append((w, 'as ' + tts_normalize.normalize(w)))
        caps = set(re.findall(r'\b[A-Z][A-Z&]{1,}\b', line))
        listed = _listed()
        for w in sorted(caps):  # all-caps names the script read as letters on its own
            if w.lower() in listed or w in {x for x, _ in items}: continue
            out = tts_normalize.normalize(w)
            if ' ' in out: items.append((w, 'as letters: ' + out))
        for w in unknown or []:
            orig = next((m for m in re.findall(r"[A-Za-z][\w']*", line) if re.sub(r"'s$", '', m.lower()) == w), None)
            if orig: items.append((re.sub(r"'s$", '', orig), 'as written, from its spelling (not in the dictionary)'))
        if not items: return
        d = _load(); today = datetime.date.today().isoformat()
        for w, how in items:
            if w.lower() in listed: continue
            e = d.setdefault(w, {'said': how, 'first': today, 'count': 0, 'mailed': False})
            e.update(said=how, last=today, line=line[:200], where=where); e['count'] += 1
        _save(d)
    except Exception as x:  # the list must never stop a voice run
        print('new_names: could not note:', x, file=sys.stderr)


def waiting():
    listed = _listed()
    return {w: e for w, e in _load().items() if w.lower() not in listed}


def main(a):
    cmd = a[0] if a else 'list'
    w = waiting()
    if cmd == 'list':
        for k, e in w.items(): print(f"{k}: {e['said']} ({e['count']}x, {'mailed' if e['mailed'] else 'new'}) {e['line'][:80]}")
        print(f'NEW_NAMES_OK {len(w)} waiting'); return 0
    if cmd == 'mail':
        new = {k: e for k, e in w.items() if not e.get('mailed')}
        if not new: print('NEW_NAMES_NONE'); return 0
        rows = [f'{n}. {k}: said {e["said"]}\n   in: "{e["line"][:140]}"' for n, (k, e) in enumerate(new.items(), 1)]
        print(f'NEW_NAMES_OK {len(new)}')
        print(f'New names the voice guessed this week ({len(new)}). If any is said wrong, tell Claude how it should '
              'sound (like "ESA should be ee-suh") and it stays fixed for good.\n\n' + '\n\n'.join(rows))
        return 0
    if cmd == 'sent':
        d = _load(); n = 0
        for k in w:
            if not d[k].get('mailed'): d[k]['mailed'] = True; n += 1
        _save(d); print(f'NEW_NAMES_OK {n} marked mailed'); return 0
    print(__doc__); return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
