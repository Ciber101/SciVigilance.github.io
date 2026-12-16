#!/usr/bin/env python3
r"""Golden takes: hear about 20 takes of one name, pick the one that sounds right, and every short uses it.

  VENV=C:\Users\robbi\ShortsRender\voicetest\venv\Scripts\python.exe
  %VENV% shorts\make_name_takes.py NASA            makes the takes in ~/ShortsRender/name-takes/NASA:
                                                  take01.wav ... take20.wav, listen.wav (a voice says the take's
                                                  number before each one), takes.json (respelling, sounds heard,
                                                  passes the sound check or not)
  %VENV% shorts\make_name_takes.py NASA --say Nassa  all 20 takes said one way (a comma list for more)
  %VENV% shorts\make_name_takes.py NASA --pick 7  saves take 7 as ~/ShortsRender/golden/nasa.wav

Each take is the name said inside a plain sentence ("The update came from NASA today."), found by its sounds
(phonemes, not Whisper's word times, which can be off by a word) and cut out at the quiet points around it, so it sounds like it does in a real line. The respellings come from scripts/pronounce.json (say
and alt). shorts/voice.py then puts the golden take in place of the name in every line, matched in loudness, and
checks the whole line again by ear; if the line with the golden take doesn't pass, it uses a full take that does.
Holds the PC's one-at-a-time GPU lock.
"""
import json, os, re, shutil, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import voice as V  # noqa: E402

ROOT_DIR = os.environ.get('SV_SHORTS_DIR') or os.path.join(os.path.expanduser('~'), 'ShortsRender')
TAKES_DIR, GOLDEN_DIR = os.path.join(ROOT_DIR, 'name-takes'), V.GOLDEN
CARRIERS = ['The update came from {} today.', 'Engineers at {} confirmed the date.', 'A team from {} reported the result.',
            'The data was shared by {} this week.']
NUMS = 'one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty'.split()


