#!/usr/bin/env python3
"""SciVigilance site refresh, end to end, no agent needed. Runs twice a day from the n8n SciVigil Control workflow
(scripts/schedule.json; the old Windows task in scripts/windows/install_task.ps1 is retired). Works on Windows and Linux.

  python scripts/run_refresh.py               -> full run: pull, fetch, write, audio, publish
  python scripts/run_refresh.py --no-push     -> everything but the git commit/push
  python scripts/run_refresh.py --steps publish   (any of: fetch, write, audio, publish)

Steps
  1. git pull --rebase (so it never fights a manual edit)
  2. fetch   : update_news.py (news + AI + robots + backgrounds), update_shorts.py, X rebuilds from saved raw files
  3. write   : writer.py summaries every run, built by script from the publisher's own description; local Qwen only
               fills gaps. writer.py explainers (top stories and sections) by local Qwen when older than
               SV_EXPLAIN_HOURS (11.5). Claude is used only if SV_WRITER=auto or claude (see sv_llm.py).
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


def run(cmd, timeout=1800, cwd=ROOT, tail=25, env=None):
    log('$', ' '.join(cmd[1:] if cmd[:3] == PY else cmd))
    try:
        r = subprocess.run(cmd, cwd=cwd, env=env or ENV, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f'  timed out after {timeout}s'); return None
    for ln in (r.stdout + r.stderr).strip().splitlines()[-tail:]:
        log('  ' + ln)
    if r.returncode != 0: log(f'  exit {r.returncode}')
    return r


BOT = ['-c', 'user.name=SciVigil Bot', '-c', 'user.email=scivigil-bot@users.noreply.github.com']


def git(*args, timeout=300):
    # Every git call carries the bot identity, so a rebase never stops to ask who is committing.
    return run(['git', *BOT, *args], timeout=timeout)


def ok(r): return bool(r) and r.returncode == 0


def ensure_identity():
    # Also store the bot identity in the repo's own config, so any git call (a rebase's inner commits,
    # an older copy of this script, a manual fix) can commit without asking who it is.
    for k, v in (('user.name', 'SciVigil Bot'), ('user.email', 'scivigil-bot@users.noreply.github.com')):
        r = run(['git', 'config', '--local', '--get', k], timeout=30)
        if not ok(r) or not r.stdout.strip(): run(['git', 'config', '--local', k, v], timeout=30)


_SELF = open(os.path.abspath(__file__), 'rb').read()


DATA_DIRS = ('data', 'audio', 'img/backgrounds', 'img/x')


def data_paths():
    """The site data folders that exist on disk or in git. Git stops a whole add or checkout on one missing path
    (Dec 15, 6 PM: no audio folder after a failed voice, so nothing was committed)."""
    out = []
    for p in DATA_DIRS:
        if os.path.exists(os.path.join(ROOT, p)): out.append(p); continue
        r = run(['git', 'ls-files', '--', p], timeout=60, tail=1)
        if r is not None and r.returncode == 0 and r.stdout.strip(): out.append(p)
    return out


def git_clean_state():
    # A rebase or merge left half done (crash, power cut, conflict) would block every later run.
    gd = os.path.join(ROOT, '.git')
    if os.path.isdir(os.path.join(gd, 'rebase-merge')) or os.path.isdir(os.path.join(gd, 'rebase-apply')):
        log('  a rebase was left unfinished; aborting it'); git('rebase', '--abort')
    if os.path.exists(os.path.join(gd, 'MERGE_HEAD')):
        log('  a merge was left unfinished; aborting it'); git('merge', '--abort')
    u = git('diff', '--name-only', '--diff-filter=U')
    if ok(u) and u.stdout.strip():
        log('  files left in conflict; resetting the data folders to the last commit')
        git('reset', '-q'); git('checkout', 'HEAD', '--', *data_paths())


def sync():
    r = git('pull', '--rebase', '--autostash', '-X', 'theirs', 'origin', 'main', timeout=600)
    if not ok(r):
        git_clean_state()
    return ok(r)


def step(name, fn, results):
    t0 = time.time()
    try:
        results[name] = fn()
        log(f'== {name} done in {time.time() - t0:.0f}s')
    except Exception:
        log(f'== {name} FAILED\n' + traceback.format_exc())
        results[name] = 'FAILED'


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


AUDIO_PENDING = os.path.join(ROOT, 'work', 'top_stories_audio_pending')
NIGHT = os.environ.get('SV_AUDIO_HOURS', '17:30-06:00')  # GPU voice allowed: the 6 PM and 5:15 AM runs (Tommy, Dec 15), not daytime runs


def night(now=None):
    now = now or datetime.datetime.now()
    a, b = [datetime.time(*map(int, x.split(':'))) for x in NIGHT.split('-')]
    t = now.time()
    return (a <= t or t < b) if a > b else (a <= t < b)


AUDIO_WHY = ['']


def audio_why(v):
    """One short reason from the voice run, for the run's last line (n8n shows only that line)."""
    if v is None: return 'voice timed out'
    out = [l.strip() for l in ((v.stdout or '') + (v.stderr or '')).splitlines() if l.strip()]
    if v.returncode == 0: return ''
    flags = [l[6:].strip() for l in out if l.startswith('FLAG:')]
    if flags: return 'voice flagged ' + ' | '.join(flags)[:160]
    last = next((l for l in reversed(out) if l.startswith(('VOICE_', 'Traceback')) or 'Error' in l), out[-1] if out else '')
    return f'voice exit {v.returncode}: {last[:160]}'


