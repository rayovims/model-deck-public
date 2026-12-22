#!/usr/bin/env python3
"""Run Model Deck models in the ChatGPT app, Claude Code, Codex and OpenCode.

    model-deck models
    model-deck launch claude --model glm-5.3-flash-mia-tp2
    model-deck launch opencode --model qwen3.8-27b-nvfp4 -- run "hello"
    model-deck launch chatgpt --model glm-5.3-flash-mia-tp2
    model-deck launch chatgpt --restore

Arguments after `--` go to the app. Claude Code, Codex and OpenCode are configured for that
run only. The ChatGPT app has one address for all its models, so `launch chatgpt` puts a small
router in front of it (macOS, with launchd) and `--restore` takes it out again.

A Model Deck server hands this file out at /model-deck/cli on its LAN gateway, with its own
address filled in. Needs Python 3.9 or later and nothing else."""

import argparse
import http.client
import http.server
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SERVER = '__MODEL_DECK_SERVER__'
# An app set up while Model Deck was called Ownlight keeps its folder and router, so --restore still finds them.
NAME = 'ownlight' if (Path.home() / '.ownlight/chatgpt.json').is_file() and not (Path.home() / '.model-deck/chatgpt.json').is_file() else 'model-deck'
HOME = Path.home() / f'.{NAME}'
ROUTER_PORT = 11530
ROUTER_URL = f'http://127.0.0.1:{ROUTER_PORT}/v1'
ROUTER_LABEL = f'dev.{NAME}.chatgpt-router'
CHATGPT_UPSTREAM = 'https://chatgpt.com/backend-api/codex'
API_UPSTREAM = 'https://api.openai.com/v1'
CODEX_EFFORTS = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra')
CLAUDE_EFFORTS = ('low', 'medium', 'high', 'xhigh', 'max')
EFFORT_TEXT = {'low': 'Fast responses with lighter thinking', 'medium': 'Balanced thinking',
               'high': 'Greater thinking depth for complex tasks', 'xhigh': 'Extra thinking depth',
               'max': 'Maximum thinking depth for the hardest tasks'}
# GLM fell into reasoning loops in Codex threads from about 120k tokens on (2026-10-12), and compaction drops the
# old reasoning that feeds them, so threads compact there however large the window; a smaller one at 90% of it.
COMPACT_AT = 120_000
APPS = {'chatgpt': 'chatgpt', 'codex-app': 'chatgpt', 'claude': 'claude', 'claude-code': 'claude',
        'codex': 'codex', 'opencode': 'opencode'}
HOP_BY_HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailer',
              'transfer-encoding', 'upgrade', 'host', 'content-length'}
# The ChatGPT login stays on this machine: the Model Deck server never sees it.
CREDENTIALS = {'authorization', 'chatgpt-account-id', 'cookie', 'openai-organization', 'openai-project'}


def fail(message):
    sys.exit(f'model-deck: {message}')


def note(message):
    print(f'model-deck: {message}', file=sys.stderr)


def server_url(flag):
    url = flag or os.environ.get('MODEL_DECK_SERVER') or os.environ.get('OWNLIGHT_SERVER') or ('' if SERVER.startswith('__MODEL_DECK') else SERVER)
    if not url:
        fail('no server address. Pass --server http://<head>:9292 or set MODEL_DECK_SERVER.')
    return url.rstrip('/').removesuffix('/v1')


def get(url, timeout=10):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.read()
    except (urllib.error.URLError, OSError) as exc:
        fail(f'Model Deck at {url} did not answer ({exc}). Check that the head machine is on and reachable.')


def fetch_models(server):
    return json.loads(get(server + '/model-deck/models'))['models']


def serving(model):
    """The gateway passes llama-swap's "ready" through; older servers said "loaded"."""
    return model['status'] in ('ready', 'loaded')


