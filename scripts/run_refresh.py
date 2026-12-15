#!/usr/bin/env python3
"""SciVigilance site refresh, end to end, no agent needed. Run it every 3 hours (Windows Task Scheduler:
scripts/windows/install_task.ps1). Works on Windows and Linux.

  python scripts/run_refresh.py               -> full run: pull, fetch, write, audio, publish
  python scripts/run_refresh.py --no-push     -> everything but the git commit/push
  python scripts/run_refresh.py --steps publish   (any of: fetch, write, audio, publish)

Steps
  1. git pull --rebase (so it never fights a manual edit)
  2. fetch   : update_news.py (news + AI + robots + backgrounds), update_shorts.py, X rebuilds from saved raw files
  3. write   : writer.py summaries every run; writer.py explainers when the last ones are older than SV_EXPLAIN_HOURS (5.5)
               writer = Claude Code (claude -p), falls back to local Ollama (see sv_llm.py)
  4. audio   : if the top stories changed, read them aloud with the Chatterbox setup in SV_VOICE_DIR
               (default C:\\Users\\robbi\\ShortsRender\\voicetest); if that isn't there, the old audio is removed
  5. publish : check every data/*.json parses, then commit and push to main (GitHub Pages deploys it)
A step that fails is logged and skipped; the rest still run. Logs: logs/refresh-YYYY-MM-DD.log (kept 14 days)."""
import argparse, datetime, glob, json, os, shutil, subprocess, sys, time, traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, 'scripts')
WORK, LOGS = os.path.join(ROOT, 'work'), os.path.join(ROOT, 'logs')
PY = [sys.executable, '-X', 'utf8']
ENV = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
VOICE_DIR = os.environ.get('SV_VOICE_DIR', r'C:\Users\robbi\ShortsRender\voicetest')
LOG = None


def log(*a):
    line = time.strftime('%H:%M:%S ') + ' '.join(str(x) for x in a)
    print(line, flush=True)
    if LOG: LOG.write(line + '\n'); LOG.flush()


def run(cmd, timeout=1800, cwd=ROOT, tail=25):
    log('$', ' '.join(cmd[1:] if cmd[:3] == PY else cmd))
    try:
        r = subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f'  timed out after {timeout}s'); return None
    for ln in (r.stdout + r.stderr).strip().splitlines()[-tail:]:
        log('  ' + ln)
    if r.returncode != 0: log(f'  exit {r.returncode}')
    return r


def git(*args, timeout=300):
    return run(['git', *args], timeout=timeout)


def step(name, fn, results):
    t0 = time.time()
    try:
        results[name] = fn()
        log(f'== {name} done in {time.time() - t0:.0f}s')
    except Exception:
        log(f'== {name} FAILED\n' + traceback.format_exc())
        results[name] = None


def do_fetch():
    out = {}
    r = run(PY + [os.path.join(SCRIPTS, 'update_news.py')], timeout=2400)
    out['news'] = bool(r and r.returncode == 0)
    for s in ('update_shorts.py', 'update_x.py', 'update_x_featured.py', 'update_x_robots.py'):
        r = run(PY + [os.path.join(SCRIPTS, s)], timeout=600)
        out[s] = bool(r and r.returncode == 0)
    return out


def _writer(*args):
    # Run as a child process so every writer message (and any Claude / Ollama error) lands in the log.
    r = run(PY + [os.path.join(SCRIPTS, 'writer.py'), *args], timeout=5400, tail=80)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return {}


def do_write(force_explain=False):
    res = {'summaries': _writer('summaries')}
    res['explainers'] = _writer('explainers', *(['--force'] if force_explain else []))
    return res


def do_audio(top_changed):
    ts = os.path.join(SCRIPTS, 'top_stories_audio.py')
    d = json.load(open(os.path.join(ROOT, 'data', 'top_stories.json'), encoding='utf-8'))
    if d.get('audio') and not top_changed:
        return 'unchanged'
    vpy = os.path.join(VOICE_DIR, 'venv', 'Scripts', 'python.exe')
    if not os.path.exists(vpy): vpy = os.path.join(VOICE_DIR, 'venv', 'bin', 'python')
    runs = os.path.join(VOICE_DIR, 'runs', 'top-stories')
    if os.path.exists(os.path.join(VOICE_DIR, 'voice_cb.py')) and os.path.exists(vpy) and shutil.which('ffmpeg'):
        wav = os.path.join(runs, 'voice.wav')
        if os.path.exists(wav): os.remove(wav)
        run(PY + [ts, 'script', runs])
        run([vpy, 'voice_cb.py', os.path.join('runs', 'top-stories')], timeout=3600, cwd=VOICE_DIR)
        if os.path.exists(wav):
            r = run(PY + [ts, 'finish', wav])
            if r and r.returncode == 0: return 'chatterbox'
    log('  no voice made (Chatterbox folder, its venv or ffmpeg missing, or it failed); removing old audio')
    run(PY + [ts, 'clear'])
    return 'cleared'


