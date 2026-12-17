#!/usr/bin/env python3
r"""SciVigil short narration: Chatterbox voice, checked word by word with Whisper, with word timings for captions.

  C:\Users\robbi\ShortsRender\voicetest\venv\Scripts\python.exe shorts\voice.py JOB_DIR
  JOB_DIR/script.json: {"lines": [...], "outro_say": "...", "outro_gap": 0.9, "outro_exaggeration": 0.55}
  writes voice.wav, timing.json ({lines: [{text, start, end, match, words: [[word, start, end]]}], duration}),
  voice_report.json. Last line: VOICE_OK ... or VOICE_FLAGGED ... (a line still had a wrong word after every take).

How a line is made:
  1. The voice is made the way it was before the rebuild (Tommy, Dec 16): the line as written, with only the
     pronunciation list's respellings (scripts/pronounce.json on top of voicetest/pronunciations.json: NASA, IMAP,
     ESA and Tommy's other names), codes like B200 read out and plain numbers as words. Chatterbox's own voice,
     exaggeration 0.4, cfg 0.5, one sentence at a time with 0.25 s between, 0.22 s between lines, same seeds.
     Tommy's picked takes of NASA and IMAP (ShortsRender/golden) are put in place of the name as said.
  2. Chatterbox says it. Whisper writes down what it heard, with no hint of what to expect. The heard words are
     compared with the WRITTEN words of the line (NASA = nasa, 2027 = twenty twenty-seven). EVERY word counts:
     a word missing, added or heard as another word is wrong ("their"/"there" and our own respelling written
     down as heard count as right).
  3. Whisper maps close sounds back to a word it knows ("noza" -> NASA), so names with a pattern in
     pronounce.json "check" are also checked sound by sound: a wav2vec2 phoneme recognizer listens to the take
     and the sounds around the name must match (NASA: open first vowel as in nap or nah, never o; s, never z).
  4. A wrong word means a new take with another seed; a listed name that fails twice is tried with its next
     respelling from pronounce.json "alt". Up to 8 takes (10 for the outro). The outro must also end with
     falling pitch. An outro take that passes is kept in the cache and reused, checked again each run.
  5. Words in no dictionary go to work/pronounce_review.json and JOB_DIR/pronounce_review.json.
  A line still wrong after every take fails the run (VOICE_FLAGGED, exit 2): no short ships with it.
Holds the PC's one-at-a-time GPU lock (scripts/qwen_lock.py) for the whole run.
"""
import difflib, gc, json, os, re, subprocess, sys, time
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'scripts'))
import lexicon, new_names, tts_normalize  # noqa: E402

SR = 24000
LINE_GAP = 0.22        # silence between lines (as the voice was before the rebuild, Tommy Dec 16)
SENT_GAP = 0.25        # silence between sentences inside a line (same)
TAKES, OUTRO_TAKES = 8, 10
PHONE_MODEL = 'facebook/wav2vec2-lv-60-espeak-cv-ft'  # sound-by-sound recognizer (IPA), for names with a pattern
CACHE = os.environ.get('SV_CACHE') or os.path.join(os.path.expanduser('~'), 'ShortsRender', 'cache')
GOLDEN = os.environ.get('SV_GOLDEN') or os.path.join(os.path.expanduser('~'), 'ShortsRender', 'golden')  # picked name takes
EXAGGERATION, CFG_WEIGHT = 0.4, 0.5


# ------------------------------------------------------------------ text
def tokens(text, respell=False):
    """Spoken words of a text, lower case. respell=False (for comparing): numbers, dates and acronyms as words,
    names as written (NASA -> nasa). respell=True: what the voice is given (NASA -> nahsa)."""
    s = tts_normalize.normalize(text, respell=respell)
    s = re.sub(r"[-‐–—/]", ' ', s.lower())
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", s)


def proper_names(text):
    """Capitalized words that don't start a sentence and are no listed name: people and companies ('Ros Shinkle')."""
    out = set()
    for m in re.finditer(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-z]+)\b", text.strip()):
        w = m.group(1).lower()
        if not name_of(w): out.add(w)
    return out


def heard_tokens(heard):
    """Heard words as spoken words with times, read as one sentence, so context counts the same way it does for
    the script: 'Dec.' '8.' -> december eighth, not dec eight. Times come from the word each token belongs to."""
    per = [(x, s, e) for w, s, e in heard for x in tokens(w)]
    full = tokens(' '.join(w for w, _, _ in heard))
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [p[0] for p in per], full, autojunk=False).get_opcodes():
        if tag == 'equal':
            out += [(full[j1 + k], per[i1 + k][1], per[i1 + k][2]) for k in range(j2 - j1)]
        elif j2 > j1:
            if i2 > i1: s, e = per[i1][1], per[i2 - 1][2]
            elif per: s = e = per[i1 - 1][2] if i1 > 0 else per[0][1]
            else: s = e = None
            out += [(full[j], s, e) for j in range(j1, j2)]
    return out


def join_pieces(words):
    """Whisper words as (text, start, end). A piece with no space before it that starts with . , % or a hyphen belongs
    to the word before ('1' '.5' -> '1.5'; 'Lean' '-4' -> 'Lean-4'), or the checker would hear 'one five' for 'one
    point five', or 'minus four' for 'Lean 4'."""
    out = []
    for w in words:
        if out and w.word and not w.word[0].isspace() and w.word.strip()[:1] in '.,%-‐–':
            out[-1] = (out[-1][0] + w.word.strip(), out[-1][1], w.end)
        else: out.append((w.word.strip(), w.start, w.end))
    return out


def similar(a, b):
    """Whisper spelling a name it doesn't know another way (Issacman for Isaacman): same letters, nearly."""
    return len(a) >= 5 and len(b) >= 5 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.85


_VAR = None


def names():
    """Every name in pronounce.json, by its written words joined ('nasa', 'imap', 'maunakea'): the pronounce.json
    keys, the respellings to try in order, the respellings joined (what Whisper writes if it hears one literally),
    and the phoneme pattern the name must match, if it has one."""
    global _VAR
    if _VAR is None:
        D = tts_normalize.load_dict(); _VAR = {}
        for k, v in D['say'].items():
            wk = ''.join(tokens(k))
            if not wk: continue
            e = _VAR.setdefault(wk, {'keys': [], 'say': [], 'joined': set(), 'check': None, 'find': None})
            e['keys'].append(k)
            for x in [v] + list(D['alt'].get(k, [])):
                if x not in e['say']: e['say'].append(x)
                e['joined'].add(''.join(re.findall(r"[a-z0-9']+", x.lower())))
            e['check'] = e['check'] or D['check'].get(k)
            e['find'] = e['find'] or D.get('find', {}).get(k) or e['check']
        L = learned()
        for wk, e in _VAR.items():   # Dec 17: 'Hera' had one respelling, 'Hairuh', heard as 'Hyrule' in all 8 takes and
            more = []                # the run stopped. After the listed ones: the name as written, then its dictionary
            for k in e['keys']:      # sounds respelled (Heer-uh); a respelling that passed before goes first.
                if re.fullmatch(r'[A-Za-z]+', k) and not e['check']:   # Dec 17 (v17): a name with a sound pattern keeps to its list
                    for ph in sorted(lexicon.cmu().get(k.lower(), ())): more += respell_from_sounds(ph)
            if wk in L and (not e['check'] or L[wk] in e['say']): e['say'].insert(0, L[wk])   # (Xie had learned 'Zee')
            for x in more:
                if x not in e['say']: e['say'].append(x)
            e['say'] = list(dict.fromkeys(e['say']))
            for x in e['say']: e['joined'].add(''.join(re.findall(r"[a-z0-9']+", x.lower())))
    return _VAR


