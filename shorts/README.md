# SciVigil Shorts (template v2)

One fixed look; scripts fill in the content. Qwen only writes text (script lines, headlines).

- `render.py`: the template renderer. `python shorts/render.py JOB_DIR` writes `JOB_DIR/final.mp4` and prints `RENDER_OK` or `RENDER_FAILED`. `--frames 1,5,12` writes preview PNGs. `--cpu` uses libx264 instead of NVENC.
- `voice_cb.py`: Chatterbox voice with the Whisper check. Every line goes through `scripts/tts_normalize.py` first. Run it with the voicetest venv: `C:\Users\robbi\ShortsRender\voicetest\venv\Scripts\python.exe shorts\voice_cb.py JOB_DIR`. Prints `VOICE_OK` or `VOICE_FLAGGED`.
- Both hold the PC's one-at-a-time lock (`scripts/qwen_lock.py`), because Qwen, the voice and NVENC share the GPU.
- `fonts/`: Inter Display (SIL Open Font License, see `LICENSE-Inter.txt`).

Job folder: `shots.json` (dur, topic, source, shots, ovs, labels), `timing.json` (from voice_cb), `mix.wav`, `img/`, `vid/`.
Shot kinds: `img` (Ken Burns, full screen), `pan` and `fit` (image card), `vid` (full screen crop), `vfit` (video card), `quote` (text card: `[t, "quote", bg_image_or_null, text, highlight, attribution]`).
