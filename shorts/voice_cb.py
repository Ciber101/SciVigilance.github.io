#!/usr/bin/env python3
r"""Chatterbox narration on marc's PC GPU + Whisper large-v3 pronunciation check + word timings.
SciVigil copy (site repo shorts/): every line goes through scripts/tts_normalize.py, and the run holds the PC's Qwen/GPU lock.
Run with the voicetest venv:  C:\Users\robbi\ShortsRender\voicetest\venv\Scripts\python.exe shorts\voice_cb.py <dir>
Usage: voice_cb.py <dir>   (dir has script.json; writes voice.wav + timing.json + voice_report.json)
timing.json format matches the old Kokoro voice.py: {lines:[{text,start,end,match,words:[[w,s,e]]}],duration}"""
import json, sys, re, os, gc, time, difflib, subprocess
import numpy as np, soundfile as sf, torch
from num2words import num2words
HERE = os.path.dirname(os.path.abspath(__file__)); D = sys.argv[1]; SR = 24000
VOICE_DIR = os.environ.get("SV_VOICE_DIR", r"C:\Users\robbi\ShortsRender\voicetest")
cfg = json.load(open(os.path.join(D, "script.json"), encoding="utf-8"))
_pp = next((p for p in (os.path.join(VOICE_DIR, "pronunciations.json"), os.path.join(HERE, "pronunciations.json")) if os.path.exists(p)), None)
PRON = json.load(open(_pp, encoding="utf-8")) if _pp else {}
# SciVigil pronunciation fixer (site repo scripts/): whole-line spoken text, so dates, money and units read right
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
try:
    import tts_normalize, qwen_lock
    WORDS = set(tts_normalize.load_dict()["word"])
except Exception as _e:
    print("tts_normalize not available, using the old word-by-word path:", _e, flush=True); tts_normalize = qwen_lock = None; WORDS = set()
# one GPU job at a time on the PC (Qwen, voice, render); voice_cb stops Ollama models, so it must hold the lock
if qwen_lock:
    import atexit
    _who = os.environ.get("SV_JOB", "shorts-voice")
    if not qwen_lock.acquire(_who, wait=float(os.environ.get("SV_LOCK_WAIT", 3 * 3600)), hold=2 * 3600, pid=os.getpid()):
        raise SystemExit("VOICE_FAILED Qwen/GPU lock busy")
    atexit.register(qwen_lock.release, _who)
SAY, ACCEPT = PRON.get("say", {}), {k.lower(): [a.lower() for a in v] for k, v in PRON.get("accept", {}).items()}
DIG = "zero one two three four five six seven eight nine".split()
SYM = {"+": "plus", "-": "minus", "−": "minus", ".": "point"}

def code_spoken(tok):
    """'J0440+2325' -> 'J, zero four four zero, plus two three two five' (groups separated by commas)."""
    parts = re.findall(r"[A-Za-z]+|\d+|[+\-−.]", tok); out = []
    for p in parts:
        if p.isdigit(): out.append(" ".join(DIG[int(c)] for c in p))
        elif p in SYM: out.append(SYM[p] + " " if p in "+-−" else SYM[p])
        else: out.append(" ".join(p.upper()) if (p.isupper() or len(p) <= 3) else p)
    # letters attach to the digit group that follows them: 'J zero four four zero'
    groups, pend = [], ""
    for p, x in zip(parts, out):
        if p.isalpha(): pend = (pend + " " + x).strip(); continue
        groups.append((pend + " " + x).strip() if pend else x.strip()); pend = ""
    if pend: groups.append(pend)
    return " ".join(g for g in groups if g)

def is_code(t):  # letters+digits mixed, or all-caps acronym-ish designation like ZTF, TOI-700
    core = t.strip(".,;:!?()\"'")
    return bool(re.search(r"\d", core) and re.search(r"[A-Za-z+]", core)) or bool(re.fullmatch(r"[A-Z]{2,5}", core) and core in PRON.get("spell", []))

def num_spoken(core):
    n = core.replace(",", "")
    try:
        if "," not in core and re.fullmatch(r"(1[1-9]|20)\d\d", n): return num2words(int(n), to="year")
        if re.fullmatch(r"\d+(\.\d+)?", n): return num2words(float(n) if "." in n else int(n))
    except Exception: pass
    return None

def spoken_words(w):
    """One display word -> (spoken text for TTS, is_code)."""
    m = re.match(r"^(\W*)(.*?)(\W*)$", w); pre, core, post = m.groups()
    if core in SAY: return pre + SAY[core] + post, False
    if is_code(core): return pre + code_spoken(core) + post, True
    if re.fullmatch(r"[\d,]+(\.\d+)?", core) and core:
        s = num_spoken(core)
        if s: return pre + s + post, False
    return w, False

