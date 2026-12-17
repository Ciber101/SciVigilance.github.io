#!/usr/bin/env python3
"""One place to ask a model for JSON. Used by scripts/writer.py.

Tommy's rule: scripts do the work, a model only fills gaps, and Claude stays out unless asked for.
Order (SV_WRITER env, default "local"):
  local  -> the local model in scripts/llm.json only, the default ("ollama" means the same, kept for old setups)
  auto   -> headless Claude Code (`claude -p`, no tools), then the local model if that fails
  claude -> Claude Code only
  files  -> no model: writes work/llm/<name>.request.json and reads work/llm/<name>.response.json
            (for testing by hand: run once to get the request, write the response, run again)

Which local model: scripts/llm.json ("use" picks a profile, "fallback" is tried only when that server is not running).
  api "openai" -> POST <url>/v1/chat/completions (qwen4_fast on 8084), thinking set per job by "reasoning"/"reasoning_for"
  api "ollama" -> POST <url>/api/chat (the old Ollama setup)

Env knobs:
  SV_LLM           profile name in llm.json, overrides "use"
  SV_CLAUDE        path to the claude CLI (default: found on PATH)
  SV_CLAUDE_MODEL  model alias for claude -p (default: sonnet)
  SV_OLLAMA_URL / SV_OLLAMA_MODEL   still override url/model of an "ollama" profile

Quick check from a terminal:  py -3.14 scripts/sv_llm.py test     (one tiny call, prints model, time, answer)
"""
import json, os, re, shutil, subprocess, sys, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, 'work')
MODE = os.environ.get('SV_WRITER', 'local').lower()
if MODE == 'ollama':
    MODE = 'local'  # old name for the same thing
CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'llm.json')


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


USAGE_LOG = os.path.join(WORK, 'claude_usage.jsonl')   # one line per claude -p call: job, model, seconds, tokens, cost


def log_usage(name, model, secs, out):
    u = out.get('usage') or {}
    row = {'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'job': os.environ.get('SV_JOB', ''), 'call': name, 'model': model,
           'seconds': round(secs, 1), 'turns': out.get('num_turns'), 'cost_usd': out.get('total_cost_usd'),
           'input_tokens': u.get('input_tokens'), 'output_tokens': u.get('output_tokens'),
           'cache_read_tokens': u.get('cache_read_input_tokens'), 'cache_write_tokens': u.get('cache_creation_input_tokens')}
    try:
        os.makedirs(WORK, exist_ok=True)
        with open(USAGE_LOG, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row) + '\n')
    except OSError:
        pass
    print(f"  claude {name}: {row['seconds']}s, {row['input_tokens']} in + {row['cache_read_tokens']} cached + "
          f"{row['output_tokens']} out tokens, ${row['cost_usd']}", file=sys.stderr, flush=True)


def claude_text(system, user, name='call', timeout=600, read_dir=None, model=None):
    """One headless Claude Code call. read_dir: a folder Claude may Read files in (pictures to look at); otherwise
    no tools. Returns the answer text; usage goes to work/claude_usage.jsonl."""
    exe = find_claude()
    if not exe:
        raise LLMError('claude CLI not found (not on PATH, not in work/claude.txt, not in the usual install folders; set SV_CLAUDE)')
    model = model or os.environ.get('SV_CLAUDE_MODEL', 'sonnet')
    os.makedirs(WORK, exist_ok=True)
    # The long instructions go in through stdin, not as an argument: multi-line arguments break the
    # claude.cmd shim that npm installs on Windows.
    # An empty argument can get lost through a .cmd/.bat shim, so there we allow only Read instead of no tools.
    tools = 'Read' if read_dir or exe.lower().endswith(('.cmd', '.bat', '.ps1')) else ''
    cmd = claude_cmd(exe) + ['-p', '--tools', tools, '--output-format', 'json', '--model', model,
           '--no-session-persistence', '--strict-mcp-config',
           '--system-prompt', 'You are a careful science news writer and editor for SciVigil. Follow the instructions in the message exactly and reply with JSON only.']
    if read_dir:
        cmd += ['--allowedTools', 'Read']   # reading pictures in read_dir needs no prompt
    t0 = time.time()
    try:
        r = subprocess.run(cmd, input='INSTRUCTIONS:\n' + system + '\n\nINPUT:\n' + user, capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=timeout, cwd=read_dir or WORK,
                           # Dec 17 (v42): a short's script took 17k output tokens, nearly all thinking, and the plan's
                           # 5 hour limit ran out; a cap on thinking keeps each call small (SV_CLAUDE_THINK to change it)
                           env=dict(os.environ, MAX_THINKING_TOKENS=os.environ.get('SV_CLAUDE_THINK', '6000')))
    except subprocess.TimeoutExpired:
        raise LLMError(f'claude ({exe}) timed out after {timeout}s')
    except OSError as e:
        raise LLMError(f'could not start claude ({exe}): {e}')
    try:
        out = json.loads(r.stdout)
    except Exception:
        raise LLMError(f'claude ({exe}) exit {r.returncode}: {(r.stderr or r.stdout)[-400:]}')
    log_usage(name, model, time.time() - t0, out)
    if out.get('is_error') or out.get('subtype') not in (None, 'success'):
        raise LLMError(f"claude error: {out.get('subtype')} {out.get('terminal_reason')} {str(out.get('result'))[:300]}")
    return out.get('result') or ''


