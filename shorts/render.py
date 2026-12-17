#!/usr/bin/env python3
"""SciVigil Shorts template v2: one fixed look, only the content changes.

Run from a job folder (or pass it):  python render.py [JOB_DIR] [--frames 0.5,3,18] [--cpu] [--workers N]
Job folder holds:
  shots.json   {dur, topic, source, shots, ovs, labels, quotes?}   (written by script, never by hand)
  timing.json  word timings from voice.py (captions come from it)
  mix.wav      voice + music bed
  img/<key>.jpg, vid/*.mp4
Output: final.mp4 (1080x1920, 30 fps). --frames writes preview PNGs instead.

Layout (YouTube Shorts / TikTok safe zones: top bar < 150 px, right rail x > 900 for y 1000-1700,
title and channel overlay y > 1560):
  brand bar   y 150    SCIVIGIL wordmark + topic pill
  headline    y 230-520 kicker, headline (1 or 2 lines, auto fit), subline, sized to end above the card
  media card  y 540-1630, 1040 wide, every picture and landscape clip sits here, so headline text never covers a face
  captions    small, right-aligned at x 940, y ~1690, 1 to 3 words, active word orange
  credit      y 1790   small, centered, cut at word boundaries
  end card    last 2.2 s: wordmark, tagline, source
Shots: fit [t, 'fit', key, z0, z1] picture in the media card (whole picture, at most a 10% crop, blurred copy around it),
       vfit [t, 'vfit', vid/file, start] clip in the media card (same rule), fact [t, 'fact', value, label] SciVigil fact
       card (old jobs), quote [t, 'quote', None, sentence, spoken part, source, date] article quote card in the media
       card. img / vid (full screen) are kept for old jobs only.
"""
import contextlib, json, os, re, subprocess, sys, time
from collections import deque
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

W, H, FPS = 1080, 1920, 30
HERE = os.path.dirname(os.path.abspath(__file__))
ORANGE, WHITE, INK, NAVY = (255, 106, 0), (255, 248, 240), (12, 12, 16), (10, 16, 36)
SAFE_L, SAFE_R = 70, 1010
CAP_Y, CREDIT_Y, BRAND_Y, HEAD_Y = 1690, 1790, 150, 232
HEAD_BOTTOM = 505  # kicker, headline and subline always end above the media card
CAP_R, CAP_SIZE, CAP_MAXW = 940, 44, 600  # small captions at the bottom right, above the credit line at the bottom edge (Tommy, Dec 15)
END_CARD = 0.5  # seconds after the last spoken word (Tommy: no dead seconds at the end)
MEDIA_Y, MEDIA_H, MEDIA_W = 1085, 1090, 1040  # media card fills the middle, y 540-1630, under the headline, above captions (Tommy, Dec 15)
TOPIC_NAMES = {'space': 'SPACE', 'science': 'SCIENCE', 'ai': 'AI', 'robots': 'ROBOTICS', 'robotics': 'ROBOTICS'}

# ------------------------------------------------------------------ fonts
_F = {}


def font(weight, size):
    """weight: black | xbold | bold | semi | medium. Bundled Inter Display (OFL) first."""
    k = (weight, size)
    if k in _F: return _F[k]
    names = {'black': 'InterDisplay-Black', 'xbold': 'InterDisplay-ExtraBold', 'bold': 'InterDisplay-Bold',
             'semi': 'InterDisplay-SemiBold', 'medium': 'Inter-Medium'}[weight]
    for p in (os.path.join(HERE, 'fonts', names + '.otf'), os.path.join('fonts', names + '.otf'),
              f'/usr/share/fonts/opentype/inter/{names}.otf'):
        if os.path.exists(p):
            _F[k] = ImageFont.truetype(p, size); return _F[k]
    f = ImageFont.truetype('fonts/Inter.ttf', size)  # PC's variable Inter
    try: f.set_variation_by_axes([32, {'black': 900, 'xbold': 800, 'bold': 700, 'semi': 600, 'medium': 500}[weight]])
    except Exception: pass
    _F[k] = f; return f


def spaced(s, n=1): return (' ' * n).join(s)


def caps(s):
    """Upper case, but keep acronym plurals (OTVs, CPUs, LLMs) with a small s."""
    return ' '.join(t if re.fullmatch(r"[^\w]*[A-Z0-9]{2,}s[^\w]*", t) else t.upper() for t in str(s).split(' '))


def wrap(d, text, f, maxw, maxlines):
    words, lines = text.split(), ['']
    for w in words:
        t = (lines[-1] + ' ' + w).strip()
        if d.textlength(t, font=f) <= maxw or not lines[-1]: lines[-1] = t
        else: lines.append(w)
    return lines if len(lines) <= maxlines else None


def fit_text(d, text, weight, start, minsize, maxw, maxlines):
    s = start
    while s >= minsize:
        f = font(weight, s); ls = wrap(d, text, f, maxw, maxlines)
        if ls and all(d.textlength(l, font=f) <= maxw for l in ls): return f, ls, s
        s -= 4
    f = font(weight, minsize); return f, wrap(d, text, f, maxw, 99) or [text], minsize


# ------------------------------------------------------------------ media
ease = lambda p: p * p * (3 - 2 * p)
IM, BG, VID = {}, {}, {}


class Job:
    def __init__(self, d):
        self.dir = d
        self.cfg = json.load(open(os.path.join(d, 'shots.json'), encoding='utf-8'))
        self.dur_voice = float(self.cfg['dur'])
        self.dur = self.dur_voice + END_CARD
        self.shots = [tuple(s) if isinstance(s, list) else s for s in self.cfg['shots']]
        self.ovs = self.cfg.get('ovs', [])
        self.end_t = float(self.cfg.get('outro') or self.dur_voice)  # end card comes up as the outro line starts
        self.labels = self.cfg.get('labels', [])
        self.topic = TOPIC_NAMES.get(str(self.cfg.get('topic', 'science')).lower(), str(self.cfg.get('topic', 'SCIENCE')).upper())
        self.source = self.cfg.get('source', '')
        tp = os.path.join(d, 'timing.json')
        self.words = []
        if os.path.exists(tp):
            for ln in json.load(open(tp, encoding='utf-8')).get('lines', []):
                for w, s, e in ln.get('words', []): self.words.append((w, float(s), float(e)))
        self.chunks = make_chunks(self.words)

    def p(self, *a): return os.path.join(self.dir, *a)


def img(job, k):
    if k not in IM:
        for ext in ('.jpg', '.png', '.jpeg', '.webp', ''):
            p = job.p('img', k + ext)
            if os.path.exists(p):
                im = Image.open(p).convert('RGB'); iw, ih = im.size
                # Shrink big sources once: resampling a 4000 px photo every frame is the slowest step of a render.
                bw = ih * 9 / 16 if iw / ih > 9 / 16 else iw
                f = min(1.0, 1.35 * W / bw, 2600 / max(iw, ih) if max(iw, ih) > 2600 else 1.0)
                if f < 0.98: im = im.resize((max(1, round(iw * f)), max(1, round(ih * f))), Image.LANCZOS)
                IM[k] = lift_dark(trim_dark(im)); break
        else: raise SystemExit(f'missing image img/{k}.jpg')
    return IM[k]


def trim_dark(im):
    """A picture that is mostly empty black (the L2 orbit diagram: a sun dot and two thin rings, Dec 16) is cut to
    the part that has something in it, so the thing fills the card. Star fields keep their size."""
    L = np.asarray(im.convert('L').resize((320, max(1, round(320 * im.size[1] / im.size[0])))))
    g = L > 40
    gh, gw = g.shape
    rows = np.where(g.sum(1) > max(1, gw * 0.004))[0]; cols = np.where(g.sum(0) > max(1, gh * 0.004))[0]
    if not len(rows) or not len(cols): return im
    x0, x1, y0, y1 = cols[0], cols[-1] + 1, rows[0], rows[-1] + 1
    if (x1 - x0) * (y1 - y0) > 0.55 * gw * gh:
        # big content: only cut flat black bars (letterbox) off the edges
        r_ = np.where(L.max(1) > 18)[0]; c_ = np.where(L.max(0) > 18)[0]
        if not len(r_) or not len(c_): return im
        x0, x1, y0, y1 = c_[0], c_[-1] + 1, r_[0], r_[-1] + 1
        if (x1 - x0) * (y1 - y0) > 0.97 * gw * gh: return im
        px = py = 0
    else:  # a thing on black (a 3D model, an orbit diagram): cut to it, so it fills the card (Dec 16 frames)
        px, py = 0.12 * (x1 - x0) + 4, 0.12 * (y1 - y0) + 4
    f = im.size[0] / gw
    box = (max(0, (x0 - px) * f), max(0, (y0 - py) * f), min(im.size[0], (x1 + px) * f), min(im.size[1], (y1 + py) * f))
    return im.crop(tuple(int(v) for v in box))


