# SciVigil Shorts (template v3)

One fixed look; scripts fill in the content. Qwen only writes text (the script lines and headlines). Everything else is a script.

- `make_short.py`: the whole run. `py -3.14 shorts\make_short.py space --job DIR` goes pick, write, media, voice, shots, mix, render. `--steps voice,shots,mix,render` reruns only those steps. Nothing is uploaded.
- `voice.py`: Chatterbox voice. Before speaking, every word goes through `scripts/tts_normalize.py` and is looked up in `scripts/lexicon` (CMU dictionary plus `scripts/pronounce.json`). After speaking, Whisper large-v3 hears each sentence with no hint, and every word is compared. A wrong word is re-recorded up to 6 times (8 for the outro). If one is still wrong, the run stops with `VOICE_FLAGGED` and exit 2. Words in no dictionary go to `work/pronounce_review.json`. Run it with the voicetest venv.
- `textcheck.py`: finds lines of text in a picture or video frame (slates, charts, contact sheets, watermarks). Pictures with text are skipped; for videos only the text-free stretches are used.
- `render.py`: the template renderer. `python shorts/render.py JOB_DIR` writes `JOB_DIR/final.mp4`. `--frames 1,5,12` writes preview PNGs. `--cpu` uses libx264 instead of NVENC.
- The voice and the render hold the PC's one-at-a-time lock (`scripts/qwen_lock.py`), because Qwen, the voice and NVENC share the GPU.
- `fonts/`: Inter Display (SIL Open Font License, see `LICENSE-Inter.txt`).

Pictures: each script line gets its own search (NASA for space, Wikimedia Commons for all) and its own best match, scored on the names and things in that line. A picture or clip is used once. With no match, the line gets a fact card with its figure. Pictures are never cropped more than 10%; the rest is shown on a blurred copy.

Job folder: `script.json`, `lines.json`, `credits.json`, `voice_report.json`, `shots.json` (dur, topic, source, shots, ovs, labels), `timing.json`, `mix.wav`, `img/`, `vid/`, `final.mp4`.
Shot kinds: `fit` (whole picture on blur, slow push-in), `vfit` (clip on blur, `[t, "vfit", file, start]`), `fact` (`[t, "fact", figure_or_null, label]`), `quote` (`[t, "quote", bg_image_or_null, text, highlight, attribution]`), and the older `img`, `pan`, `vid`.
