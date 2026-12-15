#!/usr/bin/env python3
"""One place to ask a model for JSON. Used by scripts/writer.py.

Tommy's rule: scripts do the work, a model only fills gaps, and Claude stays out unless asked for.
Order (SV_WRITER env, default "ollama"):
  ollama -> local Ollama (Qwen) only, the default
  auto   -> headless Claude Code (`claude -p`, no tools), then local Ollama if that fails
  claude -> Claude Code only
  files  -> no model: writes work/llm/<name>.request.json and reads work/llm/<name>.response.json
            (for testing by hand: run once to get the request, write the response, run again)

Env knobs:
  SV_CLAUDE        path to the claude CLI (default: found on PATH)
  SV_CLAUDE_MODEL  model alias for claude -p (default: sonnet)
  SV_OLLAMA_URL    default http://localhost:11434
  SV_OLLAMA_MODEL  default: first installed model with "qwen" in its name, else the first model
"""
import json, os, re, shutil, subprocess, sys, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, 'work')
MODE = os.environ.get('SV_WRITER', 'ollama').lower()


class LLMError(Exception):
    pass


def extract_json(text):
    """First complete JSON object in text (handles ```json fences and chatter around it)."""
    text = (text or '').strip()
    text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text)
    try:
        return json.loads(text)
    except Exception:
        pass
    start = text.find('{')
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc: esc = False
                elif c == '\\': esc = True
                elif c == '"': in_str = False
            elif c == '"': in_str = True
            elif c == '{': depth += 1
            elif c == '}':
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except Exception:
                        break
        start = text.find('{', start + 1)
    raise LLMError('no JSON object in model output')


def find_claude():
    """Task Scheduler runs with a thinner PATH than a terminal, so look in the usual places too."""
    cands = [os.environ.get('SV_CLAUDE')]
    try:
        cands.append(open(os.path.join(WORK, 'claude.txt'), encoding='utf-8-sig').read().strip())
    except Exception:
        pass
    cands.append(shutil.which('claude'))
    home, appdata, local = os.path.expanduser('~'), os.environ.get('APPDATA', ''), os.environ.get('LOCALAPPDATA', '')
    cands += [os.path.join(home, '.local', 'bin', 'claude.exe'), os.path.join(home, '.local', 'bin', 'claude'),
              os.path.join(home, '.claude', 'local', 'claude.exe'), os.path.join(home, '.claude', 'local', 'claude'),
              os.path.join(appdata, 'npm', 'claude.cmd'), os.path.join(local, 'Programs', 'claude', 'claude.exe')]
    found = [c for c in cands if c and os.path.isfile(c)]
    # Python can start .exe, .cmd and .bat directly; a .ps1 shim needs PowerShell, so prefer a sibling .exe/.cmd.
    for c in found:
        if not c.lower().endswith('.ps1'):
            return c
        base = c[:-4]
        for ext in ('.exe', '.cmd'):
            if os.path.isfile(base + ext):
                return base + ext
    return found[0] if found else None


def claude_cmd(exe):
    if exe.lower().endswith('.ps1'):
        return ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', exe]
    return [exe]


