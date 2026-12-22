"""Git ownership, project import and CPU-only command containers."""
import asyncio
import contextlib
import hashlib
import os
import re
import shutil
import signal
from pathlib import Path


class TaskError(Exception):
    pass


class CommandTimeout(TimeoutError):
    def __init__(self, output):
        super().__init__('The command reached its time limit.')
        self.output = output


def product_name(config):
    name = config.get('productName', 'Model Deck')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        raise ValueError('Set productName in config.json to 1 to 60 characters, or remove it to use Model Deck.')
    return name.strip()


def tool_path():
    # Git and Docker may live outside the base directories, such as in
    # /opt/homebrew/bin or /snap/bin; find them on the service's own PATH.
    found = [os.path.dirname(path) for name in ('git', 'docker') if (path := shutil.which(name))]
    return ':'.join(dict.fromkeys([*found, '/usr/local/bin', '/usr/bin', '/bin']))


TOOL_PATH = tool_path()


def clean_env():
    return {'PATH': TOOL_PATH, 'LANG': 'C.UTF-8',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
            'GIT_TERMINAL_PROMPT': '0'}


async def command(args, cwd=None, timeout=120, stdin=None, env=None):
    proc = await asyncio.create_subprocess_exec(*map(str, args), cwd=cwd,
        env=clean_env() if env is None else env, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    output = bytearray()
    async def communicate():
        if stdin is not None:
            proc.stdin.write(stdin)
            await proc.stdin.drain()
            proc.stdin.close()
        while chunk := await proc.stdout.read(8192):
            output.extend(chunk)
            if len(output) > 3 * 1024 * 1024:
                del output[:-3 * 1024 * 1024]
        await proc.wait()
    try:
        await asyncio.wait_for(communicate(), timeout)
    except BaseException as error:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        if isinstance(error, TimeoutError):
            raise CommandTimeout(output.decode(errors='replace')) from error
        raise
    return proc.returncode, output.decode(errors='replace')


async def git(path, *args, check=True, timeout=120):
    code, text = await command(['git', '-c', 'core.hooksPath=/dev/null',
        '-c', 'core.fsmonitor=false', '-c', 'protocol.file.allow=never',
        '-c', 'user.name=Model Deck', '-c', 'user.email=model-deck@localhost',
        '-C', path, *args], timeout=timeout)
    if code and check:
        raise TaskError(text[-4000:] or 'Git could not finish the operation.')
    return text.strip()


def github_url(value):
    if not isinstance(value, str) or not re.fullmatch(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?', value) or '..' in value:
        raise TaskError('Use a public GitHub repository URL without credentials or query parameters.')
    return value.rstrip('/')


def scoped_file(root, name, write=False):
    if not isinstance(name, str) or not name or len(name) > 1000:
        raise TaskError('Use a relative path inside this task workspace.')
    relative = Path(name)
    if relative.is_absolute() or '..' in relative.parts or '.git' in relative.parts:
        raise TaskError('This path is outside the task files.')
    path = root / relative
    # Reject symlinks on every component, including the final target.
    current = root
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise TaskError('Symbolic links cannot be read or changed by this tool.')
    if not path.resolve().is_relative_to(root.resolve()):
        raise TaskError('This path is outside the task workspace.')
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    return path


class Sandbox:
    def __init__(self, image, owner='default'):
        self.image = image
        self.label = 'dev.model-deck.owner=' + hashlib.sha256(owner.encode()).hexdigest()[:16]
        self.active = set()

    async def run(self, workspace, text, ident, timeout=120):
        if not isinstance(text, str) or not 1 <= len(text) <= 8000:
            raise TaskError('Use a command shorter than 8,000 characters.')
        name = 'model-deck-' + ident
        args = ['docker', 'run', '--rm', '--name', name, '--label', self.label,
                '--network', 'none', '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges', '--pids-limit', '128',
                '--memory', '1536m', '--memory-swap', '1536m', '--cpus', '2',
                '--user', f'{os.getuid()}:{os.getgid()}', '--init',
                '--tmpfs', '/tmp:rw,nosuid,size=256m', '--workdir', '/workspace',
                '--mount', f'type=bind,src={workspace},dst=/workspace',
                '--mount', f'type=bind,src={workspace / ".git"},dst=/workspace/.git,readonly',
                '--env', 'TMPDIR=/tmp', '--env', 'PYTHONDONTWRITEBYTECODE=1',
                self.image, 'bash', '-c', text]
        self.active.add(name)
        try:
            code, output = await command(args, timeout=timeout)
            return {'command': text, 'exitCode': code, 'output': output[-24000:]}
        except CommandTimeout as timeout:
            return {'command': text, 'exitCode': 124,
                    'output': (timeout.output + '\nCommand exceeded its time limit.')[-24000:]}
        finally:
            await command(['docker', 'rm', '-f', name], timeout=15)
            self.active.discard(name)

    async def cleanup(self):
        try:
            code, text = await command(['docker', 'ps', '-aq', '--filter', 'label=' + self.label], timeout=15)
        except FileNotFoundError:
            return
        if not code and text.strip():
            await command(['docker', 'rm', '-f', *text.split()], timeout=30)


def plan_steps(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 6:
        raise TaskError('Delegate between one and six bounded coding tasks.')
    ids = set()
    result = []
    for row in value:
        if not isinstance(row, dict) or not re.fullmatch(r'[a-z][a-z0-9-]{0,30}', str(row.get('id', ''))):
            raise TaskError('Each task needs a short unique id.')
        ident = row['id']
        if ident in ids:
            raise TaskError('Task ids must be unique.')
        if ident in ('integration', 'result'):
            raise TaskError('The task ids integration and result are reserved. Choose another id.')
        title, goal, deps = row.get('title'), row.get('goal'), row.get('dependsOn', [])
        if not isinstance(title, str) or not 1 <= len(title) <= 160 or not isinstance(goal, str) or not 10 <= len(goal) <= 10000:
            raise TaskError('Give each task a title and a complete, bounded goal.')
        if not isinstance(deps, list) or any(not isinstance(dep, str) or dep not in ids for dep in deps):
            raise TaskError('Dependencies must name earlier tasks. Cycles are not allowed.')
        files = scope_paths(row.get('files'))
        ancestors = set(deps)
        # Compute the transitive closure before comparing independent scopes.
        for previous in reversed(result):
            if previous['id'] in ancestors:
                ancestors.update(previous['dependsOn'])
        for previous in result:
            if previous['id'] not in ancestors and (
                any(path_allowed(a, previous['files']) for a in files) or
                any(path_allowed(b, files) for b in previous['files'])
            ):
                raise TaskError('Independent workers must own different files. Add a dependency or split the file assignments.')
        ids.add(ident)
        result.append({'id': ident, 'title': title, 'goal': goal, 'dependsOn': list(dict.fromkeys(deps)), 'files': files, 'status': 'pending'})
    return result


def scope_paths(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 40:
        raise TaskError('Assign each worker 1 to 40 explicit files or directories ending in /.')
    for name in value:
        if (not isinstance(name, str) or not name or len(name) > 500 or
                name.startswith('/') or '\\' in name or
                any(part in ('', '.', '..', '.git') for part in name.rstrip('/').split('/'))):
            raise TaskError('Worker assignments must be relative files or directories, never the whole repository.')
    return list(dict.fromkeys(value))


def path_allowed(name, files):
    return isinstance(name, str) and any(name == entry or (entry.endswith('/') and name.startswith(entry)) for entry in files)


async def check_scope(workspace, files):
    changed = await git(workspace, 'diff', '--name-only', '--no-renames', '-z', 'HEAD')
    untracked = await git(workspace, 'ls-files', '--others', '--exclude-standard', '-z')
    outside = [name for name in (changed + '\0' + untracked).split('\0')
               if name and not path_allowed(name, files)]
    if outside:
        raise TaskError('Worker changed files outside its assignment: ' + ', '.join(outside[:12]) +
                        '. Keep changes within the assigned files.')
