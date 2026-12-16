#!/usr/bin/env python3
"""Make room on the GPU for the voice, picture ranking and video render, then give it back to the writer model.

qwen4_fast (scripts/llm.json, port 8084) keeps its model on the GPU the whole time it runs (about 14.6 GB of 16 GB),
so the Chatterbox voice, CLIP ranking and NVENC render don't fit beside it. Before a GPU step, free() stops that
server, but only when the GPU really is short and only if the process on the port is the one llm.json names.
It leaves a note (~/.scivigil/llm_stopped.json). restore() starts it again with Tommy's launcher (hidden window) and waits until it
answers. sv_llm.py calls restore() by itself when it needs to write and finds the server stopped this way, and
control.py calls it when a job ends, so the server is back afterwards. If Tommy had the server off, nothing starts it.

Call free() only while holding the qwen lock (scripts/qwen_lock.py), so nothing writes while the server is down.

CLI:  py -3.14 scripts/gpu_room.py status            -> GPU free MiB, server up/down, note
      py -3.14 scripts/gpu_room.py run GB WHO OLLAMA_MODEL -- COMMAND...
            -> takes the qwen lock, makes GB of room, runs COMMAND (its output and exit code pass through),
               unloads OLLAMA_MODEL ("-" for none), starts the writer model again, frees the lock.
               The X bot's image describe step (Ollama qwen3-vl) runs this way.
      py -3.14 scripts/gpu_room.py free [GB] [who]   -> stop the server if less than GB (default 8) is free
      py -3.14 scripts/gpu_room.py restore           -> start it again if free() stopped it
"""
import json, os, re, subprocess, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
NOTE = os.path.join(os.path.dirname(os.environ.get('SV_QWEN_LOCK') or os.path.join(os.path.expanduser('~'), '.scivigil', 'qwen.lock')),
                    'llm_stopped.json')
WIN = os.name == 'nt'


def _say(msg):
    print('  gpu_room: ' + msg, file=sys.stderr, flush=True)


def _profile():
    cfg = json.load(open(os.path.join(HERE, 'llm.json'), encoding='utf-8'))
    name = os.environ.get('SV_LLM') or cfg.get('use')
    return name, (cfg.get('models') or {}).get(name) or {}


def _port(url):
    m = re.search(r':(\d+)', url.split('//', 1)[-1])
    return int(m.group(1)) if m else 80


def free_mib():
    try:
        out = subprocess.run(['nvidia-smi', '--query-gpu=memory.free', '--format=csv,noheader,nounits'],
                             capture_output=True, text=True, timeout=20).stdout
        return int(out.split()[0])
    except Exception:
        return None


def up(url, timeout=3):
    try:
        urllib.request.urlopen(url.rstrip('/') + '/v1/models', timeout=timeout).read(); return True
    except Exception:
        return False


def listener(port):
    """pid listening on the port, or None."""
    try:
        if WIN:
            out = subprocess.run(['netstat', '-ano', '-p', 'TCP'], capture_output=True, text=True, timeout=20).stdout
            for l in out.splitlines():
                p = l.split()
                if len(p) >= 5 and p[3].upper() == 'LISTENING' and p[1].endswith(f':{port}'):
                    return int(p[4])
        else:
            out = subprocess.run(['lsof', '-t', f'-iTCP:{port}', '-sTCP:LISTEN'], capture_output=True, text=True, timeout=20).stdout
            return int(out.split()[0]) if out.split() else None
    except Exception:
        return None


def cmdline(pid):
    try:
        if WIN:
            return subprocess.run(['powershell', '-NoProfile', '-Command',
                                   f'(Get-CimInstance Win32_Process -Filter "ProcessId={int(pid)}").CommandLine'],
                                  capture_output=True, text=True, timeout=30).stdout.strip()
        return open(f'/proc/{int(pid)}/cmdline').read().replace('\0', ' ')
    except Exception:
        return ''


