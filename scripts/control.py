#!/usr/bin/env python3
"""Start SciVigil jobs, now or on schedule, from one place. The n8n "SciVigil Control" page calls this.

  python scripts/control.py run all|site,shorts,...   run the chosen jobs now, one after another (ignores on/off)
  python scripts/control.py scheduled JOB             a schedule fired: run JOB only if its schedule is on
  python scripts/control.py on|off JOB                turn a job's schedule on or off (kept in work/schedule_state.json)
  python scripts/control.py status                    one line per job: on/off, last result, last run
  python scripts/control.py testshort short-test-vN[-space|-ai|-robots] [STEPS]
                                                      a test short for review: pulls this repo, renders
                                                      ~/ShortsRender/short-test-vN (STEPS: comma list of make_short
                                                      steps, default all), pushes the review pack to the private repo
                                                      Ciber101/shorts-render-review (branch claude/shorts-render-review)
                                                      and prints testshort: SHORT_OK|SHORT_FAILED, length, review commit
Jobs and commands come from scripts/schedule.json. Last line: CONTROL_OK ... or CONTROL_FAILED <jobs> (exit 0 / 1).
"""
import datetime, hashlib, json, os, re, shutil, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHED = os.path.join(ROOT, 'scripts', 'schedule.json')
STATE = os.path.join(ROOT, 'work', 'schedule_state.json')
LOGDIR = os.path.join(ROOT, 'work', 'logs')
ORDER = ['site', 'newsletter', 'shorts', 'longform']   # x runs inside n8n


def jload(p, d):
    try: return json.load(open(p, encoding='utf-8'))
    except Exception: return d


def jobs(): return {j['id']: j for j in jload(SCHED, {}).get('jobs', [])}


def state(): return jload(STATE, {})


def save_state(s):
    os.makedirs(os.path.dirname(STATE), exist_ok=True); json.dump(s, open(STATE, 'w', encoding='utf-8'), indent=1)


def enabled(j): return state().get(j['id'], {}).get('enabled', j.get('enabled', False))


def now(): return datetime.datetime.now().strftime('%Y-%m-%d %H:%M')


def give_back_gpu(who='control'):
    """Start qwen4_fast again if a GPU step stopped it (scripts/gpu_room.py). Waits for the PC lock so no job is mid-GPU."""
    try:
        sys.path.insert(0, os.path.join(ROOT, 'scripts'))
        import gpu_room, qwen_lock
        if not gpu_room.stopped_by_us(): return
        if qwen_lock.acquire(who, wait=3 * 3600, hold=1200, pid=os.getpid()):
            try: gpu_room.restore()
            finally: qwen_lock.release(who)
    except Exception as e:
        print('could not start the writer model again:', e)


def run_job(j):
    try: return _run_job(j)
    finally: give_back_gpu(j['id'] + '-done')


def _run_job(j):
    if not j.get('command'): return 'SKIPPED', f"{j['name']} runs inside n8n"
    os.makedirs(LOGDIR, exist_ok=True)
    log = os.path.join(LOGDIR, f"{j['id']}-{datetime.date.today().isoformat()}.log")
    limit = max(30, int(j.get('typical_minutes', 30)) * 4) * 60
    command = j['command'].replace('py -3.14 ', f'"{sys.executable}" ')  # same Python that runs this file
    if os.name != 'nt': command = command.replace('\\', '/')
    t0 = time.time()
    try:
        r = subprocess.run(command, shell=True, cwd=ROOT, capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=limit, env={**os.environ, 'PYTHONUTF8': '1', 'SV_JOB': j['id']})
        out, code = (r.stdout or '') + (r.stderr or ''), r.returncode
    except subprocess.TimeoutExpired as x:
        out, code = str(x.stdout or '') + f'\nTIMEOUT after {limit // 60} min', 124
    open(log, 'a', encoding='utf-8').write(f'\n===== {now()} {j["command"]}\n{out}\n===== exit {code}\n')
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    ok_word = j.get('ok') or ''
    last = next((l for l in reversed(lines) if l.split(' ')[0].endswith(('_OK', '_FAILED', '_BUSY'))), lines[-1] if lines else '')
    ok = code == 0 and (not ok_word or ok_word in out)
    s = state(); s.setdefault(j['id'], {}).update(last=('OK' if ok else 'FAILED'), last_line=last[:200], last_run=now(),
                                                   minutes=round((time.time() - t0) / 60, 1))
    save_state(s)
    return ('OK' if ok else 'FAILED'), last[:200]


SHORTS_DIR = os.environ.get('SV_SHORTS_DIR') or os.path.join(os.path.expanduser('~'), 'ShortsRender')
REVIEW_REPO = os.path.join(SHORTS_DIR, 'review-repo')
REVIEW_URL, REVIEW_BRANCH = 'https://github.com/Ciber101/shorts-render-review.git', 'claude/shorts-render-review'
MAKE_STEPS = ['pick', 'media', 'rank', 'write', 'place', 'voice', 'shots', 'mix', 'render', 'review']
TEST_LOCK = os.path.join(ROOT, 'work', 'testshort.lock')