def name_of(w):
    """The pronounce.json name a spoken word is, possessive included (nasa's -> nasa), or None."""
    n = names()
    return w if w in n else (w[:-2] if w.endswith("'s") and w[:-2] in n else None)


def vj(w):
    k = name_of(w)
    if not k:   # a sound-based respelling written down as heard counts as right (Dec 17)
        b = w.removesuffix("'s"); j = {re.sub(r'[^a-z]', '', x.lower()) for x in AUTO.get(b, ())}
        return j | ({x + "'s" for x in j} if w.endswith("'s") else set())
    return names()[k]['joined'] | ({x + "'s" for x in names()[k]['joined']} if w.endswith("'s") else set())


def sound_key(w):
    """A name's consonants as they sound: 'Shinkle' and 'Schinkel', 'Ros' and 'Rose' give the same key."""
    w = re.sub(r"[^a-z]", '', w.lower().removesuffix("'s"))
    for a, b in (('igh', 'i'), ('sch', 'sh'), ('ph', 'f'), ('ck', 'k'), ('qu', 'kw'), ('q', 'k'), ('x', 'ks'), ('z', 's'), ('dg', 'j')):
        w = w.replace(a, b)
    w = re.sub(r'c(?=[eiy])', 's', w).replace('c', 'k')
    w = re.sub(r'^[aeiouy]+', 'a', w)        # a first vowel sound: any vowel letter ('Ikotas' heard 'Ecotas')
    w = re.sub(r'(?<=.)[aeiouyw]+', '', w)   # vowels after the first letter
    w = re.sub(r'(?<=[^s])h', '', w)          # silent h, but keep sh
    return re.sub(r'(.)\1+', r'\1', w)


def same_word(r, h):
    """Did the voice say word r, when Whisper wrote h? Exact, the same sounds (their / there), our respelling
    written down as heard, or, only for a name not in the CMU dictionary, a near spelling or the same sounds spelled
    another way (Dec 16: 'Ros Shinkle' was heard as 'Rose Schinkel' in all 8 takes and the short stopped)."""
    if r == h or lexicon.same_sound(r, h) or h in vj(r): return True
    n_ = name_of(r)
    if n_ and names()[n_].get('check') and not any(k.upper() in {c.upper() for c in tts_normalize.load_dict()['checked']} for k in names()[n_]['keys']):
        return True   # Dec 17 (v17): Xie written schee, schia, shea: its sounds are checked on the audio (phone_check), not the spelling
    if r == 'v' and h == 'version': return True   # Dec 17 (v16): 'V four point one' written 'version 4.1'
    if lexicon.in_cmu(r): return False
    if similar(r, h) or any(similar(v, h) for v in vj(r)): return True
    k = sound_key(r)
    if name_of(r) and not names()[name_of(r)].get('check'):   # Dec 17 (v16): DeepSeek written 'deepseq' in every take
        return len(k) >= 3 and k == sound_key(h) and difflib.SequenceMatcher(None, r, h).ratio() >= 0.7
    return not name_of(r) and len(k) >= 2 and k == sound_key(h) and difflib.SequenceMatcher(None, r, h).ratio() >= 0.6


_DIG = {w: str(i) for i, w in enumerate('zero one two three four five six seven eight nine'.split())} | {'oh': '0'}
_TEENS = 'ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split()
_TENS = {w: 10 * (i + 2) for i, w in enumerate('twenty thirty forty fifty sixty seventy eighty ninety'.split())}


def _num(ws):
    """A number from 0 to 99 said as words ('ten', 'twenty nine', 'oh five'), or None."""
    ws = list(ws)
    if len(ws) == 1:
        w = ws[0]
        return int(_DIG[w]) if w in _DIG else _TEENS.index(w) + 10 if w in _TEENS else _TENS.get(w)
    if len(ws) == 2 and ws[0] in _TENS and ws[1] in _DIG and ws[1] not in ('zero', 'oh'): return _TENS[ws[0]] + int(_DIG[ws[1]])
    if len(ws) == 2 and ws[0] == 'oh' and ws[1] in _DIG: return int(_DIG[ws[1]])
    return None


def same_span(r, h, proper=()):
    """Several words against several: only the same letters split another way (web page / webpage), or one
    listed or unknown name that Whisper wrote as two words. Never a long stretch that is merely similar."""
    j, hj = ''.join(r), ''.join(h)
    if j == hj or hj in vj(j): return True
    if len(r) == 1 and r[0].removesuffix("'s") in AUTO and any(similar(v, hj) for v in vj(r[0])): return True   # 'heer uh'
    if name_of(j) or (len(r) == 1 and not lexicon.in_cmu(r[0])):
        return similar(j, hj) or any(similar(v, hj) for v in vj(j))
    if len(r) == len(h) >= 2 and all(len(x) == 1 for x in h) and [w[0] for w in r] == list(h): return True   # Dec 17 (v22): 'Eastern Standard Time' written EST
    if h and h[0] == 'point' and 1 < len(h) <= 3 and _num(r) is not None and all(x in _DIG for x in h[1:]) \
            and int(''.join(_DIG[x] for x in h[1:])) == _num(r):   # Dec 17 (v22): 'at one ten' written '1.10'
        return True
    if proper and len(r) == len(h) and all(w in proper for w in r):   # a person's name: 'Ros Shinkle' heard 'Rose Schinkel'
        return all(same_word(a, b) or (sound_key(a) == sound_key(b) and len(sound_key(a)) >= 2 and
                                        difflib.SequenceMatcher(None, a, b).ratio() >= 0.6) for a, b in zip(r, h))
    return False


WHERE = {}


NUMWORDS = set('zero oh one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen '
               'eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion'.split())


def rs_money(ref): return any(w in ('dollar', 'dollars', 'cent', 'cents') for w in ref)


def compare(ref, hyp, proper=()):
    """Every word counts. ref: written words; hyp: heard words, plain or (word, start, end). Returns
    (match 0-1, words said wrong or missing or added, {word: heard right}, {ref index: (start, end)}).
    proper: the text's capitalized names (not first words), which may sound alike and be spelled another way."""
    hyp = [x if isinstance(x, tuple) else (x, None, None) for x in hyp]
    if not any(ref[i] == 'to' and ref[i - 1] in NUMWORDS and ref[i + 1] in NUMWORDS for i in range(1, len(ref) - 1)):
        # Dec 17 (v16): Whisper wrote '1214' as '1200-14', read back as 'to'; a 'to' between numbers the line never has
        hyp = [x for i, x in enumerate(hyp) if not (x[0] == 'to' and 0 < i < len(hyp) - 1 and hyp[i - 1][0] in NUMWORDS and hyp[i + 1][0] in NUMWORDS)]
    if not rs_money(ref):
        # Dec 17 (v43): Whisper wrote '321 billion' as '$321 billion' in all 8 takes, read back as an added 'dollars'
        # after the number; the voice never says a money word the line doesn't have
        hyp = [x for i, x in enumerate(hyp) if not (x[0] in ('dollar', 'dollars') and i > 0 and hyp[i - 1][0] in NUMWORDS)]
    WHERE.clear(); rs = set(ref); joined = []; i = 0
    while i < len(hyp):  # Whisper joins or splits compounds ("web page" / "webpage")
        if i + 1 < len(hyp) and hyp[i][0] + hyp[i + 1][0] in rs and hyp[i][0] not in rs:
            joined.append((hyp[i][0] + hyp[i + 1][0], hyp[i][1], hyp[i + 1][2])); i += 2
        else: joined.append(hyp[i]); i += 1
    hw = [x[0] for x in joined]
    sm = difflib.SequenceMatcher(None, ref, hw, autojunk=False)
    wrong, ok, spans = [], {}, {}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        r, h = ref[i1:i2], hw[j1:j2]
        if tag == 'equal' or (tag == 'replace' and len(r) == len(h) and all(same_word(a, b) for a, b in zip(r, h))):
            for o in range(i2 - i1): ok[ref[i1 + o]] = True; spans[i1 + o] = joined[j1 + o][1:]
            continue
        if tag == 'replace' and same_span(r, h, proper):
            for o in range(i2 - i1): ok[ref[i1 + o]] = True; spans[i1 + o] = (joined[j1][1], joined[j2 - 1][2])
            continue
        for w in r: ok[w] = False
        wrong.append(f"{' '.join(r) or '-'} -> {' '.join(h) or '-'}")
        if j2 > j1: WHERE[wrong[-1]] = (joined[j1][1], joined[j2 - 1][2])   # when the heard words were said
    return sm.ratio(), wrong, ok, spans


