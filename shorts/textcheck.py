#!/usr/bin/env python3
"""Finds pictures and video frames that show text (slates, title cards, captions, contact info, web addresses),
so a short never shows them. Script only: numpy + Pillow, no model, no install.

  python shorts/textcheck.py FILE [FILE ...]      prints TEXT or CLEAN per file (videos: clean time ranges)

How it works: text is rows of small, high contrast strokes. For each row the picture is cut into short windows and
the strokes counted; a text line is a horizontal run of busy windows that is a few pixels tall with quiet rows
above and below (the gap between lines). Busy textures (trees, rock, lattice towers) are busy in every row, so
they make tall blocks, not thin lines, and don't count.
"""
import json, os, subprocess, sys
import numpy as np
from PIL import Image

WORK_W = 640


def _box_mean(a, k):
    """Mean over a k x k box (integral image), same size as a."""
    p = k // 2; a = np.pad(a, p + 1, mode='edge').astype(np.float64)
    c = a.cumsum(0).cumsum(1)
    s = c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]
    return (s / (k * k))[:a.shape[0] - 2 * p - 1 - (k - 1) + p * 2, :][:, :a.shape[1] - 2 * p - 1 - (k - 1) + p * 2][:a.shape[0], :a.shape[1]]


def _gray(im, W=WORK_W):
    if not isinstance(im, Image.Image): im = Image.fromarray(np.asarray(im).astype(np.uint8))
    im = im.convert('L'); w, h = im.size
    if w != W: im = im.resize((W, max(8, round(h * W / w))), Image.BILINEAR)
    return np.asarray(im).astype(np.float32)


def _runs(row):
    """Longest run of True in a 1-D bool array, and where it is."""
    if not row.any(): return 0, 0, 0
    d = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
    st, en = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
    i = int(np.argmax(en - st)); return int(en[i] - st[i]), int(st[i]), int(en[i])


def _close(m, gap):
    """Fill gaps up to `gap` px along each row (spaces between words)."""
    c = np.concatenate([np.zeros((m.shape[0], 1), np.int32), np.cumsum(m, 1, dtype=np.int32)], 1)
    w = m.shape[1]; lo = np.clip(np.arange(w) - gap, 0, w); hi = np.clip(np.arange(w) + gap + 1, 0, w)
    left = (c[:, np.arange(w) + 1] - c[:, lo]) > 0; right = (c[:, hi] - c[:, np.arange(w)]) > 0
    return m | (left & right)