def do_audio(top_changed):
    """Top stories read aloud. The Chatterbox voice is heavy GPU work, so outside 5:30 PM to 6 AM (a daytime "Run now") it
    only notes that new audio is needed; the next scheduled run makes it. Until then js/main.js hides the button for stale audio."""
    ts = os.path.join(SCRIPTS, 'top_stories_audio.py')
    d = json.load(open(os.path.join(ROOT, 'data', 'top_stories.json'), encoding='utf-8'))
    if top_changed or not d.get('audio'):
        os.makedirs(os.path.dirname(AUDIO_PENDING), exist_ok=True); open(AUDIO_PENDING, 'w').close()
    if not os.path.exists(AUDIO_PENDING):
        return 'unchanged'
    if not night() and '--audio-now' not in sys.argv:
        log(f'  top stories audio waits for the next run inside {NIGHT} so the GPU stays free by day')
        return 'deferred'
    vpy = os.path.join(VOICE_DIR, 'venv', 'Scripts', 'python.exe')
    if not os.path.exists(vpy): vpy = os.path.join(VOICE_DIR, 'venv', 'bin', 'python')
    vcb = os.path.join(ROOT, 'shorts', 'voice.py')  # same voice and word-by-word check as the shorts, holds the GPU lock
    runs = os.path.join(VOICE_DIR, 'runs', 'top-stories')
    if os.path.exists(vcb) and os.path.exists(vpy) and shutil.which('ffmpeg'):
        wav = os.path.join(runs, 'voice.wav')
        if os.path.exists(wav): os.remove(wav)
        run(PY + [ts, 'script', runs])
        env = {**ENV, 'PYTHONIOENCODING': 'utf-8', 'SV_JOB': 'site-voice', 'SV_LOCK_WAIT': '5400'}
        v = run([vpy, vcb, runs], timeout=7200, cwd=VOICE_DIR, env=env)
        why = audio_why(v)
        if why: AUDIO_WHY[0] = why
        if v is not None and v.returncode == 2:  # a word still sounded wrong after every take: ship no audio
            log('  voice check flagged a word (see voice_report.json); old audio stays hidden')
            if os.path.exists(wav): os.remove(wav)
        if os.path.exists(wav):
            r = run(PY + [ts, 'finish', wav])
            if r and r.returncode == 0:
                os.remove(AUDIO_PENDING); return 'chatterbox'
    log('  no voice made (voice venv, ffmpeg or the GPU lock); old audio stays hidden until a later run')
    return 'FAILED' if night() else 'deferred'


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
        for f in bad: git('checkout', 'HEAD', '--', 'data/' + f.split(':')[0])
        return 'blocked'
    if not ok(git('add', '-A', '--', *data_paths())):
        return 'add failed'
    st = git('status', '--porcelain', '--', *data_paths())
    if not st or not st.stdout.strip():
        # Nothing new, but an earlier run may have committed and failed to push: send that up now.
        ahead = git('rev-list', '--count', 'origin/main..HEAD')
        if not push or not ok(ahead) or ahead.stdout.strip() == '0':
            return 'no changes'
        log(f'  {ahead.stdout.strip()} earlier commit(s) not on GitHub yet; pushing them')
        return push_main()
    s = (results.get('write') if isinstance(results.get('write'), dict) else {}).get('summaries') or {}
    e = (results.get('write') if isinstance(results.get('write'), dict) else {}).get('explainers') or {}
    try:
        lat = json.load(open(os.path.join(ROOT, 'data', 'latest.json'), encoding='utf-8'))
        counts = f"news {len(lat.get('articles', []))} / AI {len(lat.get('ai', []))} / robots {len(lat.get('robots', []))}"
    except Exception:
        counts = 'news'
    msg = (f"Site refresh {time.strftime('%Y-%m-%d %H:%M')} PT: {counts}, {s.get('new', 0)} new summaries"
           + (', explainers rewritten' if e.get('changed') else '') + (f" (writer: {e.get('writer') or s.get('writer')})" if (e.get('writer') or s.get('writer')) else ''))
    if not ok(git('commit', '-q', '-m', msg)):
        return 'commit failed'
    if not push:
        return 'committed (not pushed)'
    return push_main()


