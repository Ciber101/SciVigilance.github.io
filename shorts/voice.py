#!/usr/bin/env python3
r"""SciVigil short narration: Chatterbox voice, checked word by word with Whisper, with word timings for captions.

  C:\Users\robbi\ShortsRender\voicetest\venv\Scripts\python.exe shorts\voice.py JOB_DIR
  JOB_DIR/script.json: {"lines": [...], "outro_say": "...", "outro_gap": 1.3, "outro_exaggeration": 0.55}
  writes voice.wav, timing.json ({lines: [{text, start, end, match, words: [[word, start, end]]}], duration}),
  voice_report.json. Last line: VOICE_OK ... or VOICE_FLAGGED ... (a line still had a wrong word after every take).

How a line is made:
  1. scripts/tts_normalize.py turns the line into what the voice should say (numbers, dates, money, acronyms,
     scripts/pronounce.json respellings such as NASA -> Nahsa).
  2. Chatterbox says it. Whisper writes down what it heard. Both texts go through the same normalizer, so
     "NASA" heard and "Nahsa" said compare equal, and "2027" heard compares with "twenty twenty-seven".
  3. EVERY word is checked. Any word missing, added or heard as another word means a new take with another seed
     (words that sound the same, such as "their" and "there", count as right). Up to 6 takes (8 for the outro).
     The outro must also end with falling pitch, so it sounds like a statement.
  4. Before the voice, every spoken word is looked up in scripts/lexicon.py (CMU dictionary + pronounce.json).
     Words it doesn't know go to work/pronounce_review.json; they still have to be heard right.
  A line that still has a wrong word after every take fails the run (VOICE_FLAGGED, exit 2): no short ships with it.
Holds the PC's one-at-a-time GPU lock (scripts/qwen_lock.py) for the whole run.
"""
import difflib, gc, json, os, re, subprocess, sys, time
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'scripts'))
import lexicon, tts_normalize  # noqa: E402

SR = 24000
LINE_GAP = 0.22        # silence between lines
SENT_GAP = 0.2         # silence between sentences inside a line
TAKES, OUTRO_TAKES = 6, 8
EXAGGERATION, CFG_WEIGHT = 0.4, 0.5


# ------------------------------------------------------------------ text
def tokens(text):
    """Spoken words of a text, lower case, as the normalizer would say them."""
    s = tts_normalize.normalize(text)
    s = re.sub(r"[-‐–—/]", ' ', s.lower())
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", s)


def similar(a, b):
    """Whisper spelling a name it doesn't know another way (Issacman for Isaacman): same letters, nearly."""
    return len(a) >= 5 and len(b) >= 5 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.85


def same_word(r, h):
    """Did the voice say word r, when Whisper wrote h? Exact, or the same sounds (their / there), or, only for
    a name the dictionary doesn't know, a near spelling."""
    return r == h or lexicon.same_sound(r, h) or (not lexicon.known(r) and similar(r, h))


_ALIAS = None


def alias():
    """Respelled sounds joined -> the name as written ("eyezickman" -> "isaacman"), so Whisper's spelling of the
    name can be checked against the real name."""
    global _ALIAS
    if _ALIAS is None:
        _ALIAS = {}
        for k, v in tts_normalize.load_dict()['say'].items():
            _ALIAS[''.join(re.findall(r"[a-z0-9']+", v.lower()))] = re.sub(r"[^a-z0-9']", '', k.lower())
    return _ALIAS


def same_span(r, h):
    """A respelled name (several sound pieces) heard as the name, spelled a little differently by Whisper."""
    j, hj = ''.join(r), ''.join(h)
    return j == hj or similar(alias().get(j, j), hj)


def compare(ref, hyp):
    """Every word counts. ref, hyp: spoken word lists. Returns (match 0-1, words said wrong or missing or added,
    unknown words heard right {word: bool})."""
    rs = set(ref); joined = []; i = 0
    while i < len(hyp):  # Whisper joins or splits compounds ("web page" / "webpage")
        if i + 1 < len(hyp) and hyp[i] + hyp[i + 1] in rs and hyp[i] not in rs: joined.append(hyp[i] + hyp[i + 1]); i += 2
        else: joined.append(hyp[i]); i += 1
    hyp = joined
    sm = difflib.SequenceMatcher(None, ref, hyp, autojunk=False)
    wrong, ok = [], {}
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        r, h = ref[i1:i2], hyp[j1:j2]
        if tag == 'equal':
            for w in r: ok[w] = True
            continue
        if tag == 'replace' and (len(r) == len(h) and all(same_word(a, b) for a, b in zip(r, h)) or same_span(r, h)):
            for w in r: ok[w] = True
            continue
        for w in r: ok.setdefault(w, False)
        wrong.append(f"{' '.join(r) or '-'} -> {' '.join(h) or '-'}")
    return sm.ratio(), wrong, ok


# ------------------------------------------------------------------ audio
def trim(a, floor_db=-42):
    """Cut silence at both ends (keeps 30 ms before the first sound and 150 ms after the last)."""
    fr = int(SR * 0.01); n = len(a) // fr
    if n < 3: return a
    rms = np.sqrt((a[:n * fr].reshape(n, fr) ** 2).mean(1) + 1e-12)
    on = np.flatnonzero(20 * np.log10(rms / (rms.max() + 1e-9)) > floor_db)
    if not len(on): return a
    return a[max(0, on[0] * fr - int(SR * 0.03)):min(len(a), (on[-1] + 1) * fr + int(SR * 0.15))]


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
    """Unload Ollama models (they reload on their next request) when the GPU is short of memory."""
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