def claude_json(system, user, timeout=1500):
    exe = find_claude()
    if not exe:
        raise LLMError('claude CLI not found (not on PATH, not in work/claude.txt, not in the usual install folders; set SV_CLAUDE)')
    model = os.environ.get('SV_CLAUDE_MODEL', 'sonnet')
    os.makedirs(WORK, exist_ok=True)
    # The long instructions go in through stdin, not as an argument: multi-line arguments break the
    # claude.cmd shim that npm installs on Windows.
    # An empty argument can get lost through a .cmd/.bat shim, so there we allow only Read instead of no tools.
    tools = 'Read' if exe.lower().endswith(('.cmd', '.bat', '.ps1')) else ''
    cmd = claude_cmd(exe) + ['-p', '--tools', tools, '--output-format', 'json', '--model', model,
           '--no-session-persistence', '--strict-mcp-config',
           '--system-prompt', 'You are a careful news writer. Follow the instructions in the message exactly and reply with JSON only.']
    t0 = time.time()
    try:
        r = subprocess.run(cmd, input='INSTRUCTIONS:\n' + system + '\n\nINPUT:\n' + user, capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=timeout, cwd=WORK)
    except subprocess.TimeoutExpired:
        raise LLMError(f'claude ({exe}) timed out after {timeout}s')
    except OSError as e:
        raise LLMError(f'could not start claude ({exe}): {e}')
    try:
        out = json.loads(r.stdout)
    except Exception:
        raise LLMError(f'claude ({exe}) exit {r.returncode}: {(r.stderr or r.stdout)[-400:]}')
    if out.get('is_error') or out.get('subtype') not in (None, 'success'):
        raise LLMError(f"claude error: {out.get('subtype')} {out.get('terminal_reason')} {str(out.get('result'))[:300]}")
    print(f'  claude ok in {time.time() - t0:.0f}s ({exe})', file=sys.stderr)
    return extract_json(out.get('result') or '')


def _ollama_get(url, timeout=10):
    return json.load(urllib.request.urlopen(url, timeout=timeout))


def ollama_model(base):
    m = os.environ.get('SV_OLLAMA_MODEL')
    if m:
        return m
    names = [x['name'] for x in _ollama_get(base + '/api/tags').get('models', [])]
    if not names:
        raise LLMError('ollama has no models installed')
    return next((n for n in names if 'qwen' in n.lower()), names[0])


def ollama_json(system, user, timeout=3600):
    base = os.environ.get('SV_OLLAMA_URL', 'http://localhost:11434').rstrip('/')
    try:
        model = ollama_model(base)
    except LLMError:
        raise
    except Exception as ex:
        raise LLMError(f'ollama not reachable at {base}: {ex}')
    body = json.dumps({'model': model, 'stream': False, 'format': 'json',
                       'options': {'temperature': 0.3, 'num_ctx': 32768},
                       'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}).encode()
    from qwen_lock import qwen_lock  # one Qwen job at a time on the PC (site, shorts, newsletter, long forms, X bot)
    try:
        with qwen_lock(os.environ.get('SV_JOB', os.path.basename(sys.argv[0]) or 'script')):
            t0 = time.time()
            r = json.load(urllib.request.urlopen(urllib.request.Request(base + '/api/chat', body, {'Content-Type': 'application/json'}),
                                                 timeout=timeout))
    except Exception as ex:
        raise LLMError(f'ollama call failed: {ex}')
    print(f'  ollama ({model}) ok in {time.time() - t0:.0f}s', file=sys.stderr)
    return extract_json(r.get('message', {}).get('content', ''))


def files_json(name, system, user):
    d = os.path.join(WORK, 'llm'); os.makedirs(d, exist_ok=True)
    req, resp = os.path.join(d, name + '.request.json'), os.path.join(d, name + '.response.json')
    json.dump({'system': system, 'user': user}, open(req, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    if not os.path.exists(resp):
        raise LLMError(f'files mode: wrote {req}; put the answer in {resp} and run again')
    out = extract_json(open(resp, encoding='utf-8').read())
    os.remove(resp)
    return out


def ask_json(name, system, user, allow_fallback=True):
    """Returns (parsed_json, writer_name). Raises LLMError if every writer fails."""
    if MODE == 'files':
        return files_json(name, system, user), 'files'
    errors = []
    if MODE in ('auto', 'claude'):
        try:
            return claude_json(system, user), 'claude'
        except LLMError as ex:
            errors.append(str(ex)); print('  ' + str(ex), file=sys.stderr)
    if MODE == 'ollama' or (MODE == 'auto' and allow_fallback):
        try:
            return ollama_json(system, user), 'ollama'
        except LLMError as ex:
            errors.append(str(ex)); print('  ' + str(ex), file=sys.stderr)
    raise LLMError('; '.join(errors) or f'no writer for SV_WRITER={MODE}')
