#!/usr/bin/env python3
"""One Qwen job at a time on the PC. Every script and the n8n X bot take this lock before calling Ollama.

Lock file: SV_QWEN_LOCK, default  C:\\Users\\robbi\\.scivigil\\qwen.lock  (~/.scivigil/qwen.lock).
It holds JSON {who, pid, since, expires}. A lock is stale (and removed) when its expiry has passed
or the process that took it is gone. Every take, wait and release is logged to qwen_lock.log beside it.

Python:   from qwen_lock import qwen_lock
          with qwen_lock('site-writer'): ...call Ollama...
CLI (n8n): python qwen_lock.py acquire xbot --wait 900 --hold 600   -> "LOCK_OK xbot", exit 0
                                                                    -> "LOCK_BUSY held by <who>", exit 2
           python qwen_lock.py release xbot                         -> "LOCK_RELEASED", exit 0
           python qwen_lock.py status                               -> "LOCK_FREE" or "LOCK_HELD <json>"
A CLI lock has no live process behind it, so it is held until release or until --hold seconds pass.
"""
import contextlib, json, os, sys, threading, time

PATH = os.environ.get('SV_QWEN_LOCK', os.path.join(os.path.expanduser('~'), '.scivigil', 'qwen.lock'))
LOG = os.path.join(os.path.dirname(PATH), 'qwen_lock.log')
_local = threading.RLock()  # one Qwen call at a time inside this process too
_depth = 0


def _log(msg):
    try:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + msg + '\n')
    except OSError:
        pass


def _alive(pid):
    if not pid: return False
    if os.name == 'nt':
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h: return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code)); ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0); return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def read():
    try:
        with open(PATH, encoding='utf-8') as f: return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {'who': '?', 'pid': None, 'since': 0, 'expires': 0}  # half-written or broken: treat as stale


def _stale(h):
    if h is None: return False
    if time.time() > h.get('expires', 0): return True
    return bool(h.get('pid')) and not _alive(h['pid'])


def _try_take(who, pid, hold):
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    h = read()
    if _stale(h):
        _log(f'stale lock removed (was {h.get("who")})')
        with contextlib.suppress(FileNotFoundError): os.remove(PATH)
    try:
        fd = os.open(PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    now = time.time()
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump({'who': who, 'pid': pid, 'since': now, 'expires': now + hold}, f)
    return True


def acquire(who, wait=3600, hold=3 * 3600, pid=None):
    """Wait up to `wait` seconds. Returns True when taken."""
    t0, said = time.time(), False
    while True:
        if _try_take(who, pid, hold):
            _log(f'taken by {who}' + (f' after waiting {time.time() - t0:.0f}s' if said else ''))
            return True
        if time.time() - t0 >= wait:
            _log(f'{who} gave up after {wait}s, held by {(read() or {}).get("who")}')
            return False
        if not said:
            h = read() or {}
            _log(f'{who} waiting, held by {h.get("who")}')
            print(f'  qwen busy ({h.get("who")}), {who} waiting', file=sys.stderr); said = True
        time.sleep(5)


def release(who):
    h = read()
    if h and h.get('who') == who:
        with contextlib.suppress(FileNotFoundError): os.remove(PATH)
        _log(f'released by {who}')
        return True
    return False


@contextlib.contextmanager
def qwen_lock(who, wait=3 * 3600, hold=3 * 3600):
    """Process-safe and thread-safe. Nested use in one process doesn't wait on itself."""
    global _depth
    with _local:
        if _depth == 0 and not acquire(who, wait, hold, pid=os.getpid()):
            raise TimeoutError(f'Qwen busy: held by {(read() or {}).get("who")}')
        _depth += 1
        try:
            yield
        finally:
            _depth -= 1
            if _depth == 0: release(who)


def main(a):
    if not a or a[0] not in ('acquire', 'release', 'status'):
        print(__doc__); return 1
    if a[0] == 'status':
        h = read()
        print('LOCK_FREE' if h is None or _stale(h) else 'LOCK_HELD ' + json.dumps(h)); return 0
    who = a[1] if len(a) > 1 else 'cli'
    if a[0] == 'release':
        print('LOCK_RELEASED' if release(who) else 'LOCK_NOT_HELD'); return 0
    opt = dict(zip(a[2::2], a[3::2]))
    if acquire(who, float(opt.get('--wait', 900)), float(opt.get('--hold', 900))):
        print('LOCK_OK ' + who); return 0
    print('LOCK_BUSY held by ' + str((read() or {}).get('who'))); return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