def lift_dark(im):
    """A dark picture (the L2 diagram's faint sun and rings, Dec 16) is brightened so its brightest parts reach near
    white. Bright pictures are left as they are."""
    a = np.asarray(im).astype(np.float32); lum = a.mean(2)
    if lum.mean() > 45: return im
    top = np.percentile(lum, 99.7)
    if top < 8: return im
    f = min(3.0, 235 / top)
    if f < 1.15: return im
    a = 255 * (np.clip(a * f, 0, 255) / 255) ** 0.85
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def content_box(f, ss, dur, vw, vh):
    """Where a clip's picture is: cuts letterbox bars, and a thing on black (a turning 3D model) is cut to the
    part it moves through, with room around it, so it fills the card (Dec 16 frames)."""
    r = subprocess.run(['ffmpeg', '-hide_banner', '-ss', f'{ss:.2f}', '-t', f'{max(1.0, dur):.2f}', '-i', f,
                        '-vf', 'fps=4,cropdetect=limit=0.09:round=2:reset=0', '-f', 'null', '-'],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    m = re.findall(r'crop=(\d+):(\d+):(\d+):(\d+)', r.stderr)
    if not m: return 0, 0, vw, vh
    w, h, x, y = map(int, m[-1])
    if w <= 0 or h <= 0 or w * h > 0.97 * vw * vh: return 0, 0, vw, vh
    if w * h < 0.55 * vw * vh:
        px, py = int(0.12 * w) + 4, int(0.12 * h) + 4
        x, y = max(0, x - px), max(0, y - py); w, h = min(vw - x, w + 2 * px), min(vh - y, h + 2 * py)
    return x, y, w // 2 * 2, h // 2 * 2


def blur_fill(im, key, bright=0.55):
    if key is not None and key in BG: return BG[key]
    iw, ih = im.size; bw, bh = (ih * 9 / 16, ih) if iw / ih > 9 / 16 else (iw, iw * 16 / 9)
    x0, y0 = (iw - bw) / 2, (ih - bh) / 2
    b = im.resize((270, 480), Image.BILINEAR, box=_cl(im, (x0, y0, x0 + bw, y0 + bh))).filter(ImageFilter.GaussianBlur(10))
    b = np.asarray(b.resize((W, H), Image.BILINEAR)).astype(np.float32) * bright
    if key is not None: BG[key] = b
    return b


_MASK = {}
_SHADOW = {}


def round_mask(w, h, r=28):
    if (w, h) not in _MASK:
        m = Image.new('L', (w, h), 0); ImageDraw.Draw(m).rounded_rectangle((0, 0, w - 1, h - 1), r, fill=255)
        _MASK[(w, h)] = (np.asarray(m).astype(np.float32) / 255)[..., None]
    return _MASK[(w, h)]


def card(bg, fg, y):
    """Paste fg (float array) as a rounded card with a soft shadow, centered at row y."""
    fh, fw = fg.shape[:2]; x = (W - fw) // 2; y = int(max(0, min(H - fh, y - fh // 2)))
    if (fw, fh, y) not in _SHADOW:  # same card size and place every frame of a shot: blur the shadow once
        sh = np.zeros((H, W), np.float32); sh[y + 18:y + fh + 18, x + 6:x + fw - 6] = 1
        sh = np.asarray(Image.fromarray((sh * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(22))).astype(np.float32) / 255
        _SHADOW[(fw, fh, y)] = (1 - 0.55 * sh)[..., None]
    bg *= _SHADOW[(fw, fh, y)]
    m = round_mask(fw, fh); reg = bg[y:y + fh, x:x + fw]; bg[y:y + fh, x:x + fw] = reg * (1 - m) + fg * m
    return bg



def _cl(im, b):
    """A resize box kept inside the picture (Dec 16: a pan rounded 1 px past the edge and stopped a render)."""
    iw, ih = im.size; x0, y0, x1, y1 = (float(v) for v in b)
    x0 = min(max(x0, 0.0), iw - 1.0); y0 = min(max(y0, 0.0), ih - 1.0)
    return (x0, y0, min(max(x1, x0 + 1.0), float(iw)), min(max(y1, y0 + 1.0), float(ih)))

def cover(im, c, z):
    iw, ih = im.size; bw, bh = (ih * 9 / 16, ih) if iw / ih > 9 / 16 else (iw, iw * 16 / 9)
    w, h = bw / z, bh / z; cx, cy = c[0] * iw, c[1] * ih
    x0 = min(max(cx - w / 2, 0), iw - w); y0 = min(max(cy - h / 2, 0), ih - h)
    return np.asarray(im.resize((W, H), Image.BICUBIC, box=_cl(im, (x0, y0, x0 + w, y0 + h)))).astype(np.float32)


def probe(f):
    o = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                        '-of', 'csv=p=0', f], capture_output=True, text=True).stdout
    return tuple(map(int, o.strip().split(',')[:2]))


def to_fps(f):
    """The filter that brings a clip to the video's rate. A 24 or 25 fps clip taken to 30 by repeating frames stutters
    on a slow turn (Dec 16), so its frames are blended in between instead."""
    o = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=r_frame_rate',
                        '-of', 'csv=p=0', f], capture_output=True, text=True).stdout.strip()
    try: a, b = (o.split('/') + ['1'])[:2]; r = float(a) / float(b)
    except Exception: r = 0
    return f'framerate=fps={FPS}' if 20 <= r < FPS - 1 else f'fps={FPS}'


class Clip:
    """Streams a video clip frame by frame (never loads it whole). A jump back or far ahead reopens it at that
    spot, so render workers can each start mid-clip."""
    def __init__(self, path, ss, n, vf, w, h):
        self.path, self.ss, self.n, self.vf = path, ss, n, vf
        self.w, self.h, self.p, self.last = w, h, None, None
        self._open(0)

    def _open(self, k):
        if self.p:
            with contextlib.suppress(Exception): self.p.kill()
        self.i, self.last = k - 1, None
        # Dec 16 (Tommy saw jitter): a render worker or a jump that opens the clip mid-shot keeps the pan where it was
        vf = self.vf.replace('@T@', f'(t+{k / FPS:.4f})')
        self.p = subprocess.Popen(['ffmpeg', '-loglevel', 'error', '-ss', f'{self.ss + k / FPS:.3f}', '-i', self.path,
                                   '-frames:v', str(max(1, self.n - k)), '-vf', vf, '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)

    def get(self, k):
        if k < self.i or k > self.i + 45: self._open(k)
        while self.i < k:
            b = self.p.stdout.read(self.w * self.h * 3)
            if len(b) < self.w * self.h * 3: break
            self.last = np.frombuffer(b, np.uint8).reshape(self.h, self.w, 3); self.i += 1
        return self.last


MAX_CROP = 0.10  # never cut more than a tenth off a picture's long side; the rest shows on a blurred copy (Tommy, Dec 15)


def keep_crop(iw, ih):
    """The part of a picture or clip that is shown: the whole frame, or at most MAX_CROP cut from its long side
    toward the card's shape. Returns (w, h, x, y); tall pictures keep their upper part (faces)."""
    A = MEDIA_W / MEDIA_H; a = iw / ih
    if a > A: cw, ch = max(ih * A, iw * (1 - MAX_CROP)), ih
    else: cw, ch = iw, max(iw / A, ih * (1 - MAX_CROP))
    cw, ch = int(cw) // 2 * 2, int(ch) // 2 * 2
    return cw, ch, (iw - cw) // 2, int((ih - ch) * (0.35 if ch < ih else 0.5))


def gray_small(im, w=192):
    L = im.convert('L')
    return np.asarray(L.resize((w, max(2, round(w * L.size[1] / L.size[0])))), np.float32)


def smart_box(g, iw, ih):
    """The part of a picture or clip that goes in the card (Dec 16 frames: black bars and things floating small on
    black). g is a small gray copy (for a clip, the brightest of its frames). Letterbox bars are cut; then, where the
    picture is a thing on empty black, the view closes in on the thing toward the card's shape, cutting only empty
    black (never more than 2.2x). Anything else keeps the old rule: whole picture, at most MAX_CROP off the long side.
    Returns (w, h, x, y) in full pixels."""
    gh, gw = g.shape; s = iw / gw; A = MEDIA_W / MEDIA_H
    r_ = np.where(np.percentile(g, 98, axis=1) > 24)[0]; c_ = np.where(np.percentile(g, 98, axis=0) > 24)[0]
    if not len(r_) or not len(c_): return keep_crop(iw, ih)
    by0, by1, bx0, bx1 = r_[0], r_[-1] + 1, c_[0], c_[-1] + 1
    if by1 - by0 < 0.6 * gh: by0, by1 = 0, gh   # not bars: a thing on black (handled below)
    if bx1 - bx0 < 0.6 * gw: bx0, bx1 = 0, gw
    sub = g[by0:by1, bx0:bx1] > 40
    rr = np.where(sub.sum(1) > max(1, sub.shape[1] * 0.004))[0]; cc = np.where(sub.sum(0) > max(1, sub.shape[0] * 0.004))[0]
    bw, bh = bx1 - bx0, by1 - by0
    if not len(rr) or not len(cc) or ((rr[-1] + 1 - rr[0]) >= 0.9 * bh and (cc[-1] + 1 - cc[0]) >= 0.9 * bw):
        if bw >= 0.97 * gw and bh >= 0.97 * gh: return keep_crop(iw, ih)
        cw, ch, x, y = keep_crop(bw * s, bh * s)   # bars cut, then the usual small crop
        return cw, ch, int(bx0 * s) + x, int(by0 * s) + y
    cy0, cy1, cx0, cx1 = by0 + rr[0], by0 + rr[-1] + 1, bx0 + cc[0], bx0 + cc[-1] + 1
    w, h = (cx1 - cx0) * 1.16 + 2, (cy1 - cy0) * 1.16 + 2
    w, h = max(w, h * A, bw / 2.2, bh * A / 2.2), 0
    h = w / A
    if w > bw: w = bw
    if h > bh: h = bh
    mx, my = (cx0 + cx1) / 2, (cy0 + cy1) / 2
    x = min(max(mx - w / 2, bx0), bx1 - w); y = min(max(my - h / 2, by0), by1 - h)
    W2, H2 = int(w * s) // 2 * 2, int(h * s) // 2 * 2
    return max(2, W2), max(2, H2), int(x * s), int(y * s)


def clip_box(f, ss, dur, vw, vh):
    """smart_box for a clip, from its frames over the shot (the brightest value each pixel reaches)."""
    gw = 192; gh = max(2, round(gw * vh / vw / 2) * 2)
    r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-ss', f'{ss:.2f}', '-t', f'{max(1.0, dur):.2f}', '-i', f,
                        '-vf', f'fps=3,scale={gw}:{gh},format=gray', '-f', 'rawvideo', '-'], capture_output=True, stdin=subprocess.DEVNULL)
    a = np.frombuffer(r.stdout, np.uint8)
    n = len(a) // (gw * gh)
    if not n: return keep_crop(vw, vh)
    g = a[:n * gw * gh].reshape(n, gh, gw).max(0).astype(np.float32)
    return fill_box(g, vw, vh, clip=True)