def pick_model(models, wanted):
    if wanted:
        match = next((m for m in models if m['id'] == wanted), None)
        if not match:
            fail(f"{wanted} is not on this server. Run `model-deck models` to see the ids.")
        return match
    offered = sorted(models, key=lambda m: not serving(m))
    if not offered:
        fail('the server lists no models.')
    if not sys.stdin.isatty():
        fail('pass --model. Loaded now: ' + (', '.join(m['id'] for m in offered if serving(m)) or 'none'))
    for number, model in enumerate(offered, 1):
        print(f"{number:>3}  {model['id']:<44} {model['status']:<10} {model['name']}")
    answer = input('Model number [1]: ').strip() or '1'
    if not answer.isdigit() or not 1 <= int(answer) <= len(offered):
        fail(f'{answer} is not one of the numbers above.')
    return offered[int(answer) - 1]


def announce(model):
    if not model['capabilities'].get('tools'):
        note(f"{model['name']} has no tool calling in Model Deck, so the app can chat with it but not run commands or edit files.")
    if serving(model):
        note(f"{model['name']} is loaded on {model['machineName']}.")
    else:
        note(f"{model['name']} is {model['status']}. Model Deck loads it with the first request, "
             'which can take several minutes and may unload another model.')


def run(args, env=None):
    if os.name == 'nt':
        # Windows has no exec: wait for the app and leave Ctrl+C to it.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        sys.exit(subprocess.call(args, env=env))
    os.execvpe(args[0], args, env or os.environ)


def find(program, *fallbacks):
    for candidate in (shutil.which(program), *fallbacks):
        if candidate and Path(candidate).exists():
            return candidate
    fail(f'{program} is not installed or not on PATH.')


def reasoning_body(model, effort=None, thinking=None):
    """The same per-request reasoning fields the Model Deck web client sends."""
    caps = model['capabilities']
    kwargs = {}
    if effort and effort in (caps.get('effortLevels') or []):
        kwargs['reasoning_effort'] = effort
    if thinking is not None and caps.get('thinking'):
        kwargs[caps.get('thinkingKey') or 'enable_thinking'] = thinking
    if caps.get('reasoningFormat') == 'top-level':
        effort = kwargs.pop('reasoning_effort', None)
        return {**kwargs, **({'reasoningEffort': effort} if effort else {})}
    return {'chat_template_kwargs': kwargs} if kwargs else {}


def opencode_config(server, model):
    """Matches the OpenCode export in the Model Deck web and Mac clients."""
    caps, defaults = model['capabilities'], model['defaults']
    levels = caps.get('effortLevels') or []
    variants = {effort: reasoning_body(model, effort, True if caps.get('thinking') else None) for effort in levels}
    if caps.get('thinking'):
        variants['thinking'] = reasoning_body(model, defaults.get('reasoning_effort'), True)
        variants['fast'] = reasoning_body(model, None, False)
    options = {'temperature': defaults.get('temperature', 0.7), 'top_p': defaults.get('top_p', 1),
               **({'seed': defaults['seed']} if 'seed' in defaults else {}),
               **reasoning_body(model, defaults.get('reasoning_effort'), defaults.get('thinking'))}
    profile = {'name': model['name'], **({'reasoning': True} if caps.get('thinking') or levels else {}),
               'limit': {'context': model['context'], 'output': defaults.get('max_tokens', 4096)}, 'options': options,
               **({'variants': variants} if variants else {})}
    return {'$schema': 'https://opencode.ai/config.json', 'model': 'model-deck/' + model['id'], 'small_model': 'model-deck/' + model['id'],
            'provider': {'model-deck': {'npm': '@ai-sdk/openai-compatible', 'name': 'Model Deck LAN',
                                      'options': {'baseURL': server + '/v1'}, 'models': {model['id']: profile}}}}