def free(need_gb=8.0, who='gpu-job'):
    """Stop the writer model's server if the GPU has less than need_gb free. Returns True if it stopped it."""
    try:
        name, p = _profile()
    except Exception as e:
        _say(f'no llm.json ({e})'); return False
    if not p.get('stop_for_gpu'):
        return False
    have = free_mib()
    if have is not None and have >= need_gb * 1024:
        return False
    port = _port(p.get('url', ''))
    pid = listener(port)
    if not pid:
        return False
    cl = cmdline(pid)
    match = p.get('process_match', 'serve.py')
    if match.lower() not in cl.lower():
        _say(f'port {port} is held by something else (pid {pid}), not stopping it'); return False
    _say(f'stopping {name} (pid {pid}) for {who}: {have} MiB free, {need_gb:g} GB needed')
    os.makedirs(os.path.dirname(NOTE), exist_ok=True)
    json.dump({'profile': name, 'pid': pid, 'cmdline': cl, 'by': who, 'at': time.strftime('%Y-%m-%d %H:%M:%S')},
              open(NOTE, 'w', encoding='utf-8'), indent=1)
    if WIN:
        kill = pid  # the launcher's cmd window would sit at its "pause" after the server stops, so end it with the server
        try:
            parent = int(subprocess.run(['powershell', '-NoProfile', '-Command',
                                         f'(Get-CimInstance Win32_Process -Filter "ProcessId={int(pid)}").ParentProcessId'],
                                        capture_output=True, text=True, timeout=30).stdout.strip() or 0)
            launcher = os.path.basename(p.get('launcher') or '').lower()
            if parent and launcher and launcher in cmdline(parent).lower():
                kill = parent
        except Exception:
            pass
        subprocess.run(['taskkill', '/PID', str(kill), '/T', '/F'], capture_output=True, timeout=60)
    else:
        subprocess.run(['kill', str(pid)], timeout=20)
    for _ in range(60):  # wait for the port and the GPU memory to come back
        if not listener(port) and (free_mib() or 0) >= min(need_gb * 1024, 12000):
            break
        time.sleep(1)
    _say(f'{name} stopped, {free_mib()} MiB free')
    return True


def stopped_by_us():
    return os.path.exists(NOTE)


def restore(wait=900):
    """Start the server again if free() stopped it. Returns True when it answers (or nothing needed doing)."""
    if not os.path.exists(NOTE):
        return True
    try:
        note = json.load(open(NOTE, encoding='utf-8'))
    except Exception:
        note = {}
    name, p = _profile()
    url = p.get('url', '')
    if not up(url):
        if listener(_port(url)) is None:
            launcher = p.get('launcher')
            if not launcher or not os.path.exists(launcher):
                _say(f'cannot restart {name}: launcher not found ({launcher})'); return False
            _say(f'starting {name} again (stopped for {note.get("by")} at {note.get("at")})')
            if WIN:  # its own hidden console, not tied to this job, no window or popup
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 0  # SW_HIDE
                subprocess.Popen(['cmd', '/c', launcher], cwd=os.path.dirname(launcher), startupinfo=si,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP)
            else:
                subprocess.Popen([launcher], start_new_session=True)
        t0 = time.time()
        while time.time() - t0 < wait and not up(url):
            time.sleep(3)
        if not up(url):
            _say(f'{name} did not answer within {wait}s'); return False
        _say(f'{name} is back after {time.time() - t0:.0f}s')
    try:
        os.remove(NOTE)
    except FileNotFoundError:
        pass
    return True


def run(need_gb, who, ollama_model, command):
    """Run one GPU command with room made for it, then give the GPU back. Returns the command's exit code."""
    sys.path.insert(0, HERE)
    import qwen_lock
    held = False
    try:
        held = qwen_lock.acquire(who, wait=900, hold=1800, pid=os.getpid())
    except Exception as e:
        _say(f'lock step skipped: {e}')
    try:
        try:
            free(need_gb, who)
        except Exception as e:
            _say(f'could not make room: {e}')
        code = subprocess.run(command).returncode
        if ollama_model and ollama_model != '-':
            subprocess.run(['ollama', 'stop', ollama_model], capture_output=True, timeout=120)
        try:
            restore()
        except Exception as e:
            _say(f'could not start the writer model again: {e}')
        return code
    finally:
        if held:
            qwen_lock.release(who)


def main(a):
    cmd = a[0] if a else ''
    if cmd == 'run' and '--' in a and a.index('--') >= 4:
        i = a.index('--')
        return run(float(a[1]), a[2], a[3], a[i + 1:])
    if cmd == 'status':
        name, p = _profile()
        print(f'GPU free {free_mib()} MiB | {name} {"up" if up(p.get("url", "")) else "down"} | '
              + (f'stopped by gpu_room: {json.dumps(json.load(open(NOTE, encoding="utf-8")))}' if os.path.exists(NOTE) else 'no note'))
        return 0
    if cmd == 'free':
        print('GPU_ROOM_STOPPED' if free(float(a[1]) if len(a) > 1 else 8.0, a[2] if len(a) > 2 else 'cli') else 'GPU_ROOM_NOTHING_TO_DO')
        return 0
    if cmd == 'restore':
        ok = restore(); print('GPU_ROOM_RESTORED' if ok else 'GPU_ROOM_RESTORE_FAILED'); return 0 if ok else 1
    print(__doc__); return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