def git(args, cwd):
    r = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace')
    return r.returncode, (r.stdout or '') + (r.stderr or '')


def alive(pid):
    try:
        if os.name == 'nt':
            r = subprocess.run(['tasklist', '/FI', f'PID eq {pid}', '/NH'], capture_output=True, text=True)
            return str(pid) in (r.stdout or '')
        os.kill(pid, 0); return True
    except Exception: return False


def push_review(name, job, out, steps=()):
    """Copy the review pack (or what exists after a failure) to the private review repo and push. Returns the commit."""
    if not os.path.isdir(os.path.join(REVIEW_REPO, '.git')):
        c, o = git(['clone', '-q', '-b', REVIEW_BRANCH, REVIEW_URL, REVIEW_REPO], SHORTS_DIR)
        if c: return None, 'clone failed: ' + o.strip()[-200:]
    c, url = git(['remote', 'get-url', 'origin'], REVIEW_REPO)
    if 'Ciber101/shorts-render-review' not in url: return None, 'review repo remote is not Ciber101/shorts-render-review'
    git(['checkout', '-q', REVIEW_BRANCH], REVIEW_REPO); git(['pull', '-q', '--rebase', 'origin', REVIEW_BRANCH], REVIEW_REPO)
    dst = os.path.join(REVIEW_REPO, name)
    shutil.rmtree(dst, ignore_errors=True); os.makedirs(dst, exist_ok=True)
    # the review folder only when this run made it (an older one holds the last render's plan and storyboard)
    if 'review' in steps and os.path.isdir(os.path.join(job, 'review')): shutil.copytree(os.path.join(job, 'review'), dst, dirs_exist_ok=True)
    for f in ['voice_report.json', 'plan.json', 'storyboard.jpg', 'shots.json', 'timing.json', 'lines.json', 'credits.json',
              'rank.json', 'script.json', 'pronounce_review.json', 'meta.json', 'source.json', 'story.json', 'rejected.json']:  # the job's own files are always the newest
        if os.path.exists(os.path.join(job, f)): shutil.copy(os.path.join(job, f), dst)
    sk = os.path.join(job, 'text_skipped')
    if os.path.isdir(sk): shutil.copytree(sk, os.path.join(dst, 'text_skipped'), dirs_exist_ok=True)   # pictures dropped for text
    art = os.path.join(job, 'art')
    if os.path.isdir(art):   # the article page shots and where their words are, for the frame check
        os.makedirs(os.path.join(dst, 'art'), exist_ok=True)
        for f in os.listdir(art):
            if f.endswith(('.jpg', '.json', '.html')): shutil.copy(os.path.join(art, f), os.path.join(dst, 'art'))   # pages too, to check crops
    open(os.path.join(dst, 'run_output.txt'), 'w', encoding='utf-8').write(out[-200000:])
    try:   # this job's Claude calls (time, tokens, cost), so the cost per short can be read
        rows = [l for l in open(os.path.join(ROOT, 'work', 'claude_usage.jsonl'), encoding='utf-8') if f'"job": "{name}"' in l]
        if rows: open(os.path.join(dst, 'claude_usage.jsonl'), 'w', encoding='utf-8').writelines(rows)
    except OSError: pass
    git(['add', '-A', name], REVIEW_REPO)
    c, o = git(['-c', 'user.name=Ciber101', '-c', 'user.email=Ciber101@users.noreply.github.com', 'commit', '-q', '-m',
                f'{name} review pack {now()}'], REVIEW_REPO)
    c, o = git(['push', '-q', 'origin', f'HEAD:{REVIEW_BRANCH}'], REVIEW_REPO)
    if c: return None, 'push failed: ' + o.strip()[-200:]
    return git(['rev-parse', '--short', 'HEAD'], REVIEW_REPO)[1].strip(), ''