def claude_json(system, user, timeout=600, name='call', read_dir=None, model=None):
    return extract_json(claude_text(system, user, name, timeout, read_dir, model))


def _get(url, timeout=10, headers=None):
    return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=timeout))


def load_config():
    try:
        cfg = json.load(open(CONFIG, encoding='utf-8'))
    except Exception as ex:
        raise LLMError(f'cannot read {CONFIG}: {ex}')
    models = cfg.get('models') or {}
    use = os.environ.get('SV_LLM') or cfg.get('use')
    if use not in models:
        raise LLMError(f'llm.json: no model profile named {use!r}')
    fb = cfg.get('fallback')
    return use, models, (fb if fb in models and fb != use else None)


def profile(name=None):
    """(profile_name, settings) for the profile in use, or the one named."""
    use, models, _ = load_config()
    name = name or use
    p = dict(models[name])
    if p.get('api') == 'ollama':
        p['url'] = os.environ.get('SV_OLLAMA_URL') or p.get('url') or 'http://localhost:11434'
        p['model'] = os.environ.get('SV_OLLAMA_MODEL') or p.get('model') or ''
    p['url'] = p['url'].rstrip('/')
    return name, p


def reasoning_for(p, job):
    for prefix, level in (p.get('reasoning_for') or {}).items():
        if job.startswith(prefix):
            return level
    return p.get('reasoning', 'off')


def _down(ex):
    """True when the server is simply not running (connection refused), as opposed to a slow or bad answer."""
    r = getattr(ex, 'reason', ex)
    return isinstance(r, ConnectionRefusedError) or 'refused' in str(r).lower() or 'actively refused' in str(r).lower()


class ServerDown(LLMError):
    pass


def _post(url, body, headers, timeout):
    try:
        return json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode(),
                         {'Content-Type': 'application/json', **headers}), timeout=timeout))
    except urllib.error.HTTPError as ex:
        raise LLMError(f'{url} HTTP {ex.code}: {ex.read()[:300].decode("utf-8", "replace")}')
    except Exception as ex:
        if _down(ex):
            raise ServerDown(f'nothing answering at {url}')
        raise LLMError(f'{url} failed: {ex}')


def _clean(text):
    return re.sub(r'<think>[\s\S]*?</think>', '', text or '').strip()


def openai_text(p, system, user, job, timeout=3600, max_tokens=None):
    level = reasoning_for(p, job)
    body = {'model': p['model'], 'stream': False, 'temperature': p.get('temperature', 0.3),
            'max_tokens': max_tokens or p.get('max_tokens', 16384),
            'messages': ([{'role': 'system', 'content': system}] if system else []) + [{'role': 'user', 'content': user}],
            'chat_template_kwargs': {'enable_thinking': level != 'off'}}
    if level != 'off':
        body['reasoning_effort'] = level
    r = _post(p['url'] + '/v1/chat/completions', body, {'Authorization': 'Bearer ' + p.get('key', 'local')}, timeout)
    try:
        ch = r['choices'][0]
    except Exception:
        raise LLMError(f'unexpected answer: {str(r)[:300]}')
    if ch.get('finish_reason') == 'length':
        raise LLMError(f'answer cut off at max_tokens ({body["max_tokens"]}, thinking {level})')
    return _clean((ch.get('message') or {}).get('content')), level