def prep_line(line):
    """Light normalization only (like sample 4): numbers/codes -> words, no extra commas or chunks.
    Returns sentence chunks synthesized one per pass, plus per display word its spoken string."""
    if tts_normalize:
        per = [tts_normalize.normalize(w) or w for w in line.split()]
        spoken = tts_normalize.normalize(line)
    else:
        per = [spoken_words(w)[0] for w in line.split()]
        spoken = " ".join(per)
    sents = [x for x in re.split(r"(?<=[.!?])\s+", spoken) if x.strip()]
    return [(x, False) for x in sents], per

def norm(s, ref=None):
    """Lowercase word tokens. All-caps acronyms -> letters. Digit runs -> words, choosing digit-by-digit
    or cardinal/year form, whichever appears in the reference (so '0440' and '75' both compare fairly)."""
    s = re.sub(r"\$\s?(\d[\d,.]*)(\s*(?:million|billion|thousand|trillion|[MBK]\b))?", lambda m: m.group(1) + (m.group(2) or "") + " dollars", s)
    s = re.sub(r"(\d)\s*%", r"\1 percent", s)
    s = s.replace("%", " percent ")
    s = re.sub(r"(\d)\.(\d)", r"\1 point \2", s)
    for k, v in (("GiB", "gibibytes"), ("GB", "gigabytes"), ("TB", "terabytes"), ("MB", "megabytes")):
        s = re.sub(r"(?<=\d)\s*" + k + r"\b|\b" + k + r"\b", " " + v, s)
    s = re.sub(r"\b([A-Z]{2,5})(?:'s)?\b", lambda m: m.group(1).lower() if m.group(1) in WORDS else " ".join(m.group(1)), s)
    s = re.sub(r"(?<![\d]),000\b", " thousand ", s)  # Whisper word-split "38" ",000"
    s = s.replace("-", " ").replace("+", " plus ").replace(",", "")
    rj = " " + " ".join(ref) + " " if ref else ""
    def dig(m):
        n = m.group(); a = " ".join(DIG[int(c)] for c in n)
        try: b = num2words(int(n), to="year") if re.fullmatch(r"(1[1-9]|20)\d\d", n) else num2words(int(n))
        except Exception: b = a
        b = b.replace("-", " ").replace(",", "")
        if ref and (" " + a + " ") in rj: return " " + a + " "
        return " " + b + " "
    s = re.sub(r"\d+", dig, s)
    return re.sub(r"[^a-z' ]", " ", s.lower()).split()

def free_vram_gb():
    f, _ = torch.cuda.mem_get_info(); return f / 2**30

def make_room(need_gb):
    if free_vram_gb() >= need_gb: return
    print(f"VRAM free {free_vram_gb():.1f} GB < {need_gb}; unloading Ollama models (they reload on next request)", flush=True)
    try:
        out = subprocess.run(["ollama", "ps"], capture_output=True, text=True, timeout=20).stdout.splitlines()[1:]
        for l in out:
            if l.split(): subprocess.run(["ollama", "stop", l.split()[0]], timeout=60)
    except Exception as e: print("ollama stop failed:", e)
    for _ in range(15):
        if free_vram_gb() >= need_gb: break
        time.sleep(1)

def load(fn, need_gb, tries=3):
    for t in range(tries):
        make_room(need_gb)
        try: return fn()
        except torch.cuda.OutOfMemoryError:
            print("OOM loading, retry", t + 1, flush=True); gc.collect(); torch.cuda.empty_cache(); need_gb += 2
    raise SystemExit("could not get enough GPU memory")

def trim(a, thr=0.01):
    idx = np.where(np.abs(a) > thr)[0]
    return a[max(0, idx[0]-480): idx[-1]+2400] if len(idx) else a

from chatterbox.tts import ChatterboxTTS
from faster_whisper import WhisperModel
tts = load(lambda: ChatterboxTTS.from_pretrained(device="cuda"), 5.0)
wm = load(lambda: WhisperModel("large-v3", device="cuda", compute_type="int8_float16"), 2.0)
EXAG, CFGW = cfg.get("exaggeration", 0.4), cfg.get("cfg_weight", 0.5)