def testshort(argv):
    name = argv[0] if argv else ''
    mt = re.fullmatch(r'short-test-v\d+(?:-(space|ai|robots))?', name)   # short-test-v6-robots: a robots story (default space)
    if not mt: print('testshort: SHORT_FAILED job name must look like short-test-v5 or short-test-v6-robots'); return 1
    slot = mt.group(1) or 'space'
    steps = argv[1] if len(argv) > 1 else ','.join(MAKE_STEPS)
    pick_slot = [x for x in steps.split(',') if x in ('space', 'ai', 'robots')]   # 'robots,pick,media,...' from the n8n form
    if pick_slot:
        slot = pick_slot[0]; steps = ','.join(x for x in steps.split(',') if x not in ('space', 'ai', 'robots')) or ','.join(MAKE_STEPS)
    if not os.environ.get('SV_REEXEC'):  # newest code first; if this file changed, run the new copy
        me = os.path.abspath(__file__); h = hashlib.sha1(open(me, 'rb').read()).hexdigest()
        c, o = git(['pull', '-q', '--rebase', '--autostash'], ROOT)
        if c: print('testshort: SHORT_FAILED git pull: ' + o.strip()[-200:]); return 1
        if hashlib.sha1(open(me, 'rb').read()).hexdigest() != h:
            return subprocess.run([sys.executable, me, 'testshort', *argv], env={**os.environ, 'SV_REEXEC': '1'}).returncode
    # steps are checked after the pull, so a step added in the newest code is known
    if any(x not in MAKE_STEPS for x in steps.split(',')): print(f'testshort: SHORT_FAILED unknown step in {steps}'); return 1
    os.makedirs(os.path.dirname(TEST_LOCK), exist_ok=True)
    try: pid = int(open(TEST_LOCK).read().split()[0])
    except Exception: pid = 0
    if pid and alive(pid): print(f'testshort: SHORT_FAILED a test render is already running (pid {pid})'); return 1
    open(TEST_LOCK, 'w').write(f'{os.getpid()} {now()} {name}')
    try:
        job = os.path.join(SHORTS_DIR, name); t0 = time.time()
        try:
            r = subprocess.run([sys.executable, '-X', 'utf8', os.path.join(ROOT, 'shorts', 'make_short.py'), slot, '--job', job,
                                '--steps', steps], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace',
                               timeout=3 * 3600, env={**os.environ, 'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8'})
            out, code = (r.stdout or '') + (r.stderr or ''), r.returncode
        except subprocess.TimeoutExpired as x:
            out, code = str(x.stdout or '') + '\nTIMEOUT after 3 hours', 124
        os.makedirs(job, exist_ok=True); open(os.path.join(job, 'run_output.txt'), 'w', encoding='utf-8').write(out)
        lines = [l.strip() for l in out.splitlines() if l.strip()]
        ok = code == 0 and any(l.startswith('SHORT_OK') for l in lines)
        why = '' if ok else next((l for l in reversed(lines) if re.match(r'\w+_(FAILED|FLAGGED)|Traceback|\w+Error', l)), lines[-1] if lines else 'no output')
        length = None
        for f, k in (('review/timeline.json', 'length'), ('timing.json', 'duration')):
            try: length = json.load(open(os.path.join(job, f), encoding='utf-8'))[k]; break
            except Exception: pass
        commit, err = push_review(name, job, out, steps.split(','))
        print(f"testshort: {'SHORT_OK' if ok else 'SHORT_FAILED ' + why[:160]} | length {length if length is not None else '-'} s"
              f" | {round((time.time() - t0) / 60, 1)} min | review {commit or 'NOT PUSHED ' + err}")
        step = next((l.split('==', 1)[1].strip() for l in reversed(lines) if l.startswith('== ')), '?')   # the last step started
        print('CONTROL_OK testshort' if ok and commit else
              f"CONTROL_FAILED testshort: step {step}: {(why if not ok else 'review pack not pushed: ' + err)[:300]}")
        return 0 if ok and commit else 1
    finally:
        try: os.remove(TEST_LOCK)
        except Exception: pass
        give_back_gpu('testshort-done')


def main(argv):
    if not argv: print(__doc__); return 2
    cmd, J = argv[0], jobs()
    if cmd == 'testshort': return testshort(argv[1:])
    if cmd == 'status':
        for k, j in J.items():
            st = state().get(k, {})
            print(f"{k}: {'on' if enabled(j) else 'off'} ({j.get('status')}), when: {j.get('when')}, last: {st.get('last', '-')} {st.get('last_run', '')} {st.get('last_line', '')}")
        print('CONTROL_OK status'); return 0
    if cmd in ('on', 'off'):
        names = [n for n in (argv[1] if len(argv) > 1 else '').split(',') if n in J]
        if not names: print('CONTROL_FAILED unknown job'); return 1
        s = state()
        for n in names: s.setdefault(n, {})['enabled'] = cmd == 'on'
        save_state(s); print(f"CONTROL_OK {', '.join(names)} schedule turned {cmd}"); return 0
    if cmd in ('run', 'scheduled'):
        arg = argv[1] if len(argv) > 1 else ''
        names = [n for n in ORDER if n in J] if arg == 'all' else [n for n in ORDER if n in arg.split(',') and n in J]
        if not names: print('CONTROL_FAILED no known job named'); return 1
        failed, done = [], []
        for n in names:
            j = J[n]
            if cmd == 'scheduled' and not enabled(j):
                print(f'{n}: SKIPPED schedule is off'); continue
            if cmd == 'run' and str(j.get('status', '')).startswith('planned'):
                print(f'{n}: SKIPPED not built yet'); continue
            res, line = run_job(j)
            print(f'{n}: {res} {line}', flush=True)
            (failed if res == 'FAILED' else done).append(n)
        print(f"CONTROL_FAILED {','.join(failed)}" if failed else f"CONTROL_OK {','.join(done) or 'nothing to run'}")
        return 1 if failed else 0
    print(__doc__); return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