def ollama_text(p, system, user, job, timeout=3600, max_tokens=None):
    model = p['model']
    if not model:
        try:
            names = [x['name'] for x in _get(p['url'] + '/api/tags').get('models', [])]
        except Exception as ex:
            raise (ServerDown if _down(ex) else LLMError)(f'ollama not reachable at {p["url"]}: {ex}')
        if not names:
            raise LLMError('ollama has no models installed')
        model = p['model'] = next((n for n in names if 'qwen' in n.lower()), names[0])
    opts = {'temperature': p.get('temperature', 0.3), 'num_ctx': p.get('num_ctx', 32768)}
    if max_tokens:
        opts['num_predict'] = max_tokens
    body = {'model': model, 'stream': False, 'format': 'json', 'options': opts,
            'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
    r = _post(p['url'] + '/api/chat', body, {}, timeout)
    return _clean(r.get('message', {}).get('content', '')), 'default'


def local_text(system, user, job='script', timeout=3600, max_tokens=None):
    """Ask the local model in llm.json; returns (text, writer_name). Tries the fallback only if the main server isn't running."""
    use, _, fb = load_config()
    from qwen_lock import qwen_lock  # one Qwen job at a time on the PC (site, shorts, newsletter, long forms, X bot)
    tried = []
    for name in [use] + ([fb] if fb else []):
        name, p = profile(name)
        call = openai_text if p.get('api') == 'openai' else ollama_text
        try:
            with qwen_lock(os.environ.get('SV_JOB', os.path.basename(sys.argv[0]) or 'script')):
                import gpu_room  # a GPU step may have stopped the server to make room: start it again first
                if name == use and gpu_room.stopped_by_us():
                    gpu_room.restore()
                t0 = time.time()
                text, level = call(p, system, user, job, timeout, max_tokens)
        except ServerDown as ex:
            tried.append(str(ex)); print(f'  {name}: {ex}' + (', trying the fallback' if name == use and fb else ''), file=sys.stderr)
            continue
        except TimeoutError as ex:
            raise LLMError(str(ex))
        print(f'  {name} ({p["model"]}, thinking {level}) ok in {time.time() - t0:.0f}s', file=sys.stderr)
        return text, name
    raise LLMError('no local model running: ' + '; '.join(tried))


def local_json(system, user, job='script', timeout=3600):
    text, name = local_text(system, user, job, timeout)
    return extract_json(text), name


def files_json(name, system, user):
    d = os.path.join(WORK, 'llm'); os.makedirs(d, exist_ok=True)
    req, resp = os.path.join(d, name + '.request.json'), os.path.join(d, name + '.response.json')
    json.dump({'system': system, 'user': user}, open(req, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    if not os.path.exists(resp):
        raise LLMError(f'files mode: wrote {req}; put the answer in {resp} and run again')
    out = extract_json(open(resp, encoding='utf-8').read())
    os.remove(resp)
    return out


def ask_json(name, system, user, allow_fallback=True, writer=None):
    """Returns (parsed_json, writer_name). Raises LLMError if every writer fails. writer overrides SV_WRITER
    ('claude' for the shorts, Tommy Dec 17: Claude is the AI for the shorts, no Qwen)."""
    mode = (writer or MODE).lower()
    if mode == 'files':
        return files_json(name, system, user), 'files'
    errors = []
    if mode in ('auto', 'claude'):
        try:
            return claude_json(system, user, name=name), 'claude'
        except LLMError as ex:
            errors.append(str(ex)); print('  ' + str(ex), file=sys.stderr)
    if mode == 'local' or (mode == 'auto' and allow_fallback):
        try:
            return local_json(system, user, name)
        except LLMError as ex:
            errors.append(str(ex)); print('  ' + str(ex), file=sys.stderr)
    raise LLMError('; '.join(errors) or f'no writer for SV_WRITER={mode}')


if __name__ == '__main__':
    if sys.argv[1:2] != ['test']:
        print(__doc__); sys.exit(1)
    name, p = profile()
    print(f'profile {name}: {p.get("api")} {p["url"]} model {p["model"] or "(first qwen in Ollama)"}')
    try:
        t0 = time.time()
        out, who = local_json('Reply with JSON only.', 'Return exactly {"ok": true}', 'test')
        print(f'LLM_OK {who} {time.time() - t0:.1f}s -> {json.dumps(out)}')
    except LLMError as ex:
        print('LLM_FAILED', ex); sys.exit(2)