def fill_box(g, iw, ih, clip=False):
    """The card is always filled (Dec 16: a 16:9 clip in the card left dark blurred bands above and below it).
    Start from smart_box (bars cut, a thing on black closed in on), then take a window of the card's shape inside it,
    placed where the picture's detail is. Detail wider than the window is shown by a slow pan across it.
    Returns (w, h, x0, y0, x1, y1) in full pixels: the window moves from (x0, y0) to (x1, y1) over the shot."""
    A = MEDIA_W / MEDIA_H; gh, gw = g.shape; s = iw / gw
    bw, bh, bx, by = smart_box(g, iw, ih)
    r_ = np.where(np.percentile(g, 98, axis=1) > 24)[0]; c_ = np.where(np.percentile(g, 98, axis=0) > 24)[0]
    if len(r_) and len(c_) and r_[-1] + 1 - r_[0] >= 0.6 * gh and c_[-1] + 1 - c_[0] >= 0.6 * gw:   # letterbox bars cut
        Bx, By, Bw, Bh = c_[0] * s, r_[0] * s, (c_[-1] + 1 - c_[0]) * s, (r_[-1] + 1 - r_[0]) * s
    else: Bx, By, Bw, Bh = 0, 0, iw, ih
    sub0 = g[int(By / s):max(int(By / s) + 1, int((By + Bh) / s)), int(Bx / s):max(int(Bx / s) + 1, int((Bx + Bw) / s))]
    hist = np.bincount(np.clip(sub0, 0, 255).astype(int).ravel(), minlength=256); mo = int(hist.argmax())
    flat = hist[max(0, mo - 8):mo + 9].sum() / max(1, sub0.size) > 0.45   # a thing or diagram on a plain background
    if flat and sub0.shape[0] > 20 and sub0.shape[1] > 20:   # ... but a star field (Roman's LEDA galaxy, Dec 16) has stars right to
        bh_, bw_ = max(2, sub0.shape[0] // 16), max(2, sub0.shape[1] // 16)   # every edge: it fills the card like any scene
        bands = [sub0[:bh_], sub0[-bh_:], sub0[:, :bw_], sub0[:, -bw_:]]
        if all((b_ > mo + 40).mean() > 0.002 for b_ in bands): flat = False
    if clip and not flat and sub0.shape[0] > 8 and sub0.shape[1] > 8:   # a model turning on black (Roman 360): its brightest frame fills
        edges = [sub0[:2], sub0[-2:], sub0[:, :2], sub0[:, -2:]]   # the frame, but every edge stays black: shown whole, not cut (Dec 16
        flat = max(float(np.percentile(e, 75)) for e in edges) < 26   # frames); a lit edge (Beauty Pass) means a scene, which fills the card
    wide_dark = flat and Bw / Bh > A * 2.2   # a wide diagram (Roman's path to L2): a wider view that pans across it
    if flat and not wide_dark:   # shown whole (Dec 16: models and diagrams cut at the card's edge), on its own background color
        return int(Bw) // 2 * 2, int(Bh) // 2 * 2, int(Bx), int(By), int(Bx), int(By), True
    if wide_dark: bw, bh, bx, by = int(Bw), int(Bh), int(Bx), int(By)
    if wide_dark: w, h = min(bw, bh * A * 1.9), bh
    elif bw / bh > A: w, h = bh * A, bh
    else: w, h = bw, bw / A
    w, h = int(w) // 2 * 2, int(h) // 2 * 2
    sub = g[int(by / s):max(int(by / s) + 1, int((by + bh) / s)), int(bx / s):max(int(bx / s) + 1, int((bx + bw) / s))]
    gy, gx = np.abs(np.diff(sub, axis=0)), np.abs(np.diff(sub, axis=1))
    det = np.zeros_like(sub); det[1:, :] += gy; det[:, 1:] += gx; det += np.where(sub > 40, sub / 4, 0)
    if w < bw - 2:   # wider than the card: find where the detail is, left to right
        e = det.sum(0); e = e / max(e.sum(), 1e-6); c = np.cumsum(e)
        ww = w / s
        lo, hi = np.searchsorted(c, 0.03), np.searchsorted(c, 0.98)
        if hi - lo <= ww * 1.05:   # the detail fits the window: hold on it
            x0 = x1 = bx + min(max(((lo + hi) / 2 - ww / 2) * s, 0), bw - w)
        else:                      # pan from its left part to its right part, no further than the detail goes
            x0 = bx + min(max(lo * s - 0.06 * w, 0), bw - w); x1 = bx + min(max(hi * s - w + 0.08 * w, 0), bw - w)
        return w, h, int(x0), int(by), int(x1), int(by), wide_dark
    e = det.sum(1); e = e / max(e.sum(), 1e-6); c = np.cumsum(e); hh = h / s
    lo, hi = np.searchsorted(c, 0.06), np.searchsorted(c, 0.94)
    mid = (lo + hi) / 2 if hi - lo <= hh else lo + hh * 0.45   # tall detail: keep its upper part (faces, rockets' tops)
    y = by + min(max((mid - hh / 2) * s, 0), bh - h)
    return w, h, int(bx), int(y), int(bx), int(y), wide_dark


_INNER = {}
PADV = {}
_PADC = {}


def pad_color(im, box):
    """The picture's own background color (the median of its border), so the card around a whole picture is seamless."""
    k = (id(im), tuple(int(v) for v in box))
    if k not in _PADC:
        a = np.asarray(im.crop(tuple(int(v) for v in box)).resize((64, 64))).astype(np.float32)
        ring = np.concatenate([a[:3].reshape(-1, 3), a[-3:].reshape(-1, 3), a[:, :3].reshape(-1, 3), a[:, -3:].reshape(-1, 3)])
        _PADC[k] = np.median(ring, 0)
    return _PADC[k]


def card_image(im, k, z=1.0, p=0.0):
    """The media card, always filled: a window of the card's shape where the picture's detail is, a slow push in,
    and a slow pan across a picture whose detail is wider than the card."""
    if k not in _INNER: _INNER[k] = fill_box(gray_small(im), *im.size)
    w, h, x0, y0, x1, y1, pad = _INNER[k]
    x, y = x0 + (x1 - x0) * p, y0 + (y1 - y0) * p
    w2, h2 = w / z, h / z; x2, y2 = x + (w - w2) / 2, y + (h - h2) / 2
    if not pad: return np.asarray(im.resize((MEDIA_W, MEDIA_H), Image.BICUBIC, box=_cl(im, (x2, y2, x2 + w2, y2 + h2)))).astype(np.float32)
    sc = min(MEDIA_W / w2, MEDIA_H / h2); fw, fh = max(2, round(w2 * sc)), max(2, round(h2 * sc))
    out = np.empty((MEDIA_H, MEDIA_W, 3), np.float32); out[:] = pad_color(im, (x, y, x + w, y + h)); ox, oy = (MEDIA_W - fw) // 2, (MEDIA_H - fh) // 2
    out[oy:oy + fh, ox:ox + fw] = np.asarray(im.resize((fw, fh), Image.BICUBIC, box=_cl(im, (x2, y2, x2 + w2, y2 + h2))))
    return out


_FACT = {}


def fact_panel(job, value, label):
    """SciVigil fact card for a line with no fitting picture: navy panel, faint orbit lines and dot grid,
    the line's date or number large, its label in orange. Same look every time; only the words change."""
    key = (value, label, job.topic)
    if key in _FACT: return _FACT[key]
    pw, ph = MEDIA_W, MEDIA_H
    y = np.linspace(0, 1, ph)[:, None, None]; x = np.linspace(0, 1, pw)[None, :, None]
    top, bottom = np.array([22, 30, 62], np.float32), np.array([9, 13, 30], np.float32)
    arr = top * (1 - y) + bottom * y + 18 * np.exp(-((x - 0.8) ** 2 + (y - 0.15) ** 2) / 0.08) * np.array([1.0, 0.45, 0.1])
    pan = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).convert('RGBA')
    ov = Image.new('RGBA', (pw, ph)); d = ImageDraw.Draw(ov)
    for gx in range(40, pw, 52):
        for gy in range(40, ph, 52): d.ellipse((gx - 1.5, gy - 1.5, gx + 1.5, gy + 1.5), fill=(255, 255, 255, 22))
    cx, cy = int(pw * 0.86), int(ph * 0.12)
    for r in (260, 420, 600, 800):
        d.ellipse((cx - r, cy - r * 0.55, cx + r, cy + r * 0.55), outline=(255, 140, 60, 34), width=2)
    d.ellipse((cx - 16, cy - 16, cx + 16, cy + 16), fill=(*ORANGE, 200))
    mw = pw - 160
    if value:
        y0 = ph * 0.46
        if label:
            d.text((80, y0 - 150), spaced(caps(label)), font=font('bold', 34), fill=(*ORANGE, 255), anchor='lt')
        f, ls, sz = fit_text(d, caps(value), 'black', 150, 64, mw, 2)
        yy = y0 - 60
        for ln in ls:
            d.text((80, yy + sz * 0.86), ln, font=f, fill=(*WHITE, 255), anchor='ls'); yy += int(sz * 1.02)
        d.rounded_rectangle((80, yy + 34, 230, yy + 44), 5, fill=(*ORANGE, 255))
    else:
        f, ls, sz = fit_text(d, job.topic, 'black', 200, 80, mw, 1)
        d.text((pw / 2, ph / 2), ls[0], font=f, fill=(255, 255, 255, 40), anchor='mm')
    d.text((pw - 60, ph - 56), 'SCIVIGIL', font=font('black', 30), fill=(255, 255, 255, 90), anchor='rm')
    _FACT[key] = np.asarray(Image.alpha_composite(pan, ov).convert('RGB')).astype(np.float32)
    return _FACT[key]


