#!/usr/bin/env python3
r"""Review pack for a rendered short, so every frame and every word can be checked before anyone watches it.

  py -3.14 shorts\review.py JOB_DIR      writes JOB_DIR\review\:
    frames\t012.0.jpg ...   a frame every second, each line's start, middle and end, and every half second of the last 5 s
    sheet01.jpg ...         contact sheets: 20 frames each, labeled with time and the line being said
    timeline.json           total length, every word with its spoken time, each line's picture or card with its time
                            range, source and scores, end card time, silences over 0.4 s, words checked by sound
    names\NN-word.wav       every listed name as said in the video (to listen to)
    storyboard.jpg, plan.json, voice_report.json, shots.json   copies
    CHECKLIST.md            what to check
"""
import glob, json, os, re, shutil, subprocess, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
CHECK = """# Short review checklist
- [ ] Every picture or clip shows the very thing its line talks about (L2 line: L2; Webb line: Webb), by its title and by eye
- [ ] No fact cards; the only text card is an article quote card for a line that retells that article sentence
- [ ] Quote card: source and date in the orange pill, the spoken words orange and underlined
- [ ] No text slates, titles, logos or watermarks inside a picture or clip (a labeled diagram of the story's place is fine)
- [ ] No picture cropped badly; whole picture visible on its blurred copy
- [ ] Nothing overlaps the headline block; captions small at bottom right and readable
- [ ] End card on its own dark background; nothing of the last picture shows through
- [ ] No dead air: video ends about half a second after the last word; no silence over 0.6 s inside
- [ ] Length 55 to 65 s
- [ ] Every listed name passed the sound check (voice_report.json), names\\*.wav sound right
- [ ] Outro reads as a statement
"""


def sh(cmd): return subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)


