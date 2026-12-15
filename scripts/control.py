#!/usr/bin/env python3
"""Start SciVigil jobs, now or on schedule, from one place. The n8n "SciVigil Control" page calls this.

  python scripts/control.py run all|site,shorts,...   run the chosen jobs now, one after another (ignores on/off)
  python scripts/control.py scheduled JOB             a schedule fired: run JOB only if its schedule is on
  python scripts/control.py on|off JOB                turn a job's schedule on or off (kept in work/schedule_state.json)
  python scripts/control.py status                    one line per job: on/off, last result, last run
Jobs and commands come from scripts/schedule.json. Last line: CONTROL_OK ... or CONTROL_FAILED <jobs> (exit 0 / 1).
"""
import datetime, json, os, subprocess, sys, time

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


def run_job(j):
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


def main(argv):
    if not argv: print(__doc__); return 2
    cmd, J = argv[0], jobs()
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