def fact_frame(job, s, p):
    """s = [t, 'fact', value, label]: the fact card in the media card's place, on the dark page."""
    if 'page' not in _FACT:
        yy = np.linspace(0, 1, H)[:, None, None]
        _FACT['page'] = (np.array([16, 20, 40], np.float32) * (1 - yy) + np.array([6, 8, 16], np.float32) * yy) * np.ones((1, W, 1), np.float32)
    panel = fact_panel(job, s[2] if len(s) > 2 else '', s[3] if len(s) > 3 else '')
    z = 1.0 + 0.025 * p  # same slow push in as pictures
    if z > 1.001:
        ph, pw = panel.shape[:2]; w2, h2 = pw / z, ph / z
        panel = np.asarray(Image.fromarray(panel.astype(np.uint8)).resize((pw, ph), Image.BILINEAR,
                           box=((pw - w2) / 2, (ph - h2) / 2, (pw + w2) / 2, (ph + h2) / 2))).astype(np.float32)
    return card(_FACT['page'].copy(), panel, MEDIA_Y)


MON = 'JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split()


def page():
    """The dark page behind a text card (fact or quote)."""
    if 'page' not in _FACT:
        yy = np.linspace(0, 1, H)[:, None, None]
        _FACT['page'] = (np.array([16, 20, 40], np.float32) * (1 - yy) + np.array([6, 8, 16], np.float32) * yy) * np.ones((1, W, 1), np.float32)
    return _FACT['page'].copy()


def nice_date(d):
    m = re.match(r'(\d{4})-(\d\d)-(\d\d)', d or '')
    return f'{MON[int(m.group(2)) - 1]} {int(m.group(3))}, {m.group(1)}' if m else (d or '').upper()


def quote_panel(s):
    """s = [t, 'quote', None, sentence, spoken part, source, date]: the article quote card (Tommy, Dec 16, his
    screenshot): dark card, orange pill with the source and date, the article's sentence large and white, the part
    being said in orange with an orange underline, and the source named at the bottom."""
    text, hl = s[3], s[4] if len(s) > 4 else ''
    src, date = (s[5] if len(s) > 5 else '') or '', s[6] if len(s) > 6 else ''
    key = ('q', text, hl, src, date)
    if key in _FACT: return _FACT[key]
    pw, ph = MEDIA_W, MEDIA_H
    yy = np.linspace(0, 1, ph)[:, None, None]
    arr = np.array([24, 26, 38], np.float32) * (1 - yy) + np.array([14, 15, 24], np.float32) * yy
    pan = Image.fromarray(np.clip(arr * np.ones((1, pw, 1), np.float32), 0, 255).astype(np.uint8)).convert('RGBA')
    d = ImageDraw.Draw(pan)
    pad = 80
    pill = '  ·  '.join(x for x in (src.upper(), nice_date(date)) if x)
    pf = font('bold', 30); tw = d.textlength(pill, font=pf)
    d.rounded_rectangle((pad, 96, pad + tw + 48, 150), 27, fill=(*ORANGE, 255))
    d.text((pad + 24, 123), pill, font=pf, fill=(*WHITE, 255), anchor='lm')
    top, bottom = 200, ph - 175            # the sentence never reaches the source line (Dec 16 review: it overlapped "observations.")
    for sz in range(64, 25, -2):
        f = font('bold', sz); lines = wrap(d, text, f, pw - 2 * pad, 99) or [text]
        lh = int(sz * 1.34)
        if all(d.textlength(l, font=f) <= pw - 2 * pad for l in lines) and lh * (len(lines) - 1) + sz + 18 <= bottom - top: break
    norm = lambda w: re.sub(r'[^a-z0-9]', '', w.lower())
    toks = text.split(); hw = [norm(w) for w in hl.split() if norm(w)]
    on = set()
    for i in range(len(toks) - len(hw) + 1):   # the spoken words, as a run of the sentence's own words
        if hw and [norm(w) for w in toks[i:i + len(hw)]] == hw: on = set(range(i, i + len(hw))); break
    y = max(top, min(int((ph - 230 - lh * len(lines)) / 2) + 120, bottom - (lh * (len(lines) - 1) + sz + 18))); k = 0
    for ln in lines:
        x = pad
        for w in ln.split(' '):
            ww = d.textlength(w, font=f); sp = d.textlength(' ', font=f)
            if k in on:
                d.text((x, y + sz), w, font=f, fill=(*ORANGE, 255), anchor='ls')
                end = x + ww + (sp if k + 1 in on and w != ln.split(' ')[-1] else 0)
                d.rectangle((x, y + sz + 10, end, y + sz + 16), fill=(*ORANGE, 255))
            else:
                d.text((x, y + sz), w, font=f, fill=(*WHITE, 255), anchor='ls')
            x += ww + sp; k += 1
        y += lh
    d.text((pad, ph - 150), '— ' + src.lower(), font=font('semi', 34), fill=(170, 172, 184, 255), anchor='lt')
    d.text((pad, ph - 100), 'read the full story at the source', font=font('medium', 28), fill=(120, 122, 136, 255), anchor='lt')
    _FACT[key] = np.asarray(pan.convert('RGB')).astype(np.float32)
    return _FACT[key]