# Narrator voice (marc, Oct 29 2026): "rich documentary" = LibriTTS-R reader 3000 (CC BY 4.0).
# Old Chatterbox default voice: set env CB_VOICE=default or script.json "cb_voice": "default".
VOICE_REF = r"C:\Users\robbi\ShortsRender\voices\rich_documentary_ref.wav"
_cbv = os.environ.get("CB_VOICE") or (cfg.get("cb_voice") if isinstance(globals().get("cfg"), dict) else None) or "default"
VOICE_KW = {} if _cbv == "default" else {"audio_prompt_path": VOICE_REF if _cbv == "rich_documentary" else _cbv}
print("narrator voice:", _cbv, flush=True)
CODE_GAP = 0.0  # no added pauses (sample-4 style)
SENT_GAP = 0.25
hot = " ".join(PRON.get("whisper_hints", []))

def synth(text, seed, exag=None):
    torch.manual_seed(seed)
    for t in range(3):
        try:
            with torch.inference_mode():
                w = tts.generate(text, exaggeration=EXAG if exag is None else exag, cfg_weight=CFGW, **VOICE_KW)
            return trim(w.squeeze().float().cpu().numpy().astype(np.float32))
        except torch.cuda.OutOfMemoryError:
            gc.collect(); torch.cuda.empty_cache(); make_room(3.0)
    raise SystemExit("OOM during synthesis")

def transcribe(a):
    a16 = np.interp(np.arange(0, len(a), SR/16000), np.arange(len(a)), a).astype(np.float32)
    segs, _ = wm.transcribe(a16, language="en", beam_size=5, word_timestamps=True, initial_prompt=hot or None,
                            condition_on_previous_text=False)
    return [(w.word.strip(), w.start, w.end) for s in segs for w in s.words]

NUMW = set("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
            "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion "
            "trillion point percent half quarter first second third".split())
SMALLW = set("in on no not now than then off out up down over under".split())
_SAY_ALL = tts_normalize.load_dict()["say"] if tts_normalize else SAY
RESPELL = {}
for _k, _v in _SAY_ALL.items():
    _kt, _vt = norm(_k), norm(_v)
    if len(_kt) == 1 and _vt and _vt != _kt: RESPELL[_kt[0]] = _vt
    elif len(_kt) == len(_vt) > 1:  # "Moon Base" -> "Moon Bayss": Whisper's "base" compares as "bayss"
        for _a, _b in zip(_kt, _vt):
            if _a != _b: RESPELL.setdefault(_a, [_b])

def score(spoken, ws):
    ref = norm(spoken); hw = []
    for (w, s, e) in ws:
        for t in norm(w, ref):
            # Whisper writes a respelled name the usual way ("NASA" for "Nass-uh"): compare it as the respelling
            if t in RESPELL and t not in ref:
                r = RESPELL[t]; d = (e - s) / len(r)
                for k, x in enumerate(r): hw.append((x, s + k * d, s + (k + 1) * d))
            else: hw.append((t, s, e))
    hyp = [h[0] for h in hw]
    # accept alternate spellings (magnetodisc etc.)
    alt = {a: k for k, v in ACCEPT.items() for a in v}
    hyp_n = [alt.get(h, h) for h in hyp]
    # merge/split compounds: "web page"<->"webpage", "app tronik's"<->"apptronik's"
    rs = set(ref); pairs = {ref[i] + ref[i+1]: (ref[i], ref[i+1]) for i in range(len(ref) - 1)}
    m = []; i = 0
    while i < len(hyp_n):
        if i + 1 < len(hyp_n) and hyp_n[i] + hyp_n[i+1] in rs and (hyp_n[i] not in rs or hyp_n[i+1] not in rs):
            m.append(hyp_n[i] + hyp_n[i+1]); i += 2; continue
        if hyp_n[i] not in rs and hyp_n[i] in pairs: m.extend(pairs[hyp_n[i]]); i += 1; continue
        m.append(hyp_n[i]); i += 1
    hyp_n = m
    sm = difflib.SequenceMatcher(None, ref, hyp_n, autojunk=False)
    errs = [f"{' '.join(ref[i1:i2]) or '-'} -> {' '.join(hyp_n[j1:j2]) or '-'}" for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]
    # critical = an error touching a long word or a listed hard word
    hard = set(w.lower() for w in PRON.get("whisper_hints", []))
    # a wrong number or a swapped small word that changes the meaning ("in" heard as "and") counts too
    crit = [e for e in errs if any(len(x) >= 6 or x in hard or x in NUMW or x in SMALLW for x in e.split(" -> ")[0].split())]
    return sm.ratio(), errs, crit, hw, sm