def catalog_entry(model):
    """A Codex model catalog entry, so the ChatGPT app and Codex know the model's limits and tools."""
    caps = model['capabilities']
    levels = [e for e in caps.get('effortLevels') or [] if e in CODEX_EFFORTS]
    default = model['defaults'].get('reasoning_effort')
    if default not in levels:
        default = 'high' if 'high' in levels else (levels[-1] if levels else 'medium')
    context = model['context'] or 131072
    return {
        'slug': model['id'], 'display_name': model['name'],
        'description': f"Runs on {model['machineName']} through Model Deck.",
        'context_window': context, 'max_context_window': context, 'effective_context_window_percent': 95,
        'auto_compact_token_limit': min(COMPACT_AT, context * 9 // 10),
        'base_instructions': "You are Codex, a coding agent. You and the user share the same workspace and collaborate to achieve the user's goals.",
        'default_reasoning_level': default,
        'supported_reasoning_levels': [{'effort': e, 'description': EFFORT_TEXT.get(e, e)} for e in levels]
        or [{'effort': 'medium', 'description': 'The model has no reasoning settings'}],
        'default_reasoning_summary': 'auto', 'supports_reasoning_summaries': False, 'supports_reasoning_summary_parameter': False,
        'input_modalities': ['text', 'image'] if caps.get('vision') else ['text'],
        'shell_type': 'unified_exec', 'apply_patch_tool_type': None, 'supports_parallel_tool_calls': True,
        'supports_search_tool': True, 'web_search_tool_type': 'text', 'experimental_supported_tools': [],
        'truncation_policy': {'mode': 'tokens', 'limit': 10000}, 'visibility': 'list', 'priority': -10,
        'supported_in_api': True, 'support_verbosity': False, 'default_verbosity': None,
        'additional_speed_tiers': [], 'service_tiers': [], 'default_service_tier': None, 'availability_nux': None,
        'upgrade': None, 'model_messages': None, 'supports_image_detail_original': False,
        'include_apps_usage_instructions': True, 'include_plugin_usage_instructions': True,
        'include_skills_usage_instructions': True,
    }


def desktop_claude():
    """Claude Code bundled with the Claude desktop app on Windows, newest first. The Store build keeps it
    in the package's redirected AppData, out of PATH."""
    if os.name != 'nt':
        return []
    roots = [Path(os.environ['APPDATA']) / 'Claude/claude-code',
             *Path(os.environ['LOCALAPPDATA']).glob('Packages/Claude_*/LocalCache/Roaming/Claude/claude-code')]
    found = [(root, exe) for root in roots for exe in root.glob('*/**/claude.exe')]
    found.sort(key=lambda pair: [int(n) for n in re.findall(r'\d+', pair[1].relative_to(pair[0]).parts[0])], reverse=True)
    return [exe for _, exe in found]


def launch_claude(server, model, extra):
    exe = find('claude', Path.home() / '.local/bin/claude', Path.home() / '.claude/local/claude', *desktop_claude())
    env = dict(os.environ, ANTHROPIC_BASE_URL=server, ANTHROPIC_AUTH_TOKEN='model-deck', ANTHROPIC_API_KEY='',
               ANTHROPIC_MODEL=model['id'], ANTHROPIC_DEFAULT_FABLE_MODEL=model['id'], ANTHROPIC_DEFAULT_OPUS_MODEL=model['id'],
               ANTHROPIC_DEFAULT_SONNET_MODEL=model['id'], ANTHROPIC_DEFAULT_HAIKU_MODEL=model['id'],
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
               # A claude.ai login would otherwise add its connectors: about 95k tokens of tools per request.
               ENABLE_CLAUDEAI_MCP_SERVERS='false')
    if model['context']:
        env['CLAUDE_CODE_MAX_CONTEXT_TOKENS'] = str(model['context'])
    args = [str(exe)]
    if '--permission-mode' not in extra and claude_default_mode() == 'auto':
        # Auto mode's safety check would run on the local model too, and it gives up after 60 s.
        note('auto permission mode is off for this run: its checks would run on the local model.')
        args += ['--permission-mode', 'default']
    levels = model['capabilities'].get('effortLevels') or []
    if levels and 'high' not in levels and '--effort' not in extra:
        # Claude Code asks for "high" unless told otherwise, which these models' templates refuse.
        usable = [e for e in levels if e in CLAUDE_EFFORTS]
        if usable:
            args += ['--effort', 'medium' if 'medium' in usable else usable[0]]
    if ('-p' in extra or '--print' in extra) and '--thinking-display' not in extra:
        # Print mode asks for thinking display "omitted", which some runtimes refuse.
        args += ['--thinking-display', 'summarized']
    run(args + extra, env)


def claude_default_mode():
    settings = Path.home() / '.claude' / 'settings.json'
    try:
        return json.loads(settings.read_text()).get('permissions', {}).get('defaultMode')
    except (OSError, ValueError):
        return None


def launch_codex(server, model, extra):
    exe = find('codex', '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex')
    HOME.mkdir(exist_ok=True)
    catalog = HOME / 'codex-models.json'
    catalog.write_text(json.dumps({'models': [catalog_entry(model)]}, indent=2) + '\n')
    overrides = ['-c', 'model_provider="model-deck"',
                 '-c', f'model_providers.model-deck={{name="Model Deck", base_url={json.dumps(server + "/v1")}, wire_api="responses"}}',
                 '-c', f'model_catalog_json={json.dumps(str(catalog))}', '-m', model['id']]
    # Codex takes its options after a subcommand such as `exec`.
    if extra and not extra[0].startswith('-') and extra[0] in ('exec', 'e', 'resume', 'review'):
        run([str(exe), extra[0], *overrides, *extra[1:]])
    run([str(exe), *overrides, *extra])


def launch_opencode(server, model, extra):
    exe = find('opencode', Path.home() / '.opencode/bin/opencode')
    # OpenCode merges this over the user's own configuration for this run only.
    env = dict(os.environ, OPENCODE_CONFIG_CONTENT=json.dumps(opencode_config(server, model)))
    run([str(exe), *extra], env)


def codex_home():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')


def top_level(text, key):
    for line in text.splitlines():
        if line.lstrip().startswith('['):
            return None
        match = re.match(rf'\s*{re.escape(key)}\s*=\s*"((?:[^"\\]|\\.)*)"\s*(#.*)?$', line)
        if match:
            return json.loads(f'"{match.group(1)}"')
    return None


def set_top_level(text, key, value):
    """Sets or removes one top-level string key in a TOML file, leaving every other line as it was."""
    lines = text.splitlines(keepends=True)
    entry = f'{key} = {json.dumps(value)}\n' if value is not None else None
    for index, line in enumerate(lines):
        if line.lstrip().startswith('['):
            if entry:
                lines.insert(index, entry)
            return ''.join(lines)
        if re.match(rf'\s*{re.escape(key)}\s*=', line):
            lines[index:index + 1] = [entry] if entry else []
            return ''.join(lines)
    if entry:
        lines.append(('\n' if lines and not lines[-1].endswith('\n') else '') + entry)
    return ''.join(lines)


def load_state():
    path = HOME / 'chatgpt.json'
    return json.loads(path.read_text()) if path.exists() else None


def base_catalog(previous_catalog):
    """The models the app showed before Model Deck: its earlier catalog file, or Codex's own list."""
    for path in (previous_catalog, codex_home() / 'models_cache.json'):
        if path and Path(path).expanduser().exists():
            return json.loads(Path(path).expanduser().read_text())['models']
    fail('found no model list to extend. Open the ChatGPT app once so Codex caches its models, then run this again.')


def auth_mode():
    try:
        return json.loads((codex_home() / 'auth.json').read_text()).get('auth_mode')
    except (OSError, ValueError):
        return None


def launch_chatgpt(server, model, own_source):
    if platform.system() != 'Darwin':
        fail('the ChatGPT app setup needs macOS for now: it keeps a small router running with launchd.')
    config = codex_home() / 'config.toml'
    text = config.read_text() if config.exists() else ''
    state = load_state() or {'models': []}
    if top_level(text, 'openai_base_url') != ROUTER_URL:
        state['previous'] = {'openai_base_url': top_level(text, 'openai_base_url'),
                             'model_catalog_json': top_level(text, 'model_catalog_json')}
    previous = state['previous']
    on_server = {m['id']: m for m in fetch_models(server)}
    ids = [i for i in dict.fromkeys(state['models'] + [model['id']]) if i in on_server]
    others = [m for m in base_catalog(previous['model_catalog_json']) if m['slug'] not in ids]
    catalog = HOME / 'chatgpt-models.json'
    HOME.mkdir(exist_ok=True)
    catalog.write_text(json.dumps({'models': [catalog_entry(on_server[i]) for i in ids] + others}, indent=2) + '\n')
    upstream = previous['openai_base_url'] or (API_UPSTREAM if auth_mode() == 'apikey' else CHATGPT_UPSTREAM)
    state.update(server=server, upstream=upstream, models=ids)
    (HOME / 'chatgpt.json').write_text(json.dumps(state, indent=2) + '\n')

    backup = config.with_name(f'config.toml.before-{NAME}')
    if config.exists() and not backup.exists():
        shutil.copy2(config, backup)
    text = set_top_level(text, 'openai_base_url', ROUTER_URL)
    text = set_top_level(text, 'model_catalog_json', str(catalog))
    config.write_text(text)
    install_router(server, own_source)
    note(f"the ChatGPT app now lists {', '.join(on_server[i]['name'] for i in ids)} under Codex. "
         f'Other models go to {upstream} as before.')
    reopen_chatgpt()


def restore_chatgpt():
    state = load_state()
    if not state:
        fail('Model Deck is not set up in the ChatGPT app on this Mac.')
    config = codex_home() / 'config.toml'
    text = config.read_text() if config.exists() else ''
    if top_level(text, 'openai_base_url') == ROUTER_URL:
        text = set_top_level(text, 'openai_base_url', state['previous']['openai_base_url'])
    if top_level(text, 'model_catalog_json') == str(HOME / 'chatgpt-models.json'):
        text = set_top_level(text, 'model_catalog_json', state['previous']['model_catalog_json'])
    config.write_text(text)
    plist = Path.home() / 'Library/LaunchAgents' / f'{ROUTER_LABEL}.plist'
    subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}/{ROUTER_LABEL}'], capture_output=True)
    plist.unlink(missing_ok=True)
    (HOME / 'chatgpt.json').unlink()
    note('the ChatGPT app is back to its previous models and address.')
    reopen_chatgpt()