def run(job):
    import soundfile as sf, torch
    from chatterbox.tts import ChatterboxTTS
    from faster_whisper import WhisperModel
    sc = json.load(open(os.path.join(job, 'script.json'), encoding='utf-8'))
    make_room(torch, 6.0)
    tts = ChatterboxTTS.from_pretrained(device='cuda')
    stt = WhisperModel('large-v3', device='cuda', compute_type='int8_float16')
    ref_voice = os.environ.get('SV_VOICE_REF') or sc.get('voice_ref')  # default: Chatterbox's own voice
    kw = {'audio_prompt_path': ref_voice} if ref_voice else {}

    def say(text, seed, exag):
        torch.manual_seed(seed)
        for _ in range(3):
            try:
                with torch.inference_mode():
                    w = tts.generate(text, exaggeration=exag, cfg_weight=CFG_WEIGHT, **kw)
                return trim(w.squeeze().float().cpu().numpy().astype(np.float32))
            except torch.cuda.OutOfMemoryError:
                gc.collect(); torch.cuda.empty_cache(); make_room(torch, 3.0)
        raise SystemExit('VOICE_FAILED out of GPU memory')

    def hear(a):
        a16 = np.interp(np.arange(0, len(a), SR / 16000), np.arange(len(a)), a).astype(np.float32)
        segs, _ = stt.transcribe(a16, language='en', beam_size=5, word_timestamps=True,
                                 condition_on_previous_text=False)  # no prompt: the ear must not be told what to expect
        return [(w.word.strip(), w.start, w.end) for s in segs for w in s.words]

    lines = sc['lines']; outro_i = len(lines) - 1 if sc.get('outro_say') else -1
    audio, timing, report, t = [], [], [], 0.0
    for li, line in enumerate(lines):
        is_outro = li == outro_i
        text = sc['outro_say'] if is_outro else line
        exag = sc.get('outro_exaggeration', 0.55) if is_outro else sc.get('exaggeration', EXAGGERATION)
        spoken = tts_normalize.normalize(text)
        sents = [x for x in re.split(r'(?<=[.!?])\s+', spoken) if x.strip()]
        ref = tokens(text); best = None
        new = lexicon.unknown_words(ref)
        if new: print(f'line {li + 1}: not in the dictionary, checking by ear: {new}', flush=True)
        for k in range(OUTRO_TAKES if is_outro else TAKES):
            parts = []
            for si, sent in enumerate(sents):
                if parts: parts.append(np.zeros(int(SR * SENT_GAP), np.float32))
                parts.append(say(sent, 1009 * li + 31 * k + si, exag))
            a = np.concatenate(parts); heard = hear(a)
            match, bad, ok = compare(ref, [x for w, _, _ in heard for x in tokens(w)])
            falls = pitch_falls(a) if is_outro else True
            print(f'line {li + 1} take {k + 1}: match {match:.2f}' + (f' wrong {bad}' if bad else '') +
                  ('' if falls else ' (ends like a question)'), flush=True)
            rank = (len(bad), not falls, -match)
            if best is None or rank < best[0]: best = (rank, a, heard, match, bad, ok)
            if not bad and falls: break
        _, a, heard, match, bad, ok = best
        lexicon.review(job, line, new, ok)
        gap = sc['outro_gap'] if sc.get('outro_gap') and li == outro_i - 1 else float(sc.get('pause', LINE_GAP))
        timing.append({'text': line, 'start': round(t, 3), 'end': round(t + len(a) / SR, 3), 'match': round(match, 3),
                       'words': [[w, round(t + s, 3), round(t + e, 3)] for w, s, e in word_times(line, heard, len(a) / SR)]})
        report.append({'line': line, 'spoken': spoken, 'match': round(match, 3), 'wrong': bad, 'not_in_dictionary': new,
                       'question_tone': bool(best[0][1])})
        audio += [a, np.zeros(int(SR * gap), np.float32)]; t += len(a) / SR + gap
    del tts, stt; gc.collect(); torch.cuda.empty_cache()
    v = np.concatenate(audio + [np.zeros(int(SR * 0.7), np.float32)]); v = v / (np.abs(v).max() + 1e-6) * 0.9
    sf.write(os.path.join(job, 'voice.wav'), v, SR)
    json.dump({'engine': 'chatterbox', 'lines': timing, 'duration': round(len(v) / SR, 3)},
              open(os.path.join(job, 'timing.json'), 'w', encoding='utf-8'), indent=1)
    json.dump(report, open(os.path.join(job, 'voice_report.json'), 'w', encoding='utf-8'), indent=1)
    flagged = [r for r in report if r['wrong']]
    print('VOICE_OK' if not flagged else 'VOICE_FLAGGED', 'duration', round(len(v) / SR, 2), 'flagged', len(flagged))
    for r in flagged: print('  FLAG:', r['line'][:70], r['wrong'])
    return 0 if not flagged else 2


if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1]))