def run(job):
    vid = os.path.join(job, 'final.mp4')
    if not os.path.exists(vid): raise SystemExit('REVIEW_FAILED no final.mp4')
    out = os.path.join(job, 'review'); fdir = os.path.join(out, 'frames')
    shutil.rmtree(out, ignore_errors=True); os.makedirs(fdir); os.makedirs(os.path.join(out, 'names'))
    total = float(json.loads(sh(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'json', vid]).stdout)['format']['duration'])
    tim = json.load(open(os.path.join(job, 'timing.json'), encoding='utf-8'))
    shots = json.load(open(os.path.join(job, 'shots.json'), encoding='utf-8'))
    plan = (json.load(open(os.path.join(job, 'plan.json'), encoding='utf-8')) if os.path.exists(os.path.join(job, 'plan.json')) else {}).get('lines', [])
    lines = tim['lines']
    # which line is being said at time t
    def line_at(t):
        for i, ln in enumerate(lines):
            nxt = lines[i + 1]['start'] if i + 1 < len(lines) else total
            if ln['start'] - 0.1 <= t < nxt: return i
        return len(lines) - 1
    ts = set(round(x, 1) for x in np.arange(0, total, 0.5))  # every half second, every shot change, every caption change
    for sh_ in shots.get('shots', []): ts |= {round(sh_[0] + 0.35, 1)}
    try:
        import render as R
        ws = [(w, s_, e) for ln in lines for w, s_, e in ln.get('words', [])]
        for c in R.make_chunks(ws): ts.add(round(c['t0'] + 0.1, 1))
    except Exception: pass
    for ln in lines: ts |= {round(ln['start'] + 0.15, 1), round((ln['start'] + ln['end']) / 2, 1), round(max(ln['start'], ln['end'] - 0.15), 1)}
    ts |= set(round(x, 1) for x in np.arange(max(0, total - 5), total, 0.5))
    ts = sorted(t for t in ts if 0 <= t < total - 0.02)
    for t in ts:
        sh(['ffmpeg', '-loglevel', 'error', '-y', '-ss', f'{t:.2f}', '-i', vid, '-frames:v', '1', '-vf', 'scale=540:-2',
            os.path.join(fdir, f't{t:05.1f}.jpg')])
    # contact sheets
    try: f = ImageFont.truetype(os.path.join(HERE, 'fonts', 'Inter-SemiBold.otf'), 18)
    except Exception: f = ImageFont.load_default()
    files = sorted(glob.glob(os.path.join(fdir, '*.jpg')))
    TW, THH, LAB, COLS = 270, 480, 64, 5
    for sn in range(0, len(files), 20):
        chunk = files[sn:sn + 20]; rows = -(-len(chunk) // COLS)
        sheet = Image.new('RGB', (COLS * TW, rows * (THH + LAB)), (14, 14, 20)); d = ImageDraw.Draw(sheet)
        for k, fp in enumerate(chunk):
            t = float(re.search(r't([\d.]+)\.jpg', fp).group(1)); x, y = (k % COLS) * TW, (k // COLS) * (THH + LAB)
            im = Image.open(fp); im.thumbnail((TW - 6, THH)); sheet.paste(im, (x + 3, y))
            li = line_at(t); txt = lines[li]['text']
            d.text((x + 5, y + THH + 2), f'{t:.1f}s  line {li + 1}', font=f, fill=(255, 140, 40))
            d.text((x + 5, y + THH + 24), txt[:28], font=f, fill=(220, 220, 230)); d.text((x + 5, y + THH + 44), txt[28:56], font=f, fill=(220, 220, 230))
        sheet.save(os.path.join(out, f'sheet{sn // 20 + 1:02d}.jpg'), quality=85)
    # silences in the narration
    import wave
    w = wave.open(os.path.join(job, 'voice.wav')); sr = w.getframerate()
    a = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    fr = int(sr * 0.02); n = len(a) // fr; rms = np.sqrt((a[:n * fr].reshape(n, fr) ** 2).mean(1))
    quiet = rms < max(1e-4, rms.max() * 10 ** (-40 / 20)); gaps, i = [], 0
    while i < n:
        if not quiet[i]: i += 1; continue
        j = i
        while j < n and quiet[j]: j += 1
        if (j - i) * 0.02 > 0.4: gaps.append([round(i * 0.02, 2), round(j * 0.02, 2)])
        i = j
    last_word = max((wd[2] for ln in lines for wd in ln.get('words', [])), default=lines[-1]['end'])
    # listed names as said
    import voice as V
    names, k = [], 0
    for ln in lines:
        for wd, s, e in ln.get('words', []):
            for tok in V.tokens(wd):
                if V.name_of(tok):
                    k += 1; p = os.path.join(out, 'names', f'{k:02d}-{tok.replace(chr(39), "")}.wav')
                    seg = a[max(0, int((s - 0.15) * sr)):int((e + 0.15) * sr)]
                    ww = wave.open(p, 'wb'); ww.setnchannels(1); ww.setsampwidth(2); ww.setframerate(sr)
                    ww.writeframes((seg * 32767).astype(np.int16).tobytes()); ww.close()
                    names.append({'word': wd, 'at': s, 'file': os.path.basename(p)})
    rep = json.load(open(os.path.join(job, 'voice_report.json'), encoding='utf-8')) if os.path.exists(os.path.join(job, 'voice_report.json')) else []
    tl = {'length': round(total, 2), 'last_word': last_word, 'after_last_word': round(total - last_word, 2),
          'end_card_at': shots.get('outro'), 'silences_over_0.4s': gaps,
          'lines': [{'n': i + 1, 'text': ln['text'], 'start': ln['start'], 'end': ln['end'], 'match': ln.get('match'),
                     'words': ln.get('words', []), 'on_screen': next((p for p in plan if p['line'] == i + 1), None),
                     'voice': rep[i] if i < len(rep) else None} for i, ln in enumerate(lines)],
          'names': names}
    json.dump(tl, open(os.path.join(out, 'timeline.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
    for fn in ('storyboard.jpg', 'plan.json', 'voice_report.json', 'shots.json', 'pronounce_review.json', 'lines.json', 'credits.json'):
        if os.path.exists(os.path.join(job, fn)): shutil.copy(os.path.join(job, fn), out)
    open(os.path.join(out, 'CHECKLIST.md'), 'w', encoding='utf-8').write(CHECK)
    probs = autocheck(job, vid, total, lines, shots, plan, gaps, last_word, rep)
    json.dump(probs, open(os.path.join(out, 'autocheck.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
    for p_ in probs: print('  CHECK ' + p_)
    print((f'REVIEW_OK' if not probs else f'REVIEW_ISSUES {len(probs)} found by the frame check;') + f' {out}: {len(ts)} frames, {len(files) and -(-len(files) // 20)} sheets, length {total:.1f}s, '
          f'{total - last_word:.2f}s after the last word, {len(gaps)} silences over 0.4s, {len(names)} names')


def autocheck(job, vid, total, lines, shots, plan, gaps, last_word, rep):
    """Checks a script can make on every frame and every word, before a person or Claude looks (Tommy, Dec 16:
    "detect EVERY FRAME for accuracy of the video and script"). Returns a list of problems, empty when it passes."""
    import make_short as M, render as R
    P = []
    story_end = float(shots.get('outro') or total)
    # 1. every frame: the picture card is never black, nearly empty or blank, and has no black bars, while a story line is said
    fw, fh = 144, 256
    r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', vid, '-vf', f'scale={fw}:{fh}', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                       capture_output=True, stdin=subprocess.DEVNULL)
    fr = np.frombuffer(r.stdout, np.uint8)
    n = len(fr) // (fw * fh); fr = fr[:n * fw * fh].reshape(n, fh, fw)
    y0, y1, x0, x1 = round(fh * 545 / 1920), round(fh * 1625 / 1920), round(fw * 30 / 1080), round(fw * 1050 / 1080)
    dark, bars, flat = [], [], []
    st = sorted((float(x[0]), x[1]) for x in shots.get('shots', []) if isinstance(x, (list, tuple)) and len(x) > 1)
    for k in range(n):
        t = k / R.FPS
        if t >= story_end - 0.1: break
        # Dec 17 (v16): on a dark-themed article page, the black under the last line is the page itself; a band there
        # counts only when it is taller than about two lines of text (v12's empty band above a paragraph was)
        minj = 14 if next((kd for t0, kd in reversed(st) if t0 <= t + 1e-6), '') == 'article' else 3
        a = fr[k, y0:y1, x0:x1].astype(np.float32)
        if a.std() < 5: dark.append(t); flat.append(t)
        elif (a > 50).mean() < 0.02 and a.mean() < 22: dark.append(t)
        rp = np.percentile(a, 99, axis=1); q = len(rp) // 3
        for b_ in (a, a[::-1]):  # a flat black band at the card's top or bottom that ends in a straight edge across the card
            pk = rp if b_ is a else rp[::-1]; j = 0
            while j < q and pk[j] < 12: j += 1
            if minj <= j < q - 3 and (b_[j + 1:j + 3].mean(0) - b_[max(0, j - 3):j - 1].mean(0) > 8).mean() > 0.6: bars.append(t); break
    # a flat black frame always counts; a faint one (a small planet on stars) only when it stays 0.8 s or more
    # (v41: 0.4 s of a small Earth on stars as a clip faded in failed a short that was otherwise right)
    for a_, b_ in spans(dark):
        if b_ - a_ >= 0.8 or any(a_ - 0.05 <= t <= b_ + 0.05 for t in flat):
            P.append(f'{a_:.1f} to {b_:.1f} s: the picture is nearly black or empty')
    for a_, b_ in spans(bars): P.append(f'{a_:.1f} to {b_:.1f} s: black bars inside the picture card')
    # 2. captions: every spoken word is on screen while it is said, and no chunk ends on an abbreviation
    ws = [(w, s_, e) for ln in lines for w, s_, e in ln.get('words', [])]
    ch = R.make_chunks(ws)
    for w, s_, e in ws:
        mid = (s_ + e) / 2
        if mid >= story_end: continue   # the outro is shown whole on the end card
        if not any(c['t0'] <= mid < c['t1'] and any(abs(x[1] - s_) < 1e-6 for x in c['words']) for c in ch):
            P.append(f'{s_:.1f} s: the word "{w}" is said but not in the caption on screen')
    for c in ch[:-1]:
        if R.ABBR.match(R.clean_word(c['words'][-1][0])): P.append(f"{c['t0']:.1f} s: a caption breaks after \"{c['words'][-1][0]}\"")
    # 3. on screen text only says what its line says
    for i, o in enumerate(shots.get('ovs', [])):
        if i >= len(lines): break
        b = {'kicker': o[2], 'headline': o[3], 'sub': o[4]}; b0 = dict(b)
        if M.fix_beats([lines[i]['text']], [b]) or b != b0:
            P.append(f"line {i + 1}: on screen text {[x for x in b0.values() if x]} says something the line does not")
    # 4. pictures: each line shows what it says, no picture held too long, no three of the same look in a row
    creds = {m['key']: m for m in (json.load(open(os.path.join(job, 'credits.json'), encoding='utf-8')) if os.path.exists(os.path.join(job, 'credits.json')) else [])}
    for p_ in plan:
        if not p_.get('match'): P.append(f"line {p_['line']}: the picture does not show what the line says ({p_.get('shows', '')[:60]})")
    runs, cur = [], None
    for p_ in plan:
        if p_.get('kind') == 'same' and cur: cur[2] = p_['t1']; continue
        cur = [p_.get('key'), p_['t0'], p_['t1'], p_['line']]; runs.append(cur)
        if p_.get('split'):   # a second picture (or a closer view) halfway through a long line
            cur[2] = p_['split'][0]; cur = [p_['split'][1] + '#2', p_['split'][0], p_['t1'], p_['line']]; runs.append(cur)
    for k, a, b, ln in runs:
        ck = creds.get((k or '').split('#')[0]) or {}
        lim = M.HOLD_LONG if ck.get('video') or M.diagram(ck) else M.HOLD_MAX
        if k and b - a > lim + 0.3: P.append(f'line {ln}: one picture stays on screen {b - a:.1f} s')
    seen = {}
    for p_ in plan:
        if p_.get('kind') in ('fit', 'vfit') and p_.get('key'):
            if p_['key'] in seen:   # a clip back at a later stretch passes only when its frames on screen look different
                q_ = seen[p_['key']]; same = True
                if p_.get('kind') == 'vfit':
                    f1 = [fr[k, y0:y1, x0:x1].astype(np.float32) for k in range(int(q_['t0'] * R.FPS) + 2, min(n, int(q_['t1'] * R.FPS)), 6)]
                    f2 = [fr[k, y0:y1, x0:x1].astype(np.float32) for k in range(int(p_['t0'] * R.FPS) + 2, min(n, int(p_['t1'] * R.FPS)), 6)]
                    corr = lambda a, b: float(np.corrcoef(a.ravel(), b.ravel())[0, 1])
                    if f1 and f2: same = max(corr(a, b) for a in f1 for b in f2) > 0.7
                if same: P.append(f"line {p_['line']}: the same picture as line {q_['line']} again")
            else: seen[p_['key']] = p_
    tt = [(p_['line'], (creds.get(p_.get('key')) or {}).get('title', '') if p_.get('kind') in ('fit', 'vfit') else '')
          for p_ in plan if p_.get('kind') != 'same']   # an article page between them breaks the run
    for (l1, a), (l2, b), (l3, c) in zip(tt, tt[1:], tt[2:]):
        if a and b and c and M.alike(a, b) and M.alike(b, c): P.append(f'lines {l1} to {l3}: three pictures in a row look the same')
    # 5. sound: no silence over 0.6 s inside, a short tail, length, every word said right
    for a, b in gaps:
        if b - a > 0.6 and b < last_word: P.append(f'{a:.1f} to {b:.1f} s: {b - a:.1f} s of silence')
    if total - last_word > 0.8: P.append(f'{total - last_word:.1f} s after the last word')
    if not 45 <= total <= 60: P.append(f'length {total:.1f} s, over a minute' if total > 60 else f'length {total:.1f} s')   # shorts stay under 60 s
    for i, v in enumerate(rep or []):
        if v and (v.get('wrong') or v.get('question_tone')): P.append(f"line {i + 1}: voice {'said ' + str(v['wrong']) + ' wrong' if v.get('wrong') else 'sounds like a question'}")
    checked = {v.get('line') for v in rep or [] if v}   # Dec 17: a line every word of which passed the voice check is
    for ln in lines:                                   # fine; a low overall score there is a name heard as two words
        if ln.get('text') in checked: continue
        if abs(float(ln.get('match') or 1) - 1) > 0.15: P.append(f"line: the voice does not match the script: {ln['text'][:60]}")
    # 6. facts: numbers from the source, no opinions
    src = (json.load(open(os.path.join(job, 'source.json'), encoding='utf-8')) if os.path.exists(os.path.join(job, 'source.json')) else {}).get('body', '')
    if src:
        for i, ln in enumerate(lines):
            t = ln['text']
            if t.strip() == M.OUTRO: continue
            if not M.writer.numbers_ok(t, src): P.append(f'line {i + 1}: a number not in the source article')
            if not M.writer.opinion_free(t, src) or M.VIEW.search(t): P.append(f'line {i + 1}: an opinion or hype word')
    return P


def spans(ts, gap=0.2):
    out = []
    for t in ts:
        if out and t - out[-1][1] <= gap: out[-1][1] = t
        else: out.append([t, t])
    return [(a, b) for a, b in out if b - a >= 0.1]


if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit(__doc__)
    run(sys.argv[1])