def json_ok():
    bad = []
    for f in glob.glob(os.path.join(ROOT, 'data', '*.json')):
        try: json.load(open(f, encoding='utf-8'))
        except Exception as ex: bad.append(f'{os.path.basename(f)}: {ex}')
    return bad


def do_publish(results, push=True):
    bad = json_ok()
    if bad:
        log('  broken JSON, not publishing:', bad)
        for f in bad: git('checkout', '--', 'data/' + f.split(':')[0])
        return 'blocked'
    git('add', '-A', 'data', 'audio', 'img/backgrounds')
    st = git('status', '--porcelain', '--', 'data', 'audio', 'img/backgrounds')
    if not st or not st.stdout.strip():
        return 'no changes'
    s = (results.get('write') or {}).get('summaries') or {}
    e = (results.get('write') or {}).get('explainers') or {}
    try:
        lat = json.load(open(os.path.join(ROOT, 'data', 'latest.json'), encoding='utf-8'))
        counts = f"news {len(lat.get('articles', []))} / AI {len(lat.get('ai', []))} / robots {len(lat.get('robots', []))}"
    except Exception:
        counts = 'news'
    msg = (f"Site refresh {time.strftime('%Y-%m-%d %H:%M')} PT: {counts}, {s.get('new', 0)} new summaries"
           + (', explainers rewritten' if e.get('changed') else '') + (f" (writer: {e.get('writer') or s.get('writer')})" if (e.get('writer') or s.get('writer')) else ''))
    git('-c', 'user.name=SciVigil Bot', '-c', 'user.email=scivigil-bot@users.noreply.github.com', 'commit', '-q', '-m', msg)
    if not push:
        return 'committed (not pushed)'
    for attempt in range(3):
        r = git('push', 'origin', 'HEAD:main', timeout=600)
        if r and r.returncode == 0: return 'pushed'
        git('pull', '--rebase', '-X', 'theirs', 'origin', 'main')
        time.sleep(10)
    return 'push failed'


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument('--steps', default='fetch,write,audio,publish')
    ap.add_argument('--no-push', action='store_true')
    ap.add_argument('--force-explainers', action='store_true')
    a = ap.parse_args()
    steps = set(a.steps.split(','))
    os.makedirs(WORK, exist_ok=True); os.makedirs(LOGS, exist_ok=True)
    for f in glob.glob(os.path.join(LOGS, 'refresh-*.log')):
        if time.time() - os.path.getmtime(f) > 14 * 86400: os.remove(f)
    LOG = open(os.path.join(LOGS, time.strftime('refresh-%Y-%m-%d.log')), 'a', encoding='utf-8')
    lock = os.path.join(WORK, 'refresh.lock')
    if os.path.exists(lock) and time.time() - os.path.getmtime(lock) < 3 * 3600:
        log('another refresh is still running (work/refresh.lock); exiting'); return 0
    open(lock, 'w').write(str(os.getpid()))
    t0 = time.time(); results = {}
    try:
        log(f'===== SciVigilance refresh start ({", ".join(sorted(steps))})')
        if 'publish' in steps and not a.no_push:
            git('pull', '--rebase', '--autostash', 'origin', 'main')
        if 'fetch' in steps: step('fetch', do_fetch, results)
        if 'write' in steps: step('write', lambda: do_write(a.force_explainers), results)
        if 'audio' in steps:
            top_changed = bool(((results.get('write') or {}).get('explainers') or {}).get('top_changed'))
            step('audio', lambda: do_audio(top_changed), results)
        if 'publish' in steps: step('publish', lambda: do_publish(results, push=not a.no_push), results)
        log(f'===== done in {time.time() - t0:.0f}s: ' + json.dumps({k: v for k, v in results.items()}, default=str)[:600])
    finally:
        os.remove(lock)
    return 0


if __name__ == '__main__':
    sys.exit(main())