def text_lines(im, big=False):
    """Text lines found in a picture: list of (y0, y1, x0, x1) at 640 px width. big=True also looks at half size,
    which catches big bold title text (thick strokes, few edges at full size) but also some leaves and grilles,
    so it is used for video frames, where a clip with a doubtful frame is simply not used."""
    return _merge(_lines(im, WORK_W, 1) + (_lines(im, WORK_W // 2, 2) if big else []))


def _lines(im, W, f):
    g = _gray(im, W); h, w = g.shape; RUN = 64 // f
    mean = _box_mean(g, 31)[:h, :w]
    found = []
    for s in ((g - mean) > 24, (mean - g) > 24):  # light text on dark, dark text on light
        t = (s[:, 1:] != s[:, :-1]).astype(np.float32)  # stroke edges along each row
        k = 24; c = np.concatenate([np.zeros((h, 1), np.float32), np.cumsum(t, 1)], 1)
        dens = np.zeros((h, w), np.float32); dens[:, k // 2:k // 2 + c.shape[1] - k] = (c[:, k:] - c[:, :-k]) / k
        m = _close(dens >= 0.16, 10)
        cov = m.mean(1)
        runs = [_runs(m[y]) for y in range(h)]
        rowok = np.array([r[0] >= RUN for r in runs])
        y = 0
        while y < h:
            if not rowok[y]: y += 1; continue
            y0 = y
            while y < h and rowok[y]: y += 1
            y1 = y; bh = y1 - y0
            if not 5 <= bh <= 56: continue
            x0 = int(np.median([runs[r][1] for r in range(y0, y1)])); x1 = int(np.median([runs[r][2] for r in range(y0, y1)]))
            if x1 - x0 < RUN: continue
            # quiet rows just above and below the line (the space between text lines)
            above = m[max(0, y0 - 7):max(0, y0 - 2), x0:x1]; below = m[min(h, y1 + 2):min(h, y1 + 7), x0:x1]
            q = [a.mean() for a in (above, below) if a.size]
            if q and max(q) > 0.35: continue
            # strokes inside the line: letters fill a fair share of the line but not all of it
            fill = s[y0:y1, x0:x1].mean()
            if not 0.08 <= fill <= 0.65: continue
            found.append((y0 * f, y1 * f, x0 * f, x1 * f))
    return found


def _merge(ls):
    out = []
    for b in sorted(ls):
        if out and b[0] <= out[-1][1] + 2 and min(b[3], out[-1][3]) > max(b[2], out[-1][2]):
            a = out[-1]; out[-1] = (a[0], max(a[1], b[1]), min(a[2], b[2]), max(a[3], b[3]))
        else: out.append(b)
    return out


def _block(ls):
    """Two text lines one under the other, lined up (a caption, a title over a subtitle, a column of labels). Rock,
    soil and solar panels give short lines scattered over the picture, not stacked ones (Dec 17: Pioneer Venus,
    Aldrin on the Moon and comet 67P were all dropped as text)."""
    ls = sorted(ls)
    for i, a in enumerate(ls):
        for b in ls[i + 1:]:
            h = max(a[1] - a[0], b[1] - b[0]); dy = b[0] - a[1]
            if dy > 2.5 * h: break
            if dy < -2: continue
            ov = min(a[3], b[3]) - max(a[2], b[2])
            if abs(a[2] - b[2]) <= 16 or ov >= 0.5 * min(a[3] - a[2], b[3] - b[2]): return True
    return False


def _two_tone(g, b):
    """How cleanly a line's pixels split into two tones (0 to 1): letters on a plain ground split at 0.9 or more;
    rock, soil, trees and spacecraft parts that only look like a line split at 0.6 to 0.8 (Dec 17 tests)."""
    y0, y1, x0, x1 = b; p = g[max(0, y0 - 2):y1 + 2, x0:x1].ravel()
    if p.size < 20: return 0.0
    t = float(p.var()) + 1e-9; best = 0.0
    for th in np.linspace(p.min() + 1, p.max() - 1, 40):
        a = p[p <= th]; c = p[p > th]
        if len(a) < 3 or len(c) < 3: continue
        best = max(best, len(a) * len(c) / p.size ** 2 * float(a.mean() - c.mean()) ** 2)
    return best / t


def has_text(im, strict=False, still=False):
    """True when the picture shows real text: two or more text lines, or one line across almost a third of the width
    (a title or a web address). strict (video frames): big text too, and one line across a fifth of the width."""
    # still (a picture, not a video frame): the lines must stack into a block, or one must be long
    if still:   # only lines that are two clean tones, like letters, count in a picture
        g = _gray(im)
        keep = lambda ls: [b for b in ls if _two_tone(g, b) >= 0.85]
    else: keep = lambda ls: ls
    found = lambda ls: (_block(keep(ls)) if still else len(ls) >= 2) or any(x1 - x0 >= (0.2 if strict else 0.3) * WORK_W
                                                                            for _, _, x0, x1 in keep(ls))
    if found(text_lines(im, big=strict)): return True
    if not strict: return False
    # very big title letters have so few edges at working size that they are only seen softened (as a thumbnail)
    if not isinstance(im, Image.Image): im = Image.fromarray(np.asarray(im).astype(np.uint8))
    w, h = im.size
    return found(text_lines(im.resize((360, max(8, round(h * 360 / w))), Image.BILINEAR), big=True))


def video_clean(path, scan=60, step=0.5):
    """Seconds of a video with no text on screen: list of [start, end], longest first. Samples two frames a second."""
    o = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                        '-of', 'csv=p=0', path], capture_output=True, text=True).stdout.strip().split(',')
    vw, vh = int(o[0]), int(o[1]); fh = max(8, round(vh * WORK_W / vw)) // 2 * 2
    r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-t', str(scan), '-i', path, '-vf',
                        f'fps={1 / step},scale={WORK_W}:{fh}', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                       capture_output=True, stdin=subprocess.DEVNULL)
    n = len(r.stdout) // (WORK_W * fh)
    fr = np.frombuffer(r.stdout[:n * WORK_W * fh], np.uint8).reshape(n, fh, WORK_W) if n else []
    ok = [not has_text(Image.fromarray(f), strict=True) and f.std() > 12 for f in fr]  # also skips black and blank frames
    out, i = [], 0
    while i < len(ok):
        if not ok[i]: i += 1; continue
        j = i
        while j < len(ok) and ok[j]: j += 1
        # a frame stands for the second around it; keep half a second clear of any text frame
        out.append([round(i * step + (0.5 if i else 0), 2), round(j * step - (0.5 if j < len(ok) else 0), 2)]); i = j
    return sorted([o for o in out if o[1] - o[0] >= 2], key=lambda o: o[0] - o[1])


if __name__ == '__main__':
    for f in sys.argv[1:]:
        if f.lower().endswith(('.mp4', '.webm', '.mov')): print(f, 'CLEAN' if (c := video_clean(f)) else 'TEXT', json.dumps(c))
        else:
            ls = text_lines(Image.open(f))
            print(f, 'TEXT' if has_text(Image.open(f)) else 'CLEAN', len(ls))