def falls(a):
    """True when the pitch drops toward the end of the take (a statement), False when it rises (sounds like a question)."""
    fr, hop = int(SR * 0.04), int(SR * 0.01); f0 = []
    lo, hi = int(SR / 350), int(SR / 70)
    for i in range(0, len(a) - fr, hop):
        x = a[i:i + fr] - a[i:i + fr].mean()
        if np.sqrt((x * x).mean()) < 0.02: continue
        ac = np.correlate(x, x, "full")[fr - 1:]
        if ac[0] <= 0: continue
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] / ac[0] > 0.45: f0.append(SR / k)
    if len(f0) < 12: return True
    n = len(f0); mid = np.median(f0[n // 4: 3 * n // 4]); end = np.median(f0[-max(3, n // 5):])
    return end <= mid * 0.97


OUTRO_LI = len(cfg["lines"]) - 1 if cfg.get("outro_say") else -1
out, chunks_all, t, report = [], [], 0.0, []
for li, line in enumerate(cfg["lines"]):
    chunks, per = prep_line(line); spoken = " ".join(c[0] for c in chunks)
    exag = None
    if li == OUTRO_LI:  # the outro: said as an encouraging statement, never with a question's rising end
        chunks = [(tts_normalize.normalize(cfg["outro_say"]) if tts_normalize else cfg["outro_say"], False)]
        exag = cfg.get("outro_exaggeration", 0.55)
    best = None
    for attempt in range(8 if li == OUTRO_LI else 5):
        parts = []
        for ci, (txt, code) in enumerate(chunks):
            a = synth(txt, 1000 * li + 17 * attempt + ci, exag)
            if parts: parts.append(np.zeros(int(SR*SENT_GAP), np.float32))
            parts.append(a)
        a = np.concatenate(parts); ws = transcribe(a)
        r, errs, crit, hw, sm = score(spoken, ws)
        fl = falls(a) if li == OUTRO_LI else True
        print(f"line {li+1} try {attempt+1}: match={r:.2f} crit={crit}" + ("" if fl else " rising end"), flush=True)
        key = (len(crit), not fl, -r)
        if best is None or key < best[6]: best = (a, r, crit, errs, hw, sm, key)
        if not crit and r >= 0.93 and fl: break
    a, r, crit, errs, hw, sm, _ = best
    report.append({"line": line, "spoken": spoken, "match": round(r, 3), "errors": errs, "critical": crit})
    # word timing: map each display word to its spoken tokens, align tokens to whisper tokens
    sw = line.split(); owner, ref = [], []
    for i, sp in enumerate(per):
        for tok in norm(sp): owner.append(i); ref.append(tok)
    alt = {x: k for k, v in ACCEPT.items() for x in v}
    hyp = [alt.get(h[0], h[0]) for h in hw]
    sm2 = difflib.SequenceMatcher(None, ref, hyp, autojunk=False); tm = {}
    for tag, i1, i2, j1, j2 in sm2.get_opcodes():
        if j2 <= j1: continue
        for o in range(i2 - i1):
            jj = j1 + min(o * (j2 - j1) // max(1, i2 - i1), j2 - j1 - 1)
            k = owner[i1 + o]; s, e = hw[jj][1], hw[jj][2]
            tm[k] = (min(tm[k][0], s), max(tm[k][1], e)) if k in tm else (s, e)
    timed = []
    for i in range(len(sw)):
        if i in tm: timed.append(tm[i]); continue
        prev = timed[-1][1] if timed else 0.0
        nxt = next((tm[j][0] for j in range(i+1, len(sw)) if j in tm), len(a)/SR)
        timed.append((prev, prev + max(0.05, (nxt - prev) / 2)))
    # a longer silence before the outro line, so the SciVigil end card is up before it is said
    gap = cfg.get("outro_gap") if cfg.get("outro_gap") and li == len(cfg["lines"]) - 2 else cfg.get("pause", 0.22)
    pause = np.zeros(int(SR * gap), np.float32)
    out.append({"text": line, "start": t, "end": t + len(a)/SR, "match": round(r, 2),
                "words": [[w, t + s, t + e] for w, (s, e) in zip(sw, timed)]})
    chunks_all += [a, pause]; t += (len(a) + len(pause)) / SR
del tts, wm; gc.collect(); torch.cuda.empty_cache()
v = np.concatenate(chunks_all + [np.zeros(int(SR*0.7), np.float32)])
v = v / (np.abs(v).max() + 1e-6) * 0.9
sf.write(os.path.join(D, "voice.wav"), v, SR)
json.dump({"engine": "chatterbox", "lines": out, "duration": len(v)/SR}, open(os.path.join(D, "timing.json"), "w"), indent=1)
json.dump(report, open(os.path.join(D, "voice_report.json"), "w"), indent=1)
bad = [x for x in report if x["critical"]]
print("VOICE_OK" if not bad else "VOICE_FLAGGED", "duration", round(len(v)/SR, 2), "matches", [l["match"] for l in out], "FLAGGED:", len(bad))
for x in bad: print("  FLAG:", x["line"][:60], x["critical"])