STRIP = re.compile(r'[ˈˌ\s|]')


def locate(phones, wk, s, e, pad=0.4):
    """Where name wk really sits in a take, from its sounds: Whisper's word times can be off by a whole short word,
    so the name is found in the phonemes near Whisper's span with the loose 'find' pattern. Every start point is
    tried, so a sound from the word before or after never hides it. Prefers a match that also passes the strict
    'check', then the longest, then the one nearest Whisper's span. phones: [(phone, start, end)].
    Returns (start, end, sounds, passes) or None. start/end run from the gap before the name to the gap after it."""
    n = names()[wk]; find, chk = n.get('find') or n.get('check'), n.get('check')
    if not find: return None
    win = [(STRIP.sub('', p), a, b) for p, a, b in phones if s - pad <= a <= e + pad]
    win = [x for x in win if x[0]]
    chars, owner = '', []
    for i, (p, _, _) in enumerate(win): chars += p; owner += [i] * len(p)
    best = None
    for st in range(len(chars)):
        m = re.compile(find).match(chars, st)
        if not m or m.end() == st: continue
        i0, i1 = owner[st], owner[m.end() - 1]
        got = ''.join(p for p, _, _ in win[i0:i1 + 1])
        ok = bool(chk and re.search(chk, got))
        mid = (win[i0][1] + win[i1][2]) / 2
        key = (ok, m.end() - st, -abs(mid - (s + e) / 2))
        if best is None or key > best[0]: best = (key, i0, i1, got, ok)
    if not best: return None
    _, i0, i1, got, ok = best
    # start a little before its first sound; end where the next word starts (up to 0.3 s), so the last vowel
    # dies away fully and nothing is clipped
    a = max(win[i0][1] - 0.06, (win[i0 - 1][2] + 0.02) if i0 else 0.0)
    b = min(win[i1][2] + 0.30, (win[i1 + 1][1] - 0.01) if i1 + 1 < len(win) else 1e9)
    return a, b, got, ok


def phone_check(ref, spans, phones):
    """Names with a phoneme pattern in pronounce.json: the sounds of the name, found where it really sits in the
    take, must match it (NASA with the vowel of nap or nah, never noza). A leading or trailing sound from the next
    word doesn't matter. phones: [(phone, start, end)]. Returns wrong words."""
    bad = []
    for i, r in enumerate(ref):
        k = name_of(r); pat = names()[k].get('check') if k else None
        if not pat or i not in spans or spans[i][0] is None: continue
        s, e = spans[i]
        loc = locate(phones, k, s, e)
        if loc and loc[3]: continue
        got = loc[2] if loc else STRIP.sub('', ''.join(p for p, a, _ in phones if s - 0.12 <= a <= e + 0.12))
        bad.append(f'{r} sounded like /{got}/')
    return bad


# Dec 17: Whisper guesses a word from what it expects ('Jack Hills' written 'Jack Hiltz', a surname). For one word heard
# as another, the sounds decide: the take's phonemes where the heard word sits are compared with the dictionary sounds
# of the written word and of the heard word; the written word must be the clearly nearer one.
ARPA_IPA = {'B': 'b', 'CH': 'ʧ', 'D': 'd', 'DH': 'ð', 'F': 'f', 'G': 'g', 'HH': 'h', 'JH': 'ʤ', 'K': 'k', 'L': 'l', 'M': 'm',
            'N': 'n', 'NG': 'ŋ', 'P': 'p', 'R': 'ɹ', 'S': 's', 'SH': 'ʃ', 'T': 't', 'TH': 'θ', 'V': 'v', 'W': 'w', 'Y': 'j',
            'Z': 'z', 'ZH': 'ʒ'}
IPA_V = set('aeiouæɑɒɔəɚɛɜɝɪɨʉʊʌɐᵻøœɵyɤɯ')
IPA_ALIKE = [set('tdɾʔ'), set('sz'), set('θð'), set('ɹɚɝ'), set('ʃʒ'), set('ʧʤ'), set('mnŋ'), set('pb'), set('kg'), set('fv')]


def sound_units(ipa):
    """IPA sounds as units: every vowel run is one 'V', consonants as they are (tʃ, dʒ, ɡ, ɫ folded)."""
    ipa = STRIP.sub('', ipa).replace('tʃ', 'ʧ').replace('dʒ', 'ʤ').replace('ɡ', 'g').replace('ɫ', 'l').replace('ː', '').replace('r', 'ɹ')
    out = []
    for c in ipa:
        if c in IPA_V:
            if not out or out[-1] != 'V': out.append('V')
        elif c.isalpha() or c in 'ʧʤŋθðʃʒɹɾʔ': out.append(c)
    return out


def arpa_units(ph):
    out = []
    for x in ph.split():
        if x == 'ER':
            if not out or out[-1] != 'V': out.append('V')
            out.append('ɹ'); continue
        u = ARPA_IPA.get(x, 'V')
        if u == 'V' and out and out[-1] == 'V': continue
        out.append(u)
    return out


def sound_dist(a, b):
    """Edit distance between two lists of sound units; alike consonants (t/d, s/z) cost half."""
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            x, y = a[i - 1], b[j - 1]
            sub = 0 if x == y else 0.5 if any(x in g and y in g for g in IPA_ALIKE) else 1
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + sub)
    return d[-1]


def word_sounds_ok(ref_w, heard_w, got):
    """True when the sounds heard (IPA) are clearly the written word's and not the word Whisper wrote."""
    c = lexicon.cmu(); rs = c.get(ref_w); hs = c.get(heard_w)
    if not rs or not got: return False
    g = sound_units(got)
    if len(g) < 2: return False
    # Whisper's word times can be off by a short word: the written word's sounds are looked for anywhere in the span,
    # and the heard word is held against that same stretch of sounds
    dr, win = 9e9, None
    for p in rs:
        u = arpa_units(p)
        for i in range(len(g)):
            for j in range(i + max(2, len(u)), min(len(g), i + len(u) + 2) + 1):   # never fewer sounds than the word has
                d = sound_dist(u, g[i:j])
                if d < dr: dr, win = d, g[i:j]
    n = min(len(arpa_units(p)) for p in rs)
    if not hs: return dr <= 0.5                                       # nothing to compare with: alike sounds only
    return dr <= max(0.5, 0.25 * n) and min(sound_dist(arpa_units(p), win) for p in hs) >= dr + 1