def push_main():
    for attempt in range(3):
        if ok(git('push', 'origin', 'HEAD:main', timeout=600)):
            # Only call it pushed once GitHub's main really has this run's data.
            git('fetch', '-q', 'origin', 'main')
            if ok(git('merge-base', '--is-ancestor', 'HEAD', 'origin/main')):
                return 'pushed'
            log('  push said ok but GitHub main does not match this run; retrying')
        if not sync():
            log('  could not rebase onto GitHub main; this run stays committed locally and goes up next run')
            return 'push failed'
        time.sleep(10)
    return 'push failed'


def carry_over():
    """Data an earlier run wrote but never published (its publish failed or it stopped) is committed before this run
    starts over, so those summaries reach the site instead of being thrown away."""
    st = git('status', '--porcelain', '--', *data_paths())
    if not ok(st) or not st.stdout.strip() or json_ok(): return
    git('add', '-A', '--', *data_paths())
    if ok(git('commit', '-q', '-m', f"Site refresh {time.strftime('%Y-%m-%d %H:%M')} PT: data from the last run that did not publish")):
        log('  committed data left by an earlier run that did not publish')


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument('--steps', default='fetch,write,audio,publish')
    ap.add_argument('--no-push', action='store_true')
    ap.add_argument('--force-explainers', action='store_true')
    ap.add_argument('--audio-now', action='store_true', help='make the top stories audio now, even by day')
    a = ap.parse_args()
    steps = set(a.steps.split(','))
    os.makedirs(WORK, exist_ok=True); os.makedirs(LOGS, exist_ok=True)
    for f in glob.glob(os.path.join(LOGS, 'refresh-*.log')):
        if time.time() - os.path.getmtime(f) > 14 * 86400: os.remove(f)
    LOG = open(os.path.join(LOGS, time.strftime('refresh-%Y-%m-%d.log')), 'a', encoding='utf-8')
    lock = os.path.join(WORK, 'refresh.lock')
    if os.path.exists(lock) and time.time() - os.path.getmtime(lock) < 3 * 3600:
        log('another refresh is still running (work/refresh.lock); exiting'); print('REFRESH_BUSY another refresh is running', flush=True); return 0
    open(lock, 'w').write(str(os.getpid()))
    t0 = time.time(); results = {}; relaunched = False
    try:
        log(f'===== SciVigilance refresh start ({", ".join(sorted(steps))})')
        ensure_identity()
        git_clean_state()
        if 'fetch' in steps:
            # Data left half written by a crashed run gets rebuilt anyway; drop it so the pull can't conflict.
            carry_over()
            git('checkout', '--', *data_paths())
        if 'publish' in steps and not a.no_push and not sync():
            log('  pull from GitHub failed; carrying on with the local copy')
        if os.environ.get('SV_REFRESH_REEXEC') != '1' and open(os.path.abspath(__file__), 'rb').read() != _SELF:
            # The pull brought a newer copy of this script: run that one, so fixes apply on this run already.
            log('  run_refresh.py changed on GitHub; restarting with the new copy')
            os.remove(lock); LOG.close(); relaunched = True
            return subprocess.call([sys.executable, os.path.abspath(__file__), *sys.argv[1:]],
                                   env={**os.environ, 'SV_REFRESH_REEXEC': '1'})
        if 'fetch' in steps: step('fetch', do_fetch, results)
        if 'write' in steps: step('write', lambda: do_write(a.force_explainers), results)
        if 'audio' in steps:
            top_changed = bool(((results.get('write') if isinstance(results.get('write'), dict) else {}).get('explainers') or {}).get('top_changed'))
            step('audio', lambda: do_audio(top_changed), results)
        if 'publish' in steps: step('publish', lambda: do_publish(results, push=not a.no_push), results)
        if 'write' in steps:  # keep the week's stories for the Sunday newsletter (no network, no AI)
            try:
                import newsletter; newsletter.collect()
            except Exception as x: log(f'  newsletter collect skipped: {x}')
        if 'publish' in steps and results.get('publish') not in ('pushed', 'no changes', 'committed (not pushed)'):
            log(f"===== PUBLISH FAILED: {results.get('publish')}")
        log(f'===== done in {time.time() - t0:.0f}s: ' + json.dumps({k: v for k, v in results.items()}, default=str)[:600])
    finally:
        if not relaunched: os.remove(lock)
    bad = 'publish' in steps and results.get('publish') not in ('pushed', 'no changes', 'committed (not pushed)')
    failed = [k for k, v in results.items() if v == 'FAILED']
    print(f"{'REFRESH_FAILED' if bad else 'REFRESH_OK'} publish={results.get('publish', '-')} minutes={(time.time() - t0) / 60:.0f}"
          + (f" failed_steps={','.join(failed)}" if failed else '') + (f" audio_why={AUDIO_WHY[0]}" if AUDIO_WHY[0] else ''), flush=True)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
