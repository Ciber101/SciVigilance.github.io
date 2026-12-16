#!/usr/bin/env python3
r"""Score every downloaded picture and clip against every script line by what it SHOWS, with a local CLIP model.

  C:\Users\robbi\ShortsRender\voicetest\venv\Scripts\python.exe shorts\rank.py JOB_DIR
  reads lines.json and credits.json, writes rank.json:
    {"model": ..., "scores": {key: {"lines": [score per line], "neg": best "not this" score, "neg_what": prompt}}}

CLIP only compares a picture with a sentence and gives a number; it writes nothing. A picture fits a line when it
looks like the line more than like any of the "not this" prompts below (a truck, a parking lot, a person talking
to the camera, a slide of text...). Clips: three frames from their text-free stretch; the line score is their
average and the "not this" score their worst, so one frame of someone talking is enough to drop a clip.
Holds the PC's one-at-a-time GPU lock (scripts/qwen_lock.py).
"""
import json, os, subprocess, sys, tempfile
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'scripts'))
MODEL = 'openai/clip-vit-large-patch14'
NOT_THIS = ['a truck or a trailer', 'the outside of a building', 'a parking lot', 'a warehouse or a loading dock',
            'a person talking to the camera', 'a person in a costume', 'people standing at an event',
            'a crowd of people', 'a press conference', 'a slide with text', 'a title card with words',
            'a logo', 'a poster', 'a screenshot of a website', 'a document', 'a chart or graph',
            'a shipping crate', 'an office room', 'a car', 'a cartoon']


def frames(path, clean, n=3):
    """n frames spread over the clip's longest text-free stretch, as PIL images."""
    from PIL import Image
    a, b = (sorted(clean, key=lambda c: c[0] - c[1])[0] if clean else (0, 6))
    out = []
    with tempfile.TemporaryDirectory() as d:
        for k in range(n):
            t = a + (b - a) * (k + 1) / (n + 1); f = os.path.join(d, f'{k}.jpg')
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-ss', f'{t:.2f}', '-i', path, '-frames:v', '1', '-y', f],
                           stdin=subprocess.DEVNULL)
            if os.path.exists(f): out.append(Image.open(f).convert('RGB').copy())
    return out


def run(job):
    import torch
    from PIL import Image
    from transformers import CLIPModel, CLIPProcessor
    ctxs = json.load(open(os.path.join(job, 'lines.json'), encoding='utf-8'))
    creds = json.load(open(os.path.join(job, 'credits.json'), encoding='utf-8'))
    model = CLIPModel.from_pretrained(MODEL).to('cuda').eval(); proc = CLIPProcessor.from_pretrained(MODEL)

    def proj(out, layer):
        """The projected CLIP embedding, the same on every transformers version: run the tower, take its pooled
        output and apply the projection (transformers 5 returns an output object from get_*_features)."""
        pooled = out if torch.is_tensor(out) else out.pooler_output
        e = layer(pooled)
        if e.shape[-1] != model.config.projection_dim: raise SystemExit(f'RANK_FAILED embedding size {tuple(e.shape)}')
        return torch.nn.functional.normalize(e.float(), dim=-1)

    def text_emb(ts):
        with torch.inference_mode():
            x = proc(text=ts, return_tensors='pt', padding=True, truncation=True).to('cuda')
            return proj(model.text_model(input_ids=x['input_ids'], attention_mask=x.get('attention_mask')), model.text_projection)

    def img_emb(ims):
        with torch.inference_mode():
            x = proc(images=ims, return_tensors='pt').to('cuda')
            return proj(model.vision_model(pixel_values=x['pixel_values']), model.visual_projection)

    # each line: the sentence itself, and "a picture of" the things it names
    prompts, owner = [], []
    for i, c in enumerate(ctxs):
        ps = [c['line']]
        things = [*c.get('ents', []), *c.get('vis', [])]
        if things: ps.append('a picture of ' + ', '.join(things[:5]))
        prompts += ps; owner += [i] * len(ps)
    T = text_emb(prompts); N = text_emb(NOT_THIS)
    owner = np.array(owner); out = {}
    for m in creds:
        p = os.path.join(job, m['key'] if m.get('video') else os.path.join('img', m['key'] + '.jpg'))
        try: ims = frames(p, m.get('clean')) if m.get('video') else [Image.open(p).convert('RGB')]
        except Exception as e: print('  could not read', m['key'], e); continue
        if not ims: continue
        E = img_emb(ims)
        st = (E @ T.T).float().cpu().numpy()  # frames x prompts
        sn = (E @ N.T).float().cpu().numpy()
        per_line = [float(st[:, owner == i].max(1).mean()) for i in range(len(ctxs))]
        j = int(sn.max(0).argmax())
        out[m['key']] = {'lines': [round(x, 4) for x in per_line], 'neg': round(float(sn.max()), 4), 'neg_what': NOT_THIS[j]}
    json.dump({'model': MODEL, 'not_this': NOT_THIS, 'scores': out}, open(os.path.join(job, 'rank.json'), 'w', encoding='utf-8'), indent=1)
    print(f'RANK_OK {len(out)} pictures and clips scored')
    return 0


def main(job):
    import qwen_lock
    who = os.environ.get('SV_JOB', 'shorts-rank')
    if not qwen_lock.acquire(who, wait=float(os.environ.get('SV_LOCK_WAIT', 3 * 3600)), hold=3600, pid=os.getpid()):
        raise SystemExit('RANK_FAILED GPU lock busy')
    try:
        import gpu_room
        gpu_room.free(3, who)  # CLIP needs room beside qwen4_fast
    except Exception as e: print('could not stop the writer model:', e, flush=True)
    try: return run(job)
    finally: qwen_lock.release(who)


if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1]))