def respelled(text, fails):
    """The line with the next respelling for each listed name that keeps failing (two failed takes each)."""
    for wk, n in fails.items():
        e = names().get(wk)
        if not e or len(e['say']) < 2: continue
        v = e['say'][(n // 2) % len(e['say'])]
        for k in sorted(e['keys'], key=len, reverse=True):
            text = re.sub(r'(?<![\w-])' + re.escape(k) + r"(?=(?:'s|s)?(?![\w]|-(?!\d)))", v, text)
    return text



# Dec 17: a name the voice keeps reading its own way is respelled from its dictionary sounds (Hera, said as
# 'Hyrule' in all 8 takes, stopped Tommy's own run). Each respelling gets two takes; one that passes is kept in
# the cache and used first next time, so the run carries on by itself.
LEARNED = os.path.join(CACHE, 'learned_respellings.json')
AUTO = {}   # spoken word -> respellings to try, in order
ARPA_V = {'AA': 'ah', 'AE': 'a', 'AH': 'uh', 'AO': 'aw', 'AW': 'ow', 'AY': 'eye', 'EH': 'eh', 'ER': 'er', 'EY': 'ay',
          'IH': 'ih', 'IY': 'ee', 'OW': 'oh', 'OY': 'oy', 'UH': 'uu', 'UW': 'oo'}
ARPA_R = {'IH': 'eer', 'IY': 'eer', 'EH': 'air', 'EY': 'air', 'AE': 'air', 'AA': 'ar', 'AO': 'or', 'OW': 'or',
          'UH': 'oor', 'UW': 'oor', 'AH': 'ur', 'AY': 'ire', 'AW': 'our'}
ARPA_C = {'CH': 'ch', 'DH': 'th', 'HH': 'h', 'JH': 'j', 'NG': 'ng', 'SH': 'sh', 'TH': 'th', 'ZH': 'zh', 'Y': 'y'}


def respell_from_sounds(ph):
    """'HH IH R AH' -> ['Heer-uh', 'Heeruh', 'Heera']: one syllable per vowel, said the plain English way."""
    p, units, i = ph.split(), [], 0
    while i < len(p):
        x = p[i]
        if x in ARPA_V:
            if x in ARPA_R and i + 1 < len(p) and p[i + 1] == 'R': units.append(('V', ARPA_R[x])); i += 2; continue
            units.append(('V', ARPA_V[x]))
        else: units.append(('C', ARPA_C.get(x, x.lower())))
        i += 1
    vi = [k for k, u in enumerate(units) if u[0] == 'V']
    if not vi: return []
    cuts = [0] + [max(a + 1, b - 1) if b - a > 1 else b for a, b in zip(vi, vi[1:])] + [len(units)]
    syl = [re.sub(r'(?<=[b-df-hj-np-tv-z])eye', 'y', ''.join(u[1] for u in units[a:b])) for a, b in zip(cuts, cuts[1:])]
    out = ['-'.join(syl).capitalize(), ''.join(syl).capitalize()]
    if syl[-1].endswith('uh') and len(syl) > 1: out.append((''.join(syl)[:-2] + 'a').capitalize())
    return list(dict.fromkeys(out))


def learned():
    try: return json.load(open(LEARNED, encoding='utf-8'))
    except Exception: return {}


def auto_key(w, text):
    """The word to respell when it keeps failing: a capitalized name in the line that the dictionary knows the
    sounds of and that has no entry of ours. Small words and missing words are left as they are."""
    w = w.removesuffix("'s")
    if name_of(w) or len(w) < 3 or not w.isalpha() or not re.search(r'(?<![\w-])' + w.capitalize() + r"(?![\w-])", text):
        return None
    if w not in AUTO:
        alts = [learned()[w]] if w in learned() else []
        for ph in sorted(lexicon.cmu().get(w, ())): alts += respell_from_sounds(ph)
        # Dec 17: a kept respelling that fails ('Hihlz' for Hills) gives way to the word as written
        AUTO[w] = list(dict.fromkeys(alts + [w.capitalize()])) if alts else []
    return w if AUTO[w] else None


def auto_respelled(text, fails):
    """The line with the next sound-based respelling for each name that keeps failing (two failed takes each)."""
    for w, n in fails.items():
        if w not in AUTO or n < 2: continue
        v = AUTO[w][(n // 2 - 1) % len(AUTO[w])]
        text = re.sub(r'(?<![\w-])' + w.capitalize() + r"(?=(?:'s)?(?![\w-]))", v, text)
    return text



# ------------------------------------------------------------------ what the voice is given (as before the rebuild)
# Tommy, Dec 16: the voice goes back to how it was made before the rebuild (light changes only: numbers and codes
# as words, the pronunciation list's respellings, nothing else), with his picked name takes and the word check kept.
VOICE_DIR = os.environ.get('SV_VOICE_DIR') or os.path.join(os.path.expanduser('~'), 'ShortsRender', 'voicetest')
DIG = 'zero one two three four five six seven eight nine'.split()
SYM = {'+': 'plus', '-': 'minus', '−': 'minus', '.': 'point'}
ABBR = re.compile(r"(?:\b(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|Dr|Mr|Mrs|Ms|St|No|vs|Inc|Corp|Ltd|Jr|Sr|Mt|Ft|approx)|\b[A-Z]|\b[a-z])\.$")
_CL = None
MONTH = dict(zip('Jan Feb Mar Apr Jun Jul Aug Sep Oct Nov Dec'.split(), 'January February March April June July August September '
                 'October November December'.split()))
UNIT = {'km': 'kilometers', 'mi': 'miles', 'kg': 'kilograms', 'lb': 'pounds', 'lbs': 'pounds', 'mph': 'miles per hour',
        'km/h': 'kilometers per hour', 'kph': 'kilometers per hour', 'cm': 'centimeters', 'mm': 'millimeters'}


def classic_table():
    """The pronunciation list the voice used before (voicetest/pronunciations.json) with SciVigil's own list on top
    (Tommy's names: NASA, IMAP, ESA, JAXA, LIGO, Nvidia and the rest win)."""
    global _CL
    if _CL is None:
        q = {}
        try: q = json.load(open(os.path.join(VOICE_DIR, 'pronunciations.json'), encoding='utf-8'))
        except Exception: pass
        D = tts_normalize.load_dict()
        say = {k: v for k, v in (q.get('say') or {}).items() if not k.startswith('_')}; say.update(D['say'])
        multi = sorted((k for k in say if ' ' in k), key=len, reverse=True)
        rx = re.compile(r'(?<![\w-])(' + '|'.join(re.escape(k) for k in multi) + r")(?![\w])") if multi else None
        _CL = {'say': say, 'spell': set(q.get('spell') or []) | set(D.get('spell') or []), 'rx': rx}
    return _CL


def _code_spoken(tok):
    """'J0440+2325' -> 'J zero four four zero plus two three two five'."""
    parts = re.findall(r'[A-Za-z]+|\d+|[+\-−.]', tok); out = []
    for i, p in enumerate(parts):
        prev = parts[i - 2] if i > 1 and parts[i - 1] in '-‐–' else (parts[i - 1] if i else '')   # X-37B
        nxt = parts[i + 1] if i + 1 < len(parts) else ''
        if p.isdigit() and prev.isalpha() and len(p) <= 4 and p[0] != '0':   # B200, H100, CASP17, Flash-1214: as a number, as checked
            from num2words import num2words
            out.append(num2words(int(p)).replace('-', ' ').replace(' and ', ' '))
        elif p.isdigit(): out.append(' '.join(DIG[int(c)] for c in p))
        elif p in '-‐–' and (prev.isalpha() or nxt.isalpha()): continue       # GPT-5, V4.1-Flash: a joiner, not minus
        elif p.isalpha() and p in classic_table()['say']: out.append(classic_table()['say'][p])   # DeepSeek-V4: 'Deep Seek'
        elif p in SYM: out.append(SYM[p])
        else: out.append(' '.join(p.upper()) if (p.isupper() or len(p) <= 3) else p)
    return ' '.join(x for x in out if x)


YEAR_BEFORE = set('in since by from until till before after of year around circa'.split())


def _num_spoken(core, before=''):
    from num2words import num2words
    n = core.replace(',', '')
    try:   # a year as the check reads it (Dec 17, v16: '1214' was said 'twelve fourteen', checked as a number)
        if ',' not in core and (re.fullmatch(r'19[5-9]\d|20[0-5]\d', n) or
                                (re.fullmatch(r'(1[1-9]|20)\d\d', n) and before.lower() in YEAR_BEFORE)): return num2words(int(n), to='year')
        if re.fullmatch(r'\d+(\.\d+)?', n): return num2words(float(n) if '.' in n else int(n)).replace(',', '').replace(' and ', ' ')
    except Exception: pass
    return None


def classic_spoken(line):
    """What the voice is given for a line, the way it was before the rebuild: each word as written, except
    respellings from the list, codes like J0440+2325 or B200 read out, and plain numbers as words."""
    T = classic_table(); say, spell = T['say'], T['spell']
    line = tts_normalize.consonant_code(tts_normalize.fold(line))   # Dec 17 (v18): Mandë, deca-ctx
    # Dec 17: words in brackets were left out in 7 of 8 takes ('16.7 miles (27 kilometers) from'); commas instead
    line = re.sub(r'\s*\(([^()]+)\)\s*([.,;:!?]?)', lambda m: ', ' + m.group(1) + (m.group(2) if m.group(2) in '.!?' and m.group(2) else ', '), line).replace(', ,', ',').strip()
    # Dec 17 (v29): 'US$20,000' was said 'U S twenty zero zero zero' in 8 takes; money is said as the check hears it
    line = re.sub(r'(US\$|[$€£¥₹])\s?(\d(?:[\d,]*\d)?(?:\.\d+)?)(?:\s?(trillion|billion|million|thousand|bn|mn|tn|[KkMmBbT])\b)?',
                  tts_normalize.money, line)
    line = re.sub(r'(?<![\w:.])\d{1,2}:\d{1,2}(?![\w:])', lambda m: tts_normalize.normalize(m.group(0)), line)   # Dec 17 (v22): '1:10' was said 'one thousand ten'; times and ratios as checked
    line = re.sub(r'\b([A-Z]{2,})/(\d+)\b', r'\1-\2', line)            # Dec 17: HTTP/2 said 'H T T P two', TCP/IP 'TCP IP', never 'or'
    line = re.sub(r'\b([A-Z]{2,})/([A-Z]{2,})\b', r'\1 \2', line)
    line = re.sub(r'(?<![\w.+-])(\d[\d,]*(?:\.\d+)?)[-–](\d[\d,]*(?:\.\d+)?)(?![\w+-]|\.\d)', r'\1 to \2', line)   # 20-30: 'twenty to thirty', as checked
    line = re.sub(r'(?<![\w.-])(\d[\d,]*(?:\.\d+)?)-(?=[a-z]{2,})', r'\1 ', line)   # Dec 17: '60-dimensional' was read as a code, 'six zero minus'
    line = re.sub(r'(?<![A-Za-z]-)\b(\d+(?:\.\d+)?)([KMBT])\b(?![\w-])', tts_normalize.mag_letter, line)   # Dec 17 (v16): 8B, 1M, 384K as checked
    if T['rx']: line = T['rx'].sub(lambda m: say[m.group(1)], line)
    # the two things the voice used to read wrong on its own: month short forms (Dec. as 'deck') and unit letters
    line = re.sub(r'\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\.(?=\s+\d)', lambda m: MONTH[m.group(1)[:3]], line)
    def day(m):  # December 8 -> December eighth
        from num2words import num2words
        return m.group(1) + ' ' + num2words(int(m.group(2)), to='ordinal') + (m.group(3) or '')
    line = re.sub(r'\b(January|February|March|April|May|June|July|August|September|October|November|December) (\d{1,2})(?:st|nd|rd|th)?\b(?!\.\d|,\d{3})(,? \d{4})?',
                  day, line)
    line = re.sub(r'(?<=\d)\s?(km|mi|kg|lb|lbs|mph|km/h|kph|cm|mm)\b(?![\w/])', lambda m: ' ' + UNIT[m.group(1)], line)
    line = re.sub(r'\b(million|billion|thousand|trillion|hundred)\s(km|mi|kg|lb|lbs|mph|cm|mm)\b', lambda m: m.group(1) + ' ' + UNIT[m.group(2)], line)
    out = []
    for w in line.split():
        pre, core, post = re.match(r'^(\W*)(.*?)(\W*)$', w).groups()
        base = re.sub(r"['’]s$", '', core)
        if re.fullmatch(r'[A-Z]{4,}', base) and core not in say and base not in say and base not in spell and not name_of(base.lower()) \
                and lexicon.in_cmu(base.lower()):   # Dec 17 (v23): ALLOW, DENY, UNKNOWN (a program's answers) were spelled out
            out.append(pre + core.lower() + post); continue
        if core in say: out.append(pre + say[core] + post); continue
        if base != core and base in say: out.append(pre + say[base] + "'s" + post); continue
        if (re.search(r'\d', core) and re.search(r'[A-Za-z+]', core) and not re.fullmatch(r'\d+(?:st|nd|rd|th|s)', core)) \
                or (re.fullmatch(r'[A-Z]{2,5}', base) and base in spell):
            out.append(pre + _code_spoken(base) + ("'s" if base != core else '') + post); continue
        mx = re.fullmatch(r'([A-Z]?[a-z]+)([A-Z]{3,})(s?)', base)   # Dec 17 (v28): 'frEGGs' is said 'freggs'
        if mx and len(mx.group(1)) >= 2 and mx.group(2)[0] in 'AEIOU' and base not in say and lexicon.in_cmu(mx.group(2).lower()):
            out.append(pre + core.lower() + post); continue
        if re.fullmatch(r'[A-Z]?[a-z]+[A-Z]{2,}', base):   # Dec 17: 'WiscSIMS' was read letter by letter: each part as the check hears it
            parts = re.fullmatch(r'([A-Z]?[a-z]+)([A-Z]{2,})', base).groups()
            up = parts[1]
            up = ' '.join(up) if (up in spell or len(up) <= 3 or not set('AEIOUY') & set(up) or tts_normalize.hard_cluster(up)) else up.capitalize()
            out.append(pre + parts[0] + ' ' + up + ("'s" if base != core else '') + post); continue
        if core and re.fullmatch(r'[\d,]+(\.\d+)?', core):
            n = _num_spoken(core, re.sub(r'\W', '', out[-1]) if out and not re.search(r'[,;:.]$', out[-1]) else '')
            if n: out.append(pre + n + post); continue
        out.append(w)
    return ' '.join(out)


def sentences(spoken):
    """Sentences said one at a time (as before), but never split after Dec., Dr., U.S. or an initial."""
    out, cur = [], []
    for w in spoken.split():
        cur.append(w)
        if re.search(r'[.!?]["\')\]]*$', w) and not ABBR.search(w): out.append(' '.join(cur)); cur = []
    if cur: out.append(' '.join(cur))
    return [x for x in out if x.strip()]

# ------------------------------------------------------------------ audio
def trim(a, thr=0.01):
    """Cut silence at both ends, as before the rebuild (20 ms kept before the first sound, 100 ms after the last)."""
    idx = np.where(np.abs(a) > thr)[0]
    return a[max(0, idx[0] - 480): idx[-1] + 2400] if len(idx) else a


def trim_db(a, floor_db=-42):
    """Cut silence at both ends (keeps 30 ms before the first sound and 150 ms after the last)."""
    fr = int(SR * 0.01); n = len(a) // fr
    if n < 3: return a
    rms = np.sqrt((a[:n * fr].reshape(n, fr) ** 2).mean(1) + 1e-12)
    on = np.flatnonzero(20 * np.log10(rms / (rms.max() + 1e-9)) > floor_db)
    if not len(on): return a
    return a[max(0, on[0] * fr - int(SR * 0.03)):min(len(a), (on[-1] + 1) * fr + int(SR * 0.15))]


def squeeze(a, floor_db=-42, over=0.5, keep=0.35):
    """Dec 17 (v52): a take held 0.7 s of quiet mid sentence and the short was thrown out. Any quiet stretch inside a take
    longer than 0.5 s (under -42 dB, as the review measures it) is cut down to 0.35 s."""
    fr = int(SR * 0.01); n = len(a) // fr
    if n < 10: return a
    rms = np.sqrt((a[:n * fr].reshape(n, fr) ** 2).mean(1) + 1e-12)
    quiet = 20 * np.log10(rms / (rms.max() + 1e-9)) <= floor_db
    out, i, last = [], 0, 0
    while i < n:
        if not quiet[i]: i += 1; continue
        j = i
        while j < n and quiet[j]: j += 1
        if i > 0 and j < n and (j - i) * fr > over * SR:   # inside the take, not at its ends
            cut0 = i * fr + int(keep * SR / 2); cut1 = j * fr - int(keep * SR / 2)
            out.append(a[last:cut0]); last = cut1
        i = j
    out.append(a[last:])
    return np.concatenate(out) if len(out) > 1 else a


def pitch_falls(a):
    """True when the voice's pitch is lower at the end than in the middle: a statement, not a question."""
    fr, hop = int(SR * 0.04), int(SR * 0.01); lo, hi = int(SR / 350), int(SR / 70); f0 = []
    for i in range(0, len(a) - fr, hop):
        x = a[i:i + fr] - a[i:i + fr].mean()
        if np.sqrt((x * x).mean()) < 0.02: continue
        ac = np.correlate(x, x, 'full')[fr - 1:]
        if ac[0] <= 0: continue
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] / ac[0] > 0.45: f0.append(SR / k)
    if len(f0) < 12: return True
    n = len(f0)
    return np.median(f0[-max(3, n // 5):]) <= np.median(f0[n // 4:3 * n // 4]) * 0.97


def word_times(line, heard, take_len):
    """Start and end of every written word of the line, from Whisper's heard words [(text, start, end)]."""
    owner, ref = [], []
    for i, w in enumerate(line.split()):
        for t in tokens(w): owner.append(i); ref.append(t)
    hyp = []
    for w, s, e in heard:
        ts = tokens(w) or [w.lower()]
        for k, t in enumerate(ts): hyp.append((t, s + (e - s) * k / len(ts), s + (e - s) * (k + 1) / len(ts)))
    tm = {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ref, [h[0] for h in hyp], autojunk=False).get_opcodes():
        if j2 <= j1: continue
        for o in range(i2 - i1):
            s, e = hyp[j1 + min(o * (j2 - j1) // max(1, i2 - i1), j2 - j1 - 1)][1:]
            k = owner[i1 + o]; tm[k] = (min(tm[k][0], s), max(tm[k][1], e)) if k in tm else (s, e)
    words, out = line.split(), []
    for i in range(len(words)):
        if i in tm: out.append(tm[i]); continue
        prev = out[-1][1] if out else 0.0
        nxt = next((tm[j][0] for j in range(i + 1, len(words)) if j in tm), take_len)
        out.append((prev, prev + max(0.05, (nxt - prev) / 2)))
    return [[w, round(s, 3), round(e, 3)] for w, (s, e) in zip(words, out)]


# ------------------------------------------------------------------ GPU
def free_gb(torch):
    return torch.cuda.mem_get_info()[0] / 2 ** 30


def make_room(torch, need):
    """Stop the writer model and unload Ollama models (both come back when next needed) when the GPU is short of memory."""
    if free_gb(torch) >= need: return
    try:  # qwen4_fast keeps its model on the GPU: stop it for now, the next write or the end of the job starts it again
        import gpu_room
        gpu_room.free(need + 1, os.environ.get('SV_JOB', 'voice'))
    except Exception as e: print('could not stop the writer model:', e, flush=True)
    if free_gb(torch) >= need: return
    try:
        for row in subprocess.run(['ollama', 'ps'], capture_output=True, text=True, timeout=20).stdout.splitlines()[1:]:
            if row.split(): subprocess.run(['ollama', 'stop', row.split()[0]], timeout=60)
    except Exception as e: print('could not stop Ollama models:', e, flush=True)
    for _ in range(15):
        if free_gb(torch) >= need: return
        time.sleep(1)


def main(job):
    import qwen_lock
    who = os.environ.get('SV_JOB', 'shorts-voice')
    if not qwen_lock.acquire(who, wait=float(os.environ.get('SV_LOCK_WAIT', 3 * 3600)), hold=2 * 3600, pid=os.getpid()):
        raise SystemExit('VOICE_FAILED GPU lock busy')
    try: return run(job)
    finally: qwen_lock.release(who)


class Phones:
    """wav2vec2 phoneme recognizer (CTC, IPA symbols): what sounds are in the audio, each with its time.
    It only listens; it writes nothing. Used for the names that have a pattern in pronounce.json 'check'."""
    def __init__(self, torch):
        from transformers import Wav2Vec2ForCTC
        from huggingface_hub import hf_hub_download
        self.torch = torch
        self.model = Wav2Vec2ForCTC.from_pretrained(PHONE_MODEL).to('cuda').eval()
        vocab = json.load(open(hf_hub_download(PHONE_MODEL, 'vocab.json'), encoding='utf-8'))
        self.id2 = {v: k for k, v in vocab.items()}
        self.skip = {k for k in vocab if k.startswith('<') or k in ('|', ' ')}

    def __call__(self, a16):
        x = (a16 - a16.mean()) / np.sqrt(a16.var() + 1e-7)
        with self.torch.inference_mode():
            ids = self.model(self.torch.from_numpy(x.astype(np.float32))[None].to('cuda')).logits[0].argmax(-1).cpu().numpy()
        out, prev = [], -1
        for i, t in enumerate(ids):  # one frame = 20 ms; each sound with the time it starts and ends
            if t == prev and out and out[-1][3] == int(t): out[-1][2] = (i + 1) * 0.02
            elif self.id2.get(int(t), '<pad>') not in self.skip: out.append([self.id2[int(t)], i * 0.02, (i + 1) * 0.02, int(t)])
            prev = t
        return [(p, a, b) for p, a, b, _ in out]


def run(job):
    import hashlib, soundfile as sf, torch
    from chatterbox.tts import ChatterboxTTS
    from faster_whisper import WhisperModel
    sc = json.load(open(os.path.join(job, 'script.json'), encoding='utf-8'))
    make_room(torch, 8.0)
    tts = ChatterboxTTS.from_pretrained(device='cuda')
    stt = WhisperModel('large-v3', device='cuda', compute_type='int8_float16')
    lines = sc['lines']; outro_i = len(lines) - 1 if sc.get('outro_say') else -1
    need_phones = any(name_of(t) and names()[name_of(t)].get('check') for ln in lines for t in tokens(ln))
    phones = Phones(torch) if need_phones else None  # a missing recognizer stops the run: no unchecked names ship
    ref_voice = os.environ.get('SV_VOICE_REF') or sc.get('voice_ref')  # default: Chatterbox's own voice
    kw = {'audio_prompt_path': ref_voice} if ref_voice else {}

    def say(text, seed, exag):
        torch.manual_seed(seed)
        for _ in range(3):
            try:
                with torch.inference_mode():
                    w = tts.generate(text, exaggeration=exag, cfg_weight=CFG_WEIGHT, **kw)
                # Dec 17 (v31): a faint click after 'milliseconds.' kept 0.4 s of quiet in the take (0.7 s of silence in the
                # short); the take's ends are also cut where its loudness falls under -42 dB, as the review measures it
                return squeeze(trim_db(trim(w.squeeze().float().cpu().numpy().astype(np.float32))))
            except torch.cuda.OutOfMemoryError:
                gc.collect(); torch.cuda.empty_cache(); make_room(torch, 3.0)
        raise SystemExit('VOICE_FAILED out of GPU memory')

    def to16(a): return np.interp(np.arange(0, len(a), SR / 16000), np.arange(len(a)), a).astype(np.float32)

    def hear(a16):
        segs, _ = stt.transcribe(a16, language='en', beam_size=5, word_timestamps=True,
                                 condition_on_previous_text=False)  # no prompt: the ear must not be told what to expect
        return join_pieces(w for s in segs for w in s.words)

    def check(text, a, is_outro):
        """All checks on one take: every word by Whisper, listed names by their sounds, outro by its pitch."""
        a16 = to16(a); heard = hear(a16)
        hyp = heard_tokens(heard)
        match, bad, ok, spans = compare(tokens(text), hyp, proper_names(text))
        if phones:
            ph = phones(a16)
            pb = phone_check(tokens(text), spans, ph)
            for i, r in enumerate(tokens(text)):  # the name's real place from its sounds, for the golden take splice
                k = name_of(r)
                if k and r == k and i in spans and spans[i][0] is not None and names()[k].get('check'):
                    loc = locate(ph, k, *spans[i])
                    spans[i] = (loc[0], loc[1]) if loc else (None, None)
            for x in pb: ok[x.split()[0]] = False  # 'nasa sounded like /...'
            bad = bad + pb
        bad = [b for b in bad if not short_in_ok(b, tokens(text), hyp, a16) and not one_word_ok(b, a16, tokens(text))]
        falls = pitch_falls(a) if is_outro else True
        return heard, match, bad, ok, falls, spans

    ear2 = {}

    def short_in_ok(b, ref, hyp, a16):
        """Dec 17: 'Gemini in Antigravity' was written 'Gemini and Antigravity' in every take, whatever the name's
        respelling. Whisper guesses short joining words from meaning, so for 'in' heard as 'and' or 'an' the sounds
        decide: an i-like vowel then n, with no ae vowel and no d, is 'in'."""
        if ' -> ' not in b: return False   # Dec 17 (v17): a sound check result ('xie sounded like /.../') is not a word pair
        r, h = (x.split() for x in b.split(' -> ', 1))
        if r != ['in'] or h not in (['and'], ['an']): return False
        t0, t1 = WHERE.get(b, (None, None))
        if t0 is None: return False
        if 'p' not in ear2: ear2['p'] = phones or Phones(torch)
        got = ''.join(STRIP.sub('', p) for p, s0, _ in ear2['p'](a16) if t0 - 0.03 <= s0 < t1 + 0.01)
        ok_ = bool(re.search(r'[ɪiɨ]ː?n', got)) and not re.search(r'[æɛa]n?d', got)   # 'models in' keeps its d
        print(f'line check: "in" heard as "{h[0]}": sounds /{got}/ ' + ('say in' if ok_ else 'do not say in'), flush=True)
        return ok_

    def one_word_ok(b, a16, ref=()):
        """One dictionary word written as another (hills -> hiltz, subduction -> seduction): the sounds decide."""
        if ' -> ' not in b: return False
        r, h = (x.split() for x in b.split(' -> ', 1))
        if len(r) == 1 and len(h) == 1 and r[0].endswith("'s") and h[0] == r[0][:-2] and any(   # Dec 17: "target's state"
                a == r[0] and n_ and re.match(r'[szc]', n_) for a, n_ in zip(ref, list(ref[1:]) + [''])):   # the s runs into the next s
            print(f'line check: "{r[0]}" heard as "{h[0]}" before an s sound: say {r[0]}', flush=True)
            return True
        if len(r) != 1 or len(h) != 1 or h == ['-'] or r[0] == 'in' or name_of(r[0]): return False
        t0, t1 = WHERE.get(b, (None, None))
        if t0 is None: return False
        if 'p' not in ear2: ear2['p'] = phones or Phones(torch)
        got = ''.join(STRIP.sub('', p) for p, s0, _ in ear2['p'](a16) if t0 - 0.08 <= s0 < t1 + 0.15)
        ok_ = word_sounds_ok(r[0], h[0], got)
        print(f'line check: "{r[0]}" heard as "{h[0]}": sounds /{got}/ ' + (f'say {r[0]}' if ok_ else f'do not say {r[0]}'), flush=True)
        return ok_

    golden = {}
    if os.path.isdir(GOLDEN):
        for f in os.listdir(GOLDEN):
            if f.endswith('.wav'): golden[f[:-4]] = sf.read(os.path.join(GOLDEN, f), dtype='float32')[0]

    def tight(g):
        """The picked take without the silence padded after it (keeps its own fade and 20 ms), so a splice adds no pause."""
        loud = np.nonzero(np.abs(g) > 10 ** (-50 / 20) * (np.abs(g).max() + 1e-9))[0]
        return g[:min(len(g), loud[-1] + int(0.02 * SR))] if len(loud) else g

    def splice(text, a, spans):
        """Put the picked take of each listed name in place of the name as said (not possessives), at the
        quietest points around where its sounds are (not Whisper's word edges, which can be off), loudness matched, with short crossfades."""
        ref = tokens(text); cuts = []
        for i, r in enumerate(ref):
            if r in golden and i in spans and spans[i][0] is not None: cuts.append((spans[i], tight(golden[r])))
        if not cuts: return None
        out, last, fr, xf = [], 0, int(SR * 0.01), int(SR * 0.012)
        for (s0, e0), g in sorted(cuts, key=lambda c: c[0][0]):
            def q(t, lo, hi):
                xs = range(max(0, int((t + lo) * SR)), max(1, min(len(a) - fr, int((t + hi) * SR))), fr // 2)
                return min(xs, key=lambda x: float((a[x:x + fr] ** 2).mean())) if len(xs) else int(t * SR)
            cs, ce = q(s0, -0.03, 0.01), q(e0, -0.05, 0.0)  # edges come from the name's sounds: snap inward only
            if cs < last or ce <= cs: return None
            old = a[cs:ce]; g = g * (np.sqrt((old ** 2).mean() + 1e-9) / np.sqrt((g ** 2).mean() + 1e-9))
            out.append(a[last:cs]); out.append(g); last = ce
        out.append(a[last:])
        y = out[0]
        for z in out[1:]:  # 12 ms crossfades at every join
            n = min(xf, len(y), len(z))
            if n: y = np.concatenate([y[:-n], y[-n:] * np.linspace(1, 0, n) + z[:n] * np.linspace(0, 1, n), z[n:]])
            else: y = np.concatenate([y, z])
        return y.astype(np.float32)

    os.makedirs(CACHE, exist_ok=True)
    audio, timing, report, t = [], [], [], 0.0
    for li, line in enumerate(lines):
        is_outro = li == outro_i
        text = sc['outro_say'] if is_outro else line
        exag = sc.get('outro_exaggeration', 0.55) if is_outro else sc.get('exaggeration', EXAGGERATION)
        ref = tokens(text); best = None; fails = {}; afails = {}; soft = {}
        for w in ref:   # a respelling that passed in an earlier short is used from the first take
            k = auto_key(w, text)
            if k and k in learned(): afails[k] = 2
        new = lexicon.unknown_words(ref)
        if new: print(f'line {li + 1}: not in the dictionary, checking by ear: {new}', flush=True)
        fl = []; tts_normalize.normalize(text, fl)  # names the script had to guess go on the weekly list for Tommy
        new_names.note(fl, new, text, os.path.basename(os.path.normpath(job)))
        ck = os.path.join(CACHE, 'outro-' + hashlib.sha1(f'{text}|{exag}|{ref_voice}|{CFG_WEIGHT}|v6'.encode()).hexdigest()[:12])
        if is_outro and os.path.exists(ck + '.wav'):  # the outro is the same every short: a take that passed once is kept
            a = sf.read(ck + '.wav', dtype='float32')[0]
            heard, match, bad, ok, falls, _ = check(text, a, True)
            print(f'line {li + 1}: kept outro take, match {match:.2f}' + (f' wrong {bad}' if bad else ''), flush=True)
            if not bad and falls: best = ((0, False, -match), a, heard, match, bad, ok)
        for k in range(0 if best else (OUTRO_TAKES if is_outro else TAKES)):
            base = text   # the short word still lost after 2 takes: a short pause before it ('Gemini, in Antigravity'),
            for (n, x), c in soft.items():   # so it is not run into the name's last sound
                if c >= 2:
                    for K in names()[n]['keys']: base = re.sub(rf"\b({re.escape(K)})\s+({x})\b", r'\1, \2', base)
            said = auto_respelled(respelled(base, fails), afails)
            spoken = classic_spoken(said)
            parts = []
            for si, sent in enumerate(sentences(spoken)):
                if parts: parts.append(np.zeros(int(SR * SENT_GAP), np.float32))
                parts.append(say(sent, 1000 * li + 17 * k + si, exag))  # same seeds as before the rebuild
            a = np.concatenate(parts)
            heard, match, bad, ok, falls, spans = check(text, a, is_outro)
            sp = splice(text, a, spans) if golden else None
            if sp is not None:  # the picked name takes in place; kept when the whole line still checks out by ear
                r2 = check(text, sp, is_outro)
                print(f'line {li + 1} take {k + 1} with picked name takes: match {r2[1]:.2f}' + (f' wrong {r2[2]}' if r2[2] else ''), flush=True)
                if not r2[2] and r2[4]: a = sp; heard, match, bad, ok, falls, spans = r2
            print(f'line {li + 1} take {k + 1}: match {match:.2f}' + (f' said "{spoken}"' if said != text else '') +
                  (f' wrong {bad}' if bad else '') + ('' if falls else ' (ends like a question)'), flush=True)
            for w, v in ok.items():
                if v is False and name_of(w): fails[name_of(w)] = fails.get(name_of(w), 0) + 1
                elif v is False and any(b.startswith(w.split()[0] + ' ->') for b in bad if not b.endswith('-> -')):
                    k = auto_key(w, text)   # heard as another word (not dropped): try its sounds respelled
                    if k: afails[k] = afails.get(k, 0) + 1
            near = set()   # Dec 17: 'Gemini in' heard 'Gemini and' in every take: the voice ran 'in' into the name's
            for b in bad:  # last sound. A short word next to a listed name that keeps going missing gets a short pause
                r0 = b.split(' -> ')[0].split()
                for x in r0:
                    if len(x) > 3 or name_of(x): continue
                    for i, y0 in enumerate(ref):
                        if y0 == x:
                            near |= {(name_of(y), x) for y in ref[max(0, i - 1):i] if name_of(y)}
            for n, x in near: soft[(n, x)] = soft.get((n, x), 0) + 1
            rank = (len(bad), not falls, -match)
            if best is None or rank < best[0]: best = (rank, a, heard, match, bad, ok)
            if not bad and falls:
                if is_outro: sf.write(ck + '.wav', a, SR)
                kept = {w: AUTO[w][(n // 2 - 1) % len(AUTO[w])] for w, n in afails.items() if n >= 2 and w in AUTO}
                kept.update({w: names()[w]['say'][(n // 2) % len(names()[w]['say'])] for w, n in fails.items()
                             if n >= 2 and len(names()[w]['say']) > 1})
                if kept:   # the respelling that worked is used first next time
                    L = learned(); L.update(kept); os.makedirs(CACHE, exist_ok=True)
                    json.dump(L, open(LEARNED, 'w', encoding='utf-8'), indent=1)
                    print(f'line {li + 1}: kept respelling {kept}', flush=True)
                break
        _, a, heard, match, bad, ok = best
        lexicon.review(job, line, new, ok)
        gap = sc['outro_gap'] if sc.get('outro_gap') and li == outro_i - 1 else float(sc.get('pause', LINE_GAP))
        timing.append({'text': line, 'start': round(t, 3), 'end': round(t + len(a) / SR, 3), 'match': round(match, 3),
                       'words': [[w, round(t + s, 3), round(t + e, 3)] for w, s, e in word_times(line, heard, len(a) / SR)]})
        report.append({'line': line, 'match': round(match, 3), 'wrong': bad, 'not_in_dictionary': new,
                       'question_tone': bool(best[0][1])})
        audio += [a, np.zeros(int(SR * gap), np.float32)]; t += len(a) / SR + gap
    del tts, stt, phones; gc.collect(); torch.cuda.empty_cache()
    v = np.concatenate(audio + [np.zeros(int(SR * 0.7), np.float32)]); v = v / (np.abs(v).max() + 1e-6) * 0.9
    sf.write(os.path.join(job, 'voice.wav'), v, SR)
    json.dump({'engine': 'chatterbox', 'lines': timing, 'duration': round(len(v) / SR, 3)},
              open(os.path.join(job, 'timing.json'), 'w', encoding='utf-8'), indent=1)
    json.dump(report, open(os.path.join(job, 'voice_report.json'), 'w', encoding='utf-8'), indent=1)
    flagged = [r for r in report if r['wrong'] or r['question_tone']]
    print('VOICE_OK' if not flagged else 'VOICE_FLAGGED', 'duration', round(len(v) / SR, 2), 'flagged', len(flagged))
    for r in flagged: print('  FLAG:', r['line'][:70], r['wrong'] or 'ends like a question')
    return 0 if not flagged else 2


if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1]))
