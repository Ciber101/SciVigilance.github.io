# SciVigilance

**Daily news from the edge of everything we know.**

A multi-page static site for daily space and science news, built for GitHub Pages. Vanilla HTML/CSS/JS — no build step.

## Pages
- `Digest.html` — homepage: hero, Daily Digest, Daily X / mission social, Shorts, newsletter signup
- `news.html`, `ai.html`, `posts.html`, `voices.html`, `shorts.html`, `archive.html`
- `about.html`, `newsletter.html`, `404.html`

## Data
- `data/latest.json` — digest feed (date, tagline, articles[], ai[])
- `data/xposts.json` / `data/xfeatured.json` — Latest from X / Frontier Voices
- `data/shorts.json` — latest YouTube Shorts
- `data/backgrounds.json` — hourly background pool manifest (local files under `img/backgrounds/`)

## Notes
- All stories keep their original source links and images.
- Deploy: push to `main` on `Ciber101/SciVigilance.github.io`.

## Local preview
Serve the folder with any static server, e.g. `python -m http.server` or `npx serve`, then open `Digest.html` (`index.html` only redirects there).

## Site refresh (twice a day, fully scripted)
One command does the whole refresh end to end and pushes to `main`:

```bash
python scripts/run_refresh.py            # pull, fetch, write, audio, publish
python scripts/run_refresh.py --no-push  # dry run: everything but the push
```

It runs from the n8n SciVigil Control workflow at 5:15 AM and 6:00 PM PT (`scripts/schedule.json`). The top stories voice runs only between 5:30 PM and 6 AM, so a daytime run leaves it for the next scheduled one; `--audio-now` forces it.
One-time setup: `powershell -ExecutionPolicy Bypass -File scripts\windows\install_task.ps1 -RunNow`.
Needs Python 3, git (signed in to push), and Ollama with a Qwen model for the few writing gaps. Logs go to `logs/` (not committed).

What it does:
1. `git pull --rebase`
2. `update_news.py` (science, AI, robots feeds + background pool), `update_shorts.py`, X rebuilds from the saved raw files
3. `writer.py`: card explainers for new cards every run; "Top stories, explained" and the Science / AI / Robots explainers every ~6 hours (`SV_EXPLAIN_HOURS`)
4. Top stories read-aloud with the Chatterbox voice in `SV_VOICE_DIR` when the stories change (old audio is removed if the voice setup isn't found)
5. checks every `data/*.json` parses, commits, pushes

Scripts do nearly everything. Card summaries are built by script from the publisher's own description (whole sentences, no opinion or hype words, no first person, credited on the page). The local model set in `scripts/llm.json` (qwen4_fast on port 8084, with the old Ollama setup as fallback when that server isn't running) is called only for an item with no usable description, and for the top stories and section write-ups twice a day (`SV_EXPLAIN_HOURS`, default 11.5). Claude is not used unless `SV_WRITER=auto` or `claude`. Python checks every model line: stories can only cite articles the script fetched, sentences with numbers not in the source or opinion words are dropped, and `data/blocklist.json` is honored. `SV_WRITER=files` writes the prompt to `work/llm/` so a run can be tested by hand.

The old single steps still work on their own (`update_news.py`, `update_background.py`, `update_x*.py`, `update_shorts.py`). `summarize.py` is replaced by `writer.py summaries`.

### Backgrounds (`scripts/update_background.py`)
- Builds a pool of **~150+** real space photos stored as compressed ~1920px JPGs in `img/backgrounds/`.
- Sources (reuse-with-credit only): **NASA public domain**, **ESA/Webb & ESA/Hubble CC BY 4.0**, **NOIRLab / Vera C. Rubin CC BY 4.0**.
- Optionally folds in today's **NASA APOD** (image + public domain only) as `apod-today`.
- The browser rotates **hourly** (UTC hour since epoch modulo pool size), with crossfade, preload of the next image, dark overlay, and subtle credit. No extra refresh needed for the hourly change.

### Ticker
The top ticker lists news, X posts, and Shorts. Each item links to a stable `#anchor` on the matching page (`news.html`, `posts.html`, `shorts.html`) with smooth scroll + brief highlight.

## Rockets, agencies & tech advancements section rule
RULE (marc, Oct 28 2026): homepage "Rockets, agencies & tech advancements" section (Digest.html #featuredGrid) shows ONLY group "space" accounts (js/main.js filters it). Content must be rockets / space agencies / launch companies + NON-AI tech advancements (biotech, energy, materials, hardware). NO AI, NO robots, NO basic science (astronomy images, physics, biology, climate, research/discovery posts). update_x_featured.py enforces it with space_ok() (NOT_SPACE_AI / NOT_SPACE_ROBOT / NOT_SPACE_SCIENCE, err on excluding); @elonmusk additionally must match SPACE_OR_TECH. Never put AI accounts (e.g. @MistralAI) in group space. AI and robot accounts stay on voices.html (all groups) and in their own homepage sections. Don't loosen these filters.

## Section scope rules
RULE (marc, Oct 28 2026) section scopes, enforced in code, don't loosen: Core Sciences (homepage digestGrid + news.html) = science only. NATURAL SCIENCES ONLY (marc, Oct 28 2026): biology, chemistry, physics, astronomy/space science, earth/climate/geology, medicine/health, paleontology. update_news.py news() drops titles matching NOT_NATURAL (social science, policy, economics, law, rights/treaties, homelessness, education, "science of roller coasters"/sports/food, math, careers/mentor profiles, first-person features) and drops any story with no natural-science topic keyword (TAGS minus Tech). Lean toward excluding. js/main.js hides AI-tagged items there (the AI mix-in in latest.json "articles" still feeds the ticker/newsletter). update_news.py news() drops titles matching NOT_SCIENCE (AI, robots, data centers, movies/trailers, software, elections/campaign ads, deals). Topic tags come from tag_for(), which scores with word boundaries, counts title hits 3x and lets the feed field win ties (so 'starvation' is no longer Space). AI section = data.ai (AI feeds only). Robots section = latest.json robots: needs ROBOT_STRONG (a real robot / drone / humanoid / self-driving word; "autonomous agents", "edge AI" and "automation" alone don't count), and drops award/nomination/acquisition titles (NOT_ROBOT). Rockets section: see the rule below. Shorts subtitle: "space, science and AI Shorts" (the channel posts all three).

## Topic pages and explainers
RULE (marc, Oct 28 2026) topic pages + explainers: news.html = "Science News", ai.html = "AI News", robots.html = "Robotics News". Each page shows "X, explained" at the top (data/science_stories.json, data/ai_stories.json, data/robot_stories.json, same format as top_stories.json plus optional "image": {"url","credit","alt"} shown under each summary), then the full card feed for that topic. The JS shows only explainers dated within the last 2 days (PT) and hides the block when there are none. Explainers come only from free sources read in full (real facts, attributed, no invented numbers). Science = natural sciences only, AI = AI, Robotics = robots. Validate with python3 scripts/robot_stories_check.py data/<file>.json. No audio for these. Homepage cards: Core Sciences card goes to news.html#science-stories, AI card to ai.html#ai-stories, Robots card to robots.html#robot-stories, Science in 280 card to posts.html, Rockets card to voices.html#voices-space (Voices filtered to the Space group). Archive page has a client-side search box (title + summary). No "signal" jargon in site copy (brand SciVigilance stays).