_ART = {}
_INK = {}


def _text_lines(path, im):
    """Runs of rows holding text (or anything) on the article picture, [top, bottom], and the usual height of a line."""
    if path not in _INK:
        g = np.asarray(im.convert('L'), np.int16)
        bg = np.median(g[:, :8], 1, keepdims=True)                     # the page's own color, row by row, from its left edge
        ink = (np.abs(g - bg) > 40).sum(1) > max(3, g.shape[1] // 300)
        runs, y = [], 0
        while y < len(ink):
            if ink[y]:
                y1 = y
                while y1 + 1 < len(ink) and ink[y1 + 1]: y1 += 1
                runs.append((y, y1)); y = y1 + 1
            else: y += 1
        hs = [b - a + 1 for a, b in runs if b - a >= 4]
        _INK[path] = (runs, float(np.median(hs)) if hs else 0.0)
    return _INK[path]


def _no_cut(path, im, y0, ya, bottom, sc, wh):
    """Dec 17: a page heading cut in half under the source pill looked broken. When the view holds still and a line taller
    than the body text runs across the fade at the top, the view moves up to show the heading whole, or else down to hide it,
    keeping the sentence (and anything below that must show, down to bottom) in view."""
    runs, med = _text_lines(path, im)
    if not med: return y0
    f0, f1 = 67 / sc, 180 / sc                                        # the fade at the top: solid to f0, clear from f1
    for go in (-1, 1):
        y = y0
        for _ in range(4):                                             # a heading's lines come one after another
            cut = [(a, b) for a, b in runs if 1.3 * med < b - a + 1 <= 5 * med and b >= y + f0 and a <= y + f1]
            if not cut: break
            y = cut[0][0] - f1 - 6 if go < 0 else cut[-1][1] - f0 + 2
        else: continue
        if y == y0: return y0
        if y < 0: continue
        if go < 0 and bottom <= y + wh: return y
        if go > 0 and ya - 10 >= y + f1: return y
    return y0


def _no_gap(path, im, y0, ya, sc):
    """Dec 17: on a dark page the space above the sentence's paragraph showed as an empty black band, with the bottom of a
    chart cut at the top. When a wide empty space sits above the paragraph, the view starts at the paragraph instead."""
    runs, med = _text_lines(path, im)
    if not med: return y0
    f1 = 180 / sc; ps, prev = ya, 0.0
    for a, b in sorted(runs, key=lambda r: -r[0]):
        if a >= ps: continue
        if ps - b <= 3.5 * med: ps = min(ps, a); continue
        prev = b; break
    if ps - prev > 3.5 * med and y0 + f1 < ps - 10: return ps - f1 - 10
    return y0


def source_pill(d, s):
    src, date = (s[6] if len(s) > 6 else '') or '', s[7] if len(s) > 7 else ''
    pill = '  ·  '.join(x for x in (src.upper(), nice_date(date)) if x)
    if pill:
        pf = font('bold', 30); tw = d.textlength(pill, font=pf)
        d.rounded_rectangle((36, 30, 36 + tw + 48, 84), 27, fill=(*ORANGE, 255))
        d.text((60, 57), pill, font=pf, fill=(*WHITE, 255), anchor='lm')


def photo_frame(im, fig, s):
    """The article's own photo alone (its caption wasn't text on the page): the photo whole, held still, on a soft
    blurred copy of itself, with the source pill. Nothing of the page around it (share bar, header strip)."""
    key = ('photo', id(im), tuple(fig))
    if key not in _ART:
        x0, y0, x1, y1 = (int(round(v)) for v in fig)
        ph = im.crop((x0 + 2, y0 + 2, x1 - 2, y1 - 2)); pw, phh = ph.size
        top = 100
        f = min(MEDIA_W / pw, (MEDIA_H - top) / phh); nw, nh = int(pw * f), int(phh * f)
        c = max(MEDIA_W / pw, MEDIA_H / phh)
        bg = ph.resize((int(pw * c) + 1, int(phh * c) + 1), Image.BILINEAR)
        bg = bg.crop(((bg.width - MEDIA_W) // 2, (bg.height - MEDIA_H) // 2, (bg.width - MEDIA_W) // 2 + MEDIA_W,
                      (bg.height - MEDIA_H) // 2 + MEDIA_H)).filter(ImageFilter.GaussianBlur(28))
        bg = Image.fromarray((np.asarray(bg).astype(np.float32) * 0.45).astype(np.uint8))
        bg.paste(ph.resize((nw, nh), Image.LANCZOS), ((MEDIA_W - nw) // 2, top + (MEDIA_H - top - nh) // 2))
        _ART[key] = bg.convert('RGBA')
    fg = _ART[key].copy(); source_pill(ImageDraw.Draw(fg), s)
    return card(page(), np.asarray(fg.convert('RGB')).astype(np.float32), MEDIA_Y)


def article_frame(job, s, t):
    """s = [t, 'article', picture, word boxes, a0, a1, source, date, photo box]: the real article page (article_shot.py), with a thin
    orange underline drawn under the article's sentence while the line is said (Tommy, Dec 16)."""
    path = s[2] if os.path.isabs(s[2]) else job.p(s[2])
    if path not in _ART: _ART[path] = Image.open(path).convert('RGB')
    im = _ART[path]; iw, ih = im.size; bx = [b for b in s[3] if b]   # two lines can share a page, each its own words (Dec 17)
    a0, a1 = float(s[4]), float(s[5]); q = min(1.0, max(0.0, (t - a0) / max(0.3, a1 - a0)))
    q = q * q * (3 - 2 * q) * 0.25 + q * 0.75                         # the pen moves at an even pace, easing a little in and out
    # Tommy, Dec 16: a thin underline only, no highlight, no zoom. The page holds still while the sentence fits the view;
    # only a sentence running past the view scrolls, smoothly down, as the underline reaches it.
    sc = MEDIA_W / iw; wh = iw * MEDIA_H / MEDIA_W
    lines = []                                                         # one underline per line of text: [x0, x1, bottom]
    for b in bx:
        if lines and abs(lines[-1][2] - b[3]) < 6 and b[0] > lines[-1][0]: lines[-1][1] = b[2]
        else: lines.append([b[0], b[2], b[3]])
    fig = s[8] if len(s) > 8 and s[8] else None
    if not bx and fig: return photo_frame(im, fig, s)   # Dec 17 (v17): the photo alone showed the page's share bar under it
    ya, yb = (bx[0][1], bx[-1][3]) if bx else (fig[3] + 20, fig[3] + 60)   # the photo alone (its caption wasn't text)
    top = 0.30 * wh                                                    # where the sentence starts in the view
    pill = 150 / sc                                                    # the top of the view fades out under the source pill
    still, bottom = yb - ya <= wh * 0.62, yb + 30                     # still: the view holds still through the line
    if still:
        y0 = ya - top
    else:                                                              # a long passage: the view follows the pen down
        ys = ya + (yb - ya - wh * 0.62) * (q * q * (3 - 2 * q))
        y0 = ys - top
    if not bx: y0 = fig[1] - pill; still = False                       # the photo alone: it holds still under the pill
    elif fig and fig[3] <= ya + 12:                                    # Dec 17: the article's own photo above the sentence (its caption
        # right under it: the photo's box runs a few pixels past the photo, so the caption's top can sit inside it)
        yf = fig[1] - pill; still = False
        if yb + 40 - yf <= wh: y0 = yf                                 # both fit: the page holds still, photo and sentence
        else:                                                          # they don't: the photo first, then a smooth scroll
            e = min(1.0, max(0.0, (t - 1.0) / 1.2))                    # down to the sentence, a second into the line
            y0 = yf + (max(yf, y0) - yf) * e * e * (3 - 2 * e)
    elif fig and fig[1] >= yb - 12 and yb - ya <= wh * 0.62:               # the photo just below: the sentence a little higher,
        y1 = fig[3] + 10 - wh                                          # and where both don't fit, the view follows the pen
        if y1 <= ya - pill - 10: y0 = max(y0, y1); bottom = fig[3] + 10   # down so the photo comes in as the sentence is read
        else:
            still = False
            # Dec 17: one even scroll from the sentence to the photo, paced with the pen so the line being underlined
            # stays in view (following the pen line by line made the view jump when the pen moved down a line)
            y_end = min(y1, (lines[-1][2] if lines else yb) - pill - 25)
            y0 = y0 + (max(y0, y_end) - y0) * q
    y0 = min(max(y0, 0.0), max(0.0, ih - wh))
    if still and bx:
        y0 = min(max(_no_gap(path, im, y0, ya, sc), 0.0), max(0.0, ih - wh))
        y0 = min(max(_no_cut(path, im, y0, ya, bottom, sc, wh), 0.0), max(0.0, ih - wh))
    bx_ = (0.0, y0, float(iw), min(float(ih), y0 + wh))
    fg = im.resize((MEDIA_W, MEDIA_H), Image.LANCZOS, box=_cl(im, bx_)).convert('RGBA')
    _e = np.asarray(fg.convert('RGB')); _e = np.concatenate([_e[:, :8], _e[:, -8:]], 1)
    pc = tuple(int(v) for v in np.median(_e.reshape(-1, 3), 0))   # the page's own color, from its edges (Dec 17: a green header showed as a band)
    S = 2                                                              # drawn at twice the size, then reduced: smooth edges
    hl = Image.new('RGBA', (MEDIA_W * S, MEDIA_H * S), (0, 0, 0, 0)); d = ImageDraw.Draw(hl)
    th = 4.5 * S
    total = sum(l[1] - l[0] for l in lines); pen = q * total
    for l in lines:
        if pen <= 0: break
        L = l[1] - l[0]; X0 = (l[0] - 0) * sc * S; X1 = (l[0] + min(L, pen)) * sc * S
        Y = (l[2] - 3 - y0) * sc * S
        if X1 - X0 > 1: d.rounded_rectangle((X0, Y - th / 2, X1, Y + th / 2), th / 2, fill=(*ORANGE, 255))
        pen -= L
    hl = hl.resize((MEDIA_W, MEDIA_H), Image.LANCZOS)
    fg = Image.alpha_composite(fg, hl)
    band = np.zeros((MEDIA_H, MEDIA_W, 4), np.uint8); band[..., :3] = pc
    band[:180, :, 3] = (255 * np.clip(1.6 - np.linspace(0, 1.6, 180), 0, 1))[:, None]   # the page fades out under the source pill (Dec 16: text showed behind it)
    fg = Image.alpha_composite(fg, Image.fromarray(band, 'RGBA')); d = ImageDraw.Draw(fg)
    src, date = (s[6] if len(s) > 6 else '') or '', s[7] if len(s) > 7 else ''
    pill = '  ·  '.join(x for x in (src.upper(), nice_date(date)) if x)
    if pill:
        pf = font('bold', 30); tw = d.textlength(pill, font=pf)
        d.rounded_rectangle((36, 30, 36 + tw + 48, 84), 27, fill=(*ORANGE, 255))
        d.text((60, 57), pill, font=pf, fill=(*WHITE, 255), anchor='lm')
    return card(page(), np.asarray(fg.convert('RGB')).astype(np.float32), MEDIA_Y)


def shot_len(job, i):
    return (job.shots[i + 1][0] if i + 1 < len(job.shots) else job.dur_voice) - job.shots[i][0]


def frame_of(job, i, t, preview=False):
    s = job.shots[i]; kind = s[1]; p = ease(min(1, max(0, t / max(0.01, shot_len(job, i)))))
    if kind == 'img':
        _, _, k, c0, c1, z0, z1 = s[:7]
        c = (c0[0] + (c1[0] - c0[0]) * p, c0[1] + (c1[1] - c0[1]) * p)
        return cover(img(job, k), c, z0 + (z1 - z0) * p)
    if kind in ('fit', 'pan'):
        k = s[2]; im = img(job, k)
        if kind == 'fit' and len(s) > 5 and s[5] and k not in _INNER:   # a labeled diagram: every part of it is seen
            iw, ih = im.size; A = MEDIA_W / MEDIA_H
            if iw / ih > A * 1.25:   # a wide one fills the card's height and pans from its left edge to its right edge
                _INNER[k] = (ih * A, ih, 0, 0, iw - ih * A, 0, False)   # (Dec 16 review: shown whole it left black bands and tiny labels)
            else:
                _INNER[k] = (iw, ih, 0, 0, 0, 0, True)
        z = (s[3] + (s[4] - s[3]) * p) if kind == 'fit' else 1.0 + 0.03 * p
        fg = card_image(im, k, z, p)
        if _INNER[k][6]:   # a whole picture on its own background color: the screen behind is that color, darker
            bg = np.empty((H, W, 3), np.float32); w_, h_, x_, y_ = _INNER[k][:4]; bg[:] = pad_color(im, (x_, y_, x_ + w_, y_ + h_)) * 0.55
            return card(bg, fg, MEDIA_Y)
        return card(blur_fill(im, k).copy(), fg, MEDIA_Y)
    if kind == 'fact':
        return fact_frame(job, s, p)
    if kind in ('vid', 'vfit'):
        f = job.p(s[2]) if not os.path.isabs(s[2]) else s[2]
        key = (i, kind)
        if key not in VID or preview:
            vw, vh = probe(f); n = int(shot_len(job, i) * FPS) + 12
            if kind == 'vid':
                cxn = s[4] if len(s) > 4 else 0.5; z = s[5] if len(s) > 5 else 1.0
                ch = int(vh / z); cw = int(ch * 9 / 16) // 2 * 2; x = int(min(max(vw * cxn - cw / 2, 0), vw - cw))
                vf = f'{to_fps(f)},crop={cw}:{ch}:{x}:{(vh - ch) // 2},scale={W}:{H}:flags=lanczos'; ow, oh = W, H
            else:
                # the whole clip in the card: at most a small crop, the rest shown on a blurred copy of itself
                cw, ch, x0, y0, x1, y1, pad = clip_box(f, float(s[3]), shot_len(job, i), vw, vh)
                pc = '000000'
                if pad:   # the clip's own background color around it
                    r_ = subprocess.run(['ffmpeg', '-loglevel', 'error', '-ss', f'{float(s[3]):.2f}', '-i', f, '-frames:v', '1', '-vf',
                                         f'crop={cw}:{ch}:{x0}:{y0},scale=64:64', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True, stdin=subprocess.DEVNULL)
                    if len(r_.stdout) == 64 * 64 * 3:
                        a_ = np.frombuffer(r_.stdout, np.uint8).reshape(64, 64, 3).astype(np.float32)
                        ring = np.concatenate([a_[:3].reshape(-1, 3), a_[-3:].reshape(-1, 3), a_[:, :3].reshape(-1, 3), a_[:, -3:].reshape(-1, 3)])
                        pc = ''.join(f'{int(v):02x}' for v in np.median(ring, 0))
                    PADV[(i, kind)] = np.array([int(pc[j:j + 2], 16) for j in (0, 2, 4)], np.float32)
                D = max(0.5, shot_len(job, i))   # filled card; a clip wider than its detail pans slowly across
                if pad:   # Dec 16 review: a flat color beside a clip with a soft lit background read as a box in a box, so the
                    sw, sh = (MEDIA_W, int(MEDIA_W * ch / cw) // 2 * 2) if cw / ch > MEDIA_W / MEDIA_H else (int(MEDIA_H * cw / ch) // 2 * 2, MEDIA_H)
                    sw, sh = min(sw, MEDIA_W), min(sh, MEDIA_H); pl, pt = (MEDIA_W - sw) // 2, (MEDIA_H - sh) // 2   # clip's own edge
                    fit = (f'scale={sw}:{sh}:flags=lanczos,pad={MEDIA_W}:{MEDIA_H}:{pl}:{pt}:0x{pc}'              # is drawn out to the card's
                           + (f',fillborders=left={pl}:right={MEDIA_W - sw - pl}:top={pt}:bottom={MEDIA_H - sh - pt}:mode=smear,'   # edge,
                              f'split[sa][sb];[sa]gblur=sigma=24[sc];[sb]crop={sw}:{sh}:{pl}:{pt}[sd];[sc][sd]overlay={pl}:{pt}' if pl or pt else ''))   # softened
                else: fit = f'scale={MEDIA_W}:{MEDIA_H}:flags=lanczos'
                vf = (f"{to_fps(f)},setpts=PTS-STARTPTS,crop={cw}:{ch}:'{x0}+({x1 - x0})*min(1,@T@/{D:.2f})':'{y0}+({y1 - y0})*min(1,@T@/{D:.2f})',"
                      + fit); ow, oh = MEDIA_W, MEDIA_H
            ss = float(s[3]) + (t if preview else 0)
            VID[key] = Clip(f, ss, n, vf, ow, oh)
            if preview: fr = VID[key].get(0)
        fr = VID[key].get(0 if preview else int(t * FPS))
        if fr is None: fr = np.zeros((H, W, 3), np.uint8)
        if kind == 'vid': return fr.astype(np.float32)
        if key in PADV: bg = np.empty((H, W, 3), np.float32); bg[:] = PADV[key] * 0.55
        else: bg = blur_fill(Image.fromarray(fr), None).copy()
        return card(bg, fr.astype(np.float32), MEDIA_Y)
    if kind == 'quote':
        return card(page(), quote_panel(s), MEDIA_Y)
    if kind == 'article':
        return article_frame(job, s, t)
    raise SystemExit(f'unknown shot kind {kind}')


# ------------------------------------------------------------------ captions
def clean_word(w): return re.sub(r'^[^\w$%]+|[^\w%.$\']+$', '', w).strip("'") or w


ABBR = re.compile(r'^(?:jan|feb|mar|apr|aug|sept?|oct|nov|dec|mr|mrs|ms|dr|st|vs|no|u\.s|e\.g|i\.e)\.$', re.I)


def make_chunks(words, maxw=3, maxc=16):
    """Group words into caption chunks: up to 3 words / 16 letters, break after sentence ends or long gaps."""
    out, cur = [], []
    for i, (w, s, e) in enumerate(words):
        cur.append((w, s, e))
        txt = ' '.join(clean_word(x[0]) for x in cur)
        nxt = words[i + 1] if i + 1 < len(words) else None
        stop = re.search(r'[.!?;:,]$', w) and not ABBR.match(clean_word(w))
        end = (len(cur) >= maxw or len(txt) >= maxc or stop
               or (nxt and nxt[1] - e > 0.35) or not nxt
               or (nxt and len(txt) + 1 + len(clean_word(nxt[0])) > maxc + 3))
        if end and nxt and ABBR.match(clean_word(w)) and len(cur) <= maxw:   # 'Dec.' stays with its '7' (v8 broke after it)
            end = False
        if end:
            out.append(cur); cur = []
    res = []
    for j, c in enumerate(out):
        t1 = out[j + 1][0][1] if j + 1 < len(out) else c[-1][2] + 0.4
        res.append({'t0': c[0][1], 't1': min(t1, c[-1][2] + 0.6), 'words': c})
    return res


_CAP = {}


def caption_img(chunk_id, words, active, scale):
    """Small right-aligned caption block, sized to its text."""
    key = (chunk_id, active, round(scale, 2))
    if key in _CAP: return _CAP[key]
    f = font('black', int(CAP_SIZE * scale)); tmp = ImageDraw.Draw(Image.new('L', (1, 1)))
    toks = [caps(clean_word(w[0])) for w in words]
    lines = wrap(tmp, ' '.join(toks), f, CAP_MAXW, 2) or [' '.join(toks)]
    sw = max(3, int(5 * scale)); pad = 16
    lw = max(tmp.textlength(l, font=f) for l in lines)
    lh = int(f.size * 1.12); im = Image.new('RGBA', (int(lw) + 2 * pad, lh * len(lines) + 2 * pad)); d = ImageDraw.Draw(im)
    wi = 0
    for li, line in enumerate(lines):
        y = pad + li * lh; x = im.width - pad - d.textlength(line, font=f)
        for tok in line.split():
            col = ORANGE if wi == active else WHITE
            d.text((x, y), tok, font=f, fill=(*col, 255), stroke_width=sw, stroke_fill=(*INK, 255))
            x += d.textlength(tok + ' ', font=f); wi += 1
    sh = Image.new('RGBA', im.size); sh.putalpha(im.split()[3].filter(ImageFilter.GaussianBlur(6)).point(lambda a: int(a * 0.55)))
    out = Image.alpha_composite(sh, im); _CAP[key] = out
    return out


def draw_caption(base, job, t, since=None):
    for ci, c in enumerate(job.chunks):
        if since is not None and c['t0'] < since: continue
        if c['t0'] <= t < c['t1']:
            act = max([k for k, w in enumerate(c['words']) if w[1] <= t] or [0])
            age = t - c['t0']; sc = 1.0 + 0.06 * (1 - ease(min(1, age / 0.10)))
            im = caption_img(ci, c['words'], act, sc)
            base.alpha_composite(im, (int(CAP_R + 16 - im.width), int(CAP_Y - im.height / 2)))
            return


# ------------------------------------------------------------------ overlays
_GRAD = None


def gradients():
    global _GRAD
    if _GRAD is None:
        y = np.arange(H, dtype=np.float32)[:, None]
        top = np.clip(1 - y / 620, 0, 1) ** 1.6 * 0.82  # ends near the card top, so pictures keep their brightness
        bot = np.clip((y - 1520) / 360, 0, 1) ** 1.3 * 0.85  # only behind the captions and credit
        _GRAD = (1 - np.maximum(top, bot))[..., None]
    return _GRAD


def brand(d, job):
    f = font('black', 34); x = SAFE_L
    d.text((x, BRAND_Y), 'SCIVIGIL', font=f, fill=(*WHITE, 255), anchor='lm')
    x += d.textlength('SCIVIGIL', font=f) + 18
    tf = font('bold', 24); tw = d.textlength(spaced(job.topic), font=tf)
    d.rounded_rectangle((x, BRAND_Y - 20, x + tw + 28, BRAND_Y + 20), 20, fill=(*ORANGE, 255))
    d.text((x + 14, BRAND_Y + 1), spaced(job.topic), font=tf, fill=(*WHITE, 255), anchor='lm')


_HF = {}


def head_fit(d, big, sub, room):
    """Largest headline and subline that fit the room above the media card (headline first, then the subline)."""
    if (big, sub, room) in _HF: return _HF[(big, sub, room)]
    mw = SAFE_R - SAFE_L; best = None
    for sz in range(112, 51, -4):
        for nl in (1, 2):
            f = font('black', sz); ls = wrap(d, big, f, mw, nl)
            if not ls or any(d.textlength(l, font=f) > mw for l in ls): continue
            h = sz * len(ls)
            if not sub:
                if h <= room: best = (f, ls, sz, None, [], 0)
            else:
                for ss in range(40, 27, -4):
                    sf = font('semi', ss); sl = wrap(d, sub, sf, mw, 1)
                    if sl and d.textlength(sl[0], font=sf) <= mw and h + 14 + ss * 1.25 <= room:
                        best = (f, ls, sz, sf, sl, ss); break
            if best: break
        if best: break
    if not best:  # very long text: smallest headline, subline dropped rather than overlapping the picture
        f = font('black', 52); best = (f, wrap(d, big, f, mw, 2) or [big], 52, None, [], 0)
    _HF[(big, sub, room)] = best
    return best


def headline(d, ov, t0, t, t1, kick, big, sub):
    age = t - t0; fade = min(1, age / 0.25 if t0 > 0 else 1, (t1 - t) / 0.2)
    if fade <= 0: return
    yo = int(30 * (1 - ease(min(1, age / 0.35)))) if t0 > 0 else 0
    a = lambda c, al=255: (*c, int(al * fade))
    y = HEAD_Y + yo
    if kick:
        kf = font('bold', 30)
        d.text((SAFE_L, y), spaced(caps(kick)), font=kf, fill=a(ORANGE), anchor='lt')
        y += 30 + 18
    # sized for the resting place (no slide offset), so the text keeps one size and never reaches the card
    f, lines, sz, sf, sl, ss = head_fit(d, caps(big), sub, HEAD_BOTTOM - (y - yo))
    for ln in lines:
        d.text((SAFE_L, y + int(sz * 0.86)), ln, font=f, fill=a(WHITE), anchor='ls')
        y += int(sz * 1.0)
    if sl:
        y += 14
        for ln in sl:
            d.text((SAFE_L, y), ln, font=sf, fill=a((235, 235, 240), 230), anchor='lt'); y += int(ss * 1.25)
    # accent bar
    d.rounded_rectangle((SAFE_L - 34, HEAD_Y + yo + 2, SAFE_L - 26, y - 6), 4, fill=a(ORANGE))


def quote(d, s, t, t0, t1):
    """Old jobs only: the quote card is now drawn into the media card by quote_panel."""
    return


def credit(d, txt, fade):
    if not txt: return
    f = font('medium', 25)
    while d.textlength(txt, font=f) > 900 and f.size > 18: f = font('medium', f.size - 1)
    while d.textlength(txt, font=f) > 900 and ' ' in txt: txt = txt.rsplit(' ', 1)[0].rstrip(' ,;:|') + '…'
    tw = d.textlength(txt, font=f)
    d.rounded_rectangle((W / 2 - tw / 2 - 16, CREDIT_Y - 19, W / 2 + tw / 2 + 16, CREDIT_Y + 19), 19, fill=(0, 0, 0, int(120 * fade)))
    d.text((W / 2, CREDIT_Y), txt, font=f, fill=(225, 225, 230, int(235 * fade)), anchor='mm')


_END_BG = None


def end_bg():
    """Solid dark navy with a soft orange glow behind the wordmark."""
    global _END_BG
    if _END_BG is None:
        y = np.linspace(0, 1, H)[:, None, None]; x = np.linspace(-1, 1, W)[None, :, None]
        base = np.array([12, 16, 32], np.float32) * (1 - 0.35 * y) + np.array([4, 6, 14], np.float32) * 0.35 * y
        r = np.sqrt(x ** 2 + ((y - 760 / H) * H / W * 2) ** 2)
        glow = np.exp(-(r / 0.55) ** 2) * np.array(ORANGE, np.float32) * 0.10
        _END_BG = (base + glow).astype(np.float32) * np.ones((H, W, 1), np.float32)
    return _END_BG


SITE = 'ciber101.github.io/SciVigilance.github.io'


def end_card(base_arr, job, t):
    p = 1.0  # a clean cut to the end card (Dec 16: the last picture showed through the logo)
    out = base_arr * (1 - p) + end_bg() * p  # its own solid dark background: nothing of the last picture shows through
    im = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).convert('RGBA')
    ov = Image.new('RGBA', (W, H)); d = ImageDraw.Draw(ov); al = int(255 * p)
    d.text((W / 2, 760), 'SCIVIGIL', font=font('black', 128), fill=(*WHITE, al), anchor='mm')
    d.rounded_rectangle((W / 2 - 70, 850, W / 2 + 70, 858), 4, fill=(*ORANGE, al))
    d.text((W / 2, 930), 'Space, science, AI and robotics.', font=font('semi', 44), fill=(*WHITE, al), anchor='mm')
    d.text((W / 2, 995), 'New shorts every day.', font=font('semi', 44), fill=(*WHITE, al), anchor='mm')
    if t < job.dur_voice + 1:   # the spoken ask, whole, as it is said
        d.text((W / 2, 1330), 'LIKE THE VIDEO', font=font('black', 64), fill=(*ORANGE, al), anchor='mm')
        d.text((W / 2, 1410), 'IF YOU WANT', font=font('black', 64), fill=(*WHITE, al), anchor='mm')
    # his site, not the story's source (Tommy, Dec 16); sources stay credited in the upload description
    f, ls, sz = fit_text(d, SITE, 'semi', 34, 22, 940, 1)
    for i, ln in enumerate(ls): d.text((W / 2, 1150 + i * int(sz * 1.3)), ln, font=f, fill=(*ORANGE, al), anchor='mm')
    return Image.alpha_composite(im, ov)


# ------------------------------------------------------------------ compose
def compose(job, t, preview=False):
    tv = min(t, job.dur_voice - 1 / FPS)
    si = max(i for i, s in enumerate(job.shots) if s[0] <= tv + 1e-6); s = job.shots[si]
    a = frame_of(job, si, tv - s[0], preview); age = tv - s[0]
    # pictures cross over 0.2 s before to 0.1 s after a line starts, in step with the text (Dec 16: text left first)
    nxt = job.shots[si + 1][0] if si + 1 < len(job.shots) else None
    if not preview and nxt is not None and nxt - tv < 0.2 and t < job.end_t:
        b = frame_of(job, si + 1, 0.0); w = ease((0.2 - (nxt - tv)) / 0.3); a = a * (1 - w) + b * w
    elif si > 0 and age < 0.1 and not preview:
        b = frame_of(job, si - 1, tv - job.shots[si - 1][0]); w = ease((age + 0.2) / 0.3); a = a * w + b * (1 - w)
    if t >= job.end_t:
        im = end_card(a, job, t)
        return im.convert('RGB')
    a = a * gradients()
    im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).convert('RGBA')
    ov = Image.new('RGBA', (W, H)); d = ImageDraw.Draw(ov)
    brand(d, job)
    for o in job.ovs:
        t0, t1, kick, big, sub = o[:5]
        if t0 <= t < t1: headline(d, ov, t0, t, t1, kick, big, sub)
    for t0, t1, txt in job.labels:
        if t0 <= t < t1: credit(d, txt, min(1, (t - t0) / 0.3, (t1 - t) / 0.2))
    # text shadow: blur at half size (4x less work, looks the same at this radius)
    a2 = ov.split()[3].resize((W // 2, H // 2), Image.BILINEAR).filter(ImageFilter.GaussianBlur(4.5)).resize((W, H), Image.BILINEAR)
    sh = Image.new('RGBA', (W, H), (0, 0, 0, 0)); sh.putalpha(a2.point(lambda v: int(v * 0.55)))
    im = Image.alpha_composite(Image.alpha_composite(im, sh), ov)
    draw_caption(im, job, t)
    return im.convert('RGB')


_JOB = None


def _worker_init(d):
    global _JOB
    _JOB = Job(d)


def _render_chunk(a, b):
    return b''.join(compose(_JOB, fi / FPS).tobytes() for fi in range(a, b))


def main(argv):
    args = [a for a in argv if not a.startswith('--')]
    d = args[0] if args and os.path.isdir(args[0]) else '.'
    job = Job(d)
    if '--frames' in argv:
        ts = argv[argv.index('--frames') + 1].split(',')
        for x in ts:
            p = os.path.join(d, f'preview_{float(x):05.1f}.png'); compose(job, float(x), preview=True).save(p); print(p)
        return 0
    vcodec = (['-c:v', 'libx264', '-preset', 'medium', '-crf', '19'] if '--cpu' in argv else
              ['-c:v', 'h264_nvenc', '-preset', 'p6', '-tune', 'hq', '-rc', 'vbr', '-cq', '20', '-b:v', '8M', '-maxrate', '10M', '-bufsize', '20M'])
    out = os.path.join(d, 'final.mp4')
    enc = ['ffmpeg', '-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
           '-i', os.path.join(d, 'mix.wav'), '-af', f'apad,atrim=0:{job.dur:.2f},loudnorm=I=-14:TP=-1.5', *vcodec,
           '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k', '-ar', '48000', '-movflags', '+faststart', '-t', f'{job.dur:.2f}', out]
    lock = None
    if '--cpu' not in argv:  # NVENC shares the GPU with Qwen and the voice: hold the PC lock, free the writer model's and Ollama's VRAM
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'scripts'))
        try:
            import qwen_lock as lock
            if not lock.acquire('shorts-render', wait=3 * 3600, hold=3600, pid=os.getpid()):
                print('RENDER_FAILED GPU lock busy'); return 2
            import gpu_room
            gpu_room.free(2, 'shorts-render')  # NVENC needs a little room beside qwen4_fast
            for l in subprocess.run(['ollama', 'ps'], capture_output=True, text=True, timeout=20).stdout.splitlines()[1:]:
                if l.split(): subprocess.run(['ollama', 'stop', l.split()[0]], timeout=60)
        except Exception as e:
            print('lock/ollama step skipped:', e)
    p = subprocess.Popen(enc, stdin=subprocess.PIPE)
    n = int(job.dur * FPS)
    workers = int(argv[argv.index('--workers') + 1]) if '--workers' in argv else max(1, min(8, (os.cpu_count() or 2) - 2))
    t0 = time.time()
    if workers <= 1:
        for fi in range(n):
            p.stdin.write(compose(job, fi / FPS).tobytes())
            if fi % 300 == 0: print(f'frame {fi}/{n}', flush=True)
    else:  # frames are drawn on the CPU: split them into 1 second chunks across worker processes, write them in order
        import multiprocessing as mp
        chunks = [(a, min(n, a + FPS)) for a in range(0, n, FPS)]
        with mp.get_context('spawn').Pool(workers, initializer=_worker_init, initargs=(d,)) as pool:
            todo, busy = deque(chunks), deque()
            while todo or busy:
                while todo and len(busy) < workers * 2: busy.append(pool.apply_async(_render_chunk, todo.popleft()))
                p.stdin.write(busy.popleft().get())
                done = n if not busy and not todo else (len(chunks) - len(todo) - len(busy)) * FPS
                if done % 300 < FPS: print(f'frame {done}/{n}', flush=True)
    p.stdin.close(); rc = p.wait()
    print(f'drew {n} frames in {time.time() - t0:.0f}s with {workers} worker(s)')
    if lock: lock.release('shorts-render')
    print(('RENDER_OK ' if rc == 0 else 'RENDER_FAILED ') + out)
    return rc


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