def install_router(server, own_source):
    script = HOME / f'{NAME}.py'
    script.write_text(own_source() if callable(own_source) else own_source)
    wrapper = HOME / 'router.sh'
    # launchd starts bash rather than Python: macOS Local Network privacy blocks LAN connections
    # from a Python that launchd runs directly, but lets Apple's Python through when bash starts it.
    wrapper.write_text(f'#!/bin/bash\n/usr/bin/python3 -u {json.dumps(str(script))} router\n')
    wrapper.chmod(0o755)
    plist = Path.home() / 'Library/LaunchAgents' / f'{ROUTER_LABEL}.plist'
    log = HOME / 'router.log'
    plist.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{ROUTER_LABEL}</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>{wrapper}</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict>
</plist>
''')
    domain = f'gui/{os.getuid()}'
    subprocess.run(['launchctl', 'bootout', f'{domain}/{ROUTER_LABEL}'], capture_output=True)
    for _ in range(20):
        if subprocess.run(['launchctl', 'bootstrap', domain, str(plist)], capture_output=True).returncode == 0:
            break
        time.sleep(0.5)  # launchd needs a moment after bootout before the label is free again.
    for _ in range(40):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{ROUTER_PORT}/model-deck-router/health', timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    fail(f'the router did not start. Its log is {log}.')


def reopen_chatgpt():
    running = subprocess.run(['pgrep', '-x', 'ChatGPT'], capture_output=True).returncode == 0
    if not running:
        subprocess.run(['open', '-a', 'ChatGPT'])
        return
    if sys.stdin.isatty() and input('ChatGPT is open. Quit and reopen it now so it loads the change? '
                                    'Codex threads that are running will stop. [y/N] ').strip().lower() == 'y':
        subprocess.run(['osascript', '-e', 'quit app "ChatGPT"'])
        for _ in range(40):
            if subprocess.run(['pgrep', '-x', 'ChatGPT'], capture_output=True).returncode != 0:
                break
            time.sleep(0.25)
        subprocess.run(['open', '-a', 'ChatGPT'])
    else:
        note('quit ChatGPT (Cmd-Q) and open it again to load the change.')


class Router(http.server.BaseHTTPRequestHandler):
    """Sends the ChatGPT app's Model Deck models to Model Deck and everything else where it went before."""
    protocol_version = 'HTTP/1.1'
    state = {}

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/model-deck-router/health':
            return self.reply(200, {'ok': True, 'models': self.state['models']})
        if self.headers.get('Upgrade', '').lower() == 'websocket':
            # Codex tries a websocket first and falls back to streaming over HTTP.
            return self.reply(426, {'error': {'message': 'Upgrade Required'}})
        body = self.read_body()
        model = self.model_of(body)
        local = model in self.state['models']
        if local:
            target = self.state['server'] + self.path
        else:
            target = self.state['upstream'] + (self.path[3:] if self.path.startswith('/v1') else self.path)
        encoding = self.headers.get('Content-Encoding')
        if not local and self.command == 'POST' and self.path.endswith('/responses'):
            body, encoding = self.without_local_reasoning(body, encoding)
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in HOP_BY_HOP and k.lower() != 'content-encoding' and not (local and k.lower() in CREDENTIALS)}
        if encoding:
            headers['Content-Encoding'] = encoding
        url = urllib.parse.urlsplit(target)
        connection = (http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection)(url.netloc, timeout=900)
        started = time.monotonic()
        try:
            connection.request(self.command, url.path + (f'?{url.query}' if url.query else ''), body=body or None, headers=headers)
            upstream = connection.getresponse()
        except OSError as exc:
            connection.close()
            where = 'Model Deck' if local else 'the previous Codex address'
            return self.reply(502, {'error': {'message': f'{where} at {url.netloc} did not answer ({exc}).'}})
        try:
            self.relay(upstream)
        finally:
            connection.close()
        if local:
            print(time.strftime('%Y-%m-%dT%H:%M:%S'), model, upstream.status, f'{time.monotonic() - started:.1f}s', file=sys.stderr, flush=True)

    do_POST = do_PUT = do_PATCH = do_DELETE = do_GET

    def read_body(self):
        if self.headers.get('Content-Length'):
            return self.rfile.read(int(self.headers['Content-Length']))
        if 'chunked' not in self.headers.get('Transfer-Encoding', '').lower():
            return b''
        body = b''
        while True:
            size = int(self.rfile.readline().split(b';')[0], 16)
            if size == 0:
                self.rfile.readline()
                return body
            body += self.rfile.read(size)
            self.rfile.readline()

    def without_local_reasoning(self, body, encoding):
        """The request without reasoning a Model Deck model wrote, sent uncompressed. A thread switched to an
        OpenAI model still holds that reasoning as plain text with no encrypted copy, and OpenAI refuses the
        whole request over it ("Invalid 'input[5].content': array too long"). A body this cannot read goes as it came."""
        raw = body
        if encoding == 'zstd':
            zstd = shutil.which('zstd') or shutil.which('/opt/homebrew/bin/zstd')
            unpacked = zstd and subprocess.run([zstd, '-dcq'], input=body, capture_output=True)
            if not unpacked or unpacked.returncode:
                return body, encoding
            raw = unpacked.stdout
        elif encoding:
            return body, encoding
        try:
            payload = json.loads(raw)
            items = payload['input']
            kept = [item for item in items if not (item.get('type') == 'reasoning' and not item.get('encrypted_content'))]
        except (ValueError, TypeError, KeyError, AttributeError):
            return body, encoding
        if len(kept) == len(items):
            return body, encoding
        return json.dumps({**payload, 'input': kept}).encode(), None

    def model_of(self, body):
        # Codex names the model in a header, so a compressed body needs no decoding.
        hint = re.search(r'(?:^|[\s;,])model=([^\s;,]+)', self.headers.get('x-codex-routing-hint', ''))
        if hint:
            return hint.group(1)
        if not body or self.headers.get('Content-Encoding'):
            return None
        try:
            return json.loads(body).get('model')
        except (ValueError, AttributeError):
            return None

    def relay(self, upstream):
        self.send_response(upstream.status, upstream.reason)
        for key, value in upstream.getheaders():
            if key.lower() not in HOP_BY_HOP:
                self.send_header(key, value)
        if upstream.status in (204, 304) or self.command == 'HEAD':
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self.send_header('Transfer-Encoding', 'chunked')
        self.end_headers()
        try:
            while True:
                data = upstream.read1(65536)
                if not data:
                    break
                self.wfile.write(b'%x\r\n%s\r\n' % (len(data), data))
                self.wfile.flush()
            self.wfile.write(b'0\r\n\r\n')
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # Codex hangs up as soon as it reads response.completed, and when a turn is stopped.
            self.close_connection = True

    def reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class RouterServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # Codex drops idle keep-alive connections; only other failures are worth a traceback.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def serve_router():
    state = load_state()
    if not state:
        fail('no ChatGPT setup to route for. Run `model-deck launch chatgpt` first.')
    Router.state = state
    server = RouterServer(('127.0.0.1', ROUTER_PORT), Router)
    print(time.strftime('%Y-%m-%dT%H:%M:%S'), f"routing {', '.join(state['models'])} to {state['server']}, "
          f"everything else to {state['upstream']}", file=sys.stderr, flush=True)
    server.serve_forever()


def list_models(server):
    for model in sorted(fetch_models(server), key=lambda m: (not serving(m), m['id'])):
        print(f"{model['id']:<44} {model['status']:<10} {model['machineName']:<22} {model['name']}")


def main(argv):
    extra = []
    if '--' in argv:
        argv, extra = argv[:argv.index('--')], argv[argv.index('--') + 1:]
    parser = argparse.ArgumentParser(prog='model-deck', description='Run Model Deck models in other apps.')
    parser.add_argument('--server', help='Model Deck LAN gateway, for example http://192.168.1.10:9292')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('models', help='list the server\'s models')
    launch = commands.add_parser('launch', help='run a model in an app')
    launch.add_argument('app', choices=sorted(APPS), help='chatgpt (the ChatGPT app), claude, codex or opencode')
    launch.add_argument('--model', help='Model Deck model id; asks when left out')
    launch.add_argument('--restore', action='store_true', help='chatgpt only: put the app back the way it was')
    commands.add_parser('router', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.command == 'router':
        return serve_router()
    server = server_url(args.server)
    if args.command == 'models':
        return list_models(server)
    app = APPS[args.app]
    if args.restore:
        if app != 'chatgpt':
            fail(f'{args.app} keeps no Model Deck settings between runs, so there is nothing to restore.')
        return restore_chatgpt()
    model = pick_model(fetch_models(server), args.model)
    announce(model)
    if app == 'chatgpt':
        script = Path(__file__)
        source = script.read_text() if script.is_file() else (lambda: get(server + '/model-deck/cli').decode())
        return launch_chatgpt(server, model, source)
    {'claude': launch_claude, 'codex': launch_codex, 'opencode': launch_opencode}[app](server, model, extra)


if __name__ == '__main__':
    main(sys.argv[1:])