def quiet_cut(a, s, e, ws=(-0.06, 0.03), we=(-0.03, 0.06)):
    """Move the cut points to the quietest 10 ms near the given edges."""
    fr = int(V.SR * 0.01)

    def q(t, lo, hi):
        best, bt = None, t
        for x in range(max(0, int((t + lo) * V.SR)), min(len(a) - fr, int((t + hi) * V.SR)), fr // 2):
            r = float(np.sqrt((a[x:x + fr] ** 2).mean()))
            if best is None or r < best: best, bt = r, x / V.SR
        return bt
    return q(s, *ws), q(e, *we)


FADE, PAD = 0.04, 0.10  # each take ends with a 40 ms fade and 100 ms of silence, so nothing sounds clipped


def finish(a, s, e):
    """Cut s..e (seconds) from the full sentence: snap inward to the quietest point, 8 ms fade in, 40 ms fade out,
    then 100 ms of silence."""
    s, e = quiet_cut(a, s, e, (-0.03, 0.01), (-0.05, 0.0))
    cut = a[int(s * V.SR):int(e * V.SR)].copy()
    fi, fo = int(0.008 * V.SR), min(int(FADE * V.SR), len(cut) // 3)
    cut[:fi] *= np.linspace(0, 1, fi); cut[-fo:] *= np.linspace(1, 0, fo)
    return np.concatenate([cut, np.zeros(int(PAD * V.SR), np.float32)]), s, e


def load(e):
    import torch
    from chatterbox.tts import ChatterboxTTS
    from faster_whisper import WhisperModel
    V.make_room(torch, 8.0)
    tts = ChatterboxTTS.from_pretrained(device='cuda')
    stt = WhisperModel('large-v3', device='cuda', compute_type='int8_float16')
    ph = V.Phones(torch) if e.get('check') else None
    ref_voice = os.environ.get('SV_VOICE_REF'); kw = {'audio_prompt_path': ref_voice} if ref_voice else {}

    def say(text, seed, exag=V.EXAGGERATION):
        torch.manual_seed(seed)
        with torch.inference_mode():
            w = tts.generate(text, exaggeration=exag, cfg_weight=V.CFG_WEIGHT, **kw)
        return V.trim(w.squeeze().float().cpu().numpy().astype(np.float32))
    return say, stt, ph


def take(say, stt, ph, name, wk, sp, seed, sent):
    """One take: the sentence said with respelling sp, the name found by its sounds and cut out. None if Whisper
    can't place the name at all."""
    a = say(V.tts_normalize.normalize(sent.format(sp)), seed)
    a16 = np.interp(np.arange(0, len(a), V.SR / 16000), np.arange(len(a)), a).astype(np.float32)
    segs, _ = stt.transcribe(a16, language='en', beam_size=5, word_timestamps=True, condition_on_previous_text=False)
    heard = [(w.word.strip(), w.start, w.end) for s_ in segs for w in s_.words]
    ref = V.tokens(sent.format(name))
    _, bad, _, spans = V.compare(ref, [(x, s, e_) for w, s, e_ in heard for x in V.tokens(w)])
    i = next((n for n, t in enumerate(ref) if V.name_of(t) == wk), None)
    if i is None or i not in spans or spans[i][0] is None: return None
    loc = V.locate(ph(a16), wk, *spans[i]) if ph else None
    s, e_ = (loc[0], loc[1]) if loc else (spans[i][0], spans[i][1] + 0.25)  # Whisper's times can be off by a word
    cut, s, e_ = finish(a, s, e_)
    if len(cut) < int((0.15 + PAD) * V.SR): return None
    return {'full': a, 'cut': cut, 'from': [round(s, 3), round(e_, 3)], 'sounds': loc[2] if loc else '(not found)',
            'ok': bool(loc and loc[3]) if ph else not bad, 'heard_ok': not bad}


def make(name, only=None):
    import soundfile as sf
    wk = V.name_of(''.join(V.tokens(name)))
    if not wk: raise SystemExit(f'{name} is not in scripts/pronounce.json')
    e = V.names()[wk]
    out = os.path.join(TAKES_DIR, wk); os.makedirs(out, exist_ok=True)
    for f in os.listdir(out):  # an old set must not mix with the new one
        if re.match(r'(take|src)\d+\.wav$', f): os.remove(os.path.join(out, f))
    say, stt, ph = load(e)
    rows, listen, k = [], [], 0
    variants = only or e['say']
    per = max(1, -(-20 // len(variants)))
    for vi, sp in enumerate(variants):
        for j in range(per * 2):  # takes Whisper can't place are skipped, so try up to twice as many
            if k >= 20 or k >= per * (vi + 1): break
            sent, seed = CARRIERS[j % len(CARRIERS)], 7001 + 97 * vi + j
            t = take(say, stt, ph, name, wk, sp, seed, sent)
            if not t: continue
            k += 1
            sf.write(os.path.join(out, f'take{k:02d}.wav'), t['cut'], V.SR)
            sf.write(os.path.join(out, f'src{k:02d}.wav'), t['full'], V.SR)  # the whole sentence, to cut again later
            rows.append({'take': k, 'said_as': sp, 'seed': seed, 'sentence': sent, 'cut_from': t['from'],
                         'sounds': t['sounds'], 'passes_sound_check': t['ok'], 'heard_line_ok': t['heard_ok']})
            listen += [say(f'Take {NUMS[k - 1]}.', 11), np.zeros(int(0.35 * V.SR), np.float32), t['cut'], np.zeros(int(0.8 * V.SR), np.float32)]
            print(f'take {k}: said as "{sp}", sounds /{t["sounds"]}/', 'passes' if t['ok'] else 'FAILS the sound check', flush=True)
    if not rows: raise SystemExit('NAME_TAKES_FAILED no usable take')
    sf.write(os.path.join(out, 'listen.wav'), np.concatenate(listen), V.SR)
    json.dump({'name': name, 'word': wk, 'takes': rows}, open(os.path.join(out, 'takes.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
    print(f'NAME_TAKES_OK {len(rows)} takes, {sum(r["passes_sound_check"] for r in rows)} pass the sound check. Listen: {os.path.join(out, "listen.wav")}')


def similar(x, y):
    """How alike two clips are (0..1): best normalized correlation of their 8 kHz loudness envelopes."""
    def env(a):
        a = np.abs(a[::3]); n = len(a) // 40
        return a[:n * 40].reshape(n, 40).mean(1) if n else a
    x, y = env(x), env(y)
    if len(x) > len(y): x, y = y, x
    if len(x) < 5: return 0.0
    x = (x - x.mean()) / (x.std() + 1e-9); best = 0.0
    for o in range(0, len(y) - len(x) + 1):
        w = y[o:o + len(x)]; best = max(best, float((x * (w - w.mean()) / (w.std() + 1e-9)).mean()))
    return best


def pick(name, n):
    """Save take n as the golden take, cut again from its whole sentence: a small lead-in, the last vowel dying away
    up to the next word, a 40 ms fade and 100 ms of silence. Takes made before sentences were saved are said
    again with the same seed; if that doesn't come out the same, the saved take is used as it is, faded and padded."""
    import soundfile as sf
    wk = V.name_of(''.join(V.tokens(name)))
    if not wk: raise SystemExit(f'{name} is not in scripts/pronounce.json')
    d = os.path.join(TAKES_DIR, wk); n = int(n)
    src_take = os.path.join(d, f'take{n:02d}.wav')
    if not os.path.exists(src_take): raise SystemExit(f'no take {n} for {name}: {src_take}')
    row = next((r for r in json.load(open(os.path.join(d, 'takes.json'), encoding='utf-8'))['takes'] if r['take'] == n), {})
    old = sf.read(src_take, dtype='float32')[0]
    src = os.path.join(d, f'src{n:02d}.wav')
    g, how = None, ''
    if os.path.exists(src) and row.get('cut_from'):
        g = finish(sf.read(src, dtype='float32')[0], *row['cut_from'])[0]; how = 'cut again from its sentence'
    elif row.get('seed') and row.get('said_as'):
        sent = row.get('sentence') or CARRIERS[(row['seed'] - 7001) % 97 % len(CARRIERS)]
        import qwen_lock
        if not qwen_lock.acquire('name-takes', wait=3 * 3600, hold=3600, pid=os.getpid()): raise SystemExit('PICK_FAILED GPU lock busy')
        try:
            say, stt, ph = load(V.names()[wk])
            t = take(say, stt, ph, name, wk, row['said_as'], row['seed'], sent)
        finally: qwen_lock.release('name-takes')
        sim = similar(old, t['cut']) if t else 0.0
        if t and sim >= 0.85: g, how = t['cut'], f'said again with the same seed and cut again (same take, {sim:.2f} alike)'
        else: print(f'PICK_NOTE said again but it came out different ({sim:.2f} alike); using the saved take as it is')
    if g is None:
        fo = min(int(FADE * V.SR), len(old) // 3); g = old.copy(); g[-fo:] *= np.linspace(1, 0, fo)
        g = np.concatenate([g, np.zeros(int(PAD * V.SR), np.float32)]); how = how or 'saved take, faded and padded'
    os.makedirs(GOLDEN_DIR, exist_ok=True)
    dst = os.path.join(GOLDEN_DIR, f'{wk}.wav'); sf.write(dst, g, V.SR)
    print(f'GOLDEN_OK {name} take {n} ({how}), {len(g) / V.SR:.2f} s -> {dst}')


if __name__ == '__main__':
    a = sys.argv[1:]
    if not a: raise SystemExit(__doc__)
    if '--pick' in a: pick(a[0], a[a.index('--pick') + 1]); sys.exit(0)
    only = [x.strip() for x in a[a.index('--say') + 1].split(',') if x.strip()] if '--say' in a else None
    import qwen_lock
    if not qwen_lock.acquire('name-takes', wait=3 * 3600, hold=3600, pid=os.getpid()): raise SystemExit('NAME_TAKES_FAILED GPU lock busy')
    try: make(a[0], only)
    finally: qwen_lock.release('name-takes')
