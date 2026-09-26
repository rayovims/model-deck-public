"""Explicit owner-account command access for general assistant projects."""
import asyncio
import getpass
import os
import platform
import socket
from pathlib import Path

from .workspace import CommandTimeout, TaskError, clean_env, command


class Host:
    def __init__(self, config, check_access):
        self.config = config
        self.check_access = check_access
        self.lock = asyncio.Lock()

    def identity(self, workspace=None):
        return {'machine': self.config.get('hostMachine', ''),
                'name': self.config.get('hostName') or socket.gethostname(),
                'hostname': socket.gethostname(), 'user': getpass.getuser(),
                'platform': platform.system(), 'architecture': platform.machine(),
                'home': str(Path.home()), 'workspace': str(workspace) if workspace else None,
                'access': 'owner account', 'enabled': self.config.get('hostCommandsEnabled') is True}

    async def run(self, workspace, args):
        if self.config.get('hostCommandsEnabled') is not True:
            raise TaskError('Direct computer access is not enabled on this installation.')
        text = args.get('command')
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 8000:
            raise TaskError('Use a command of 1 to 8,000 characters.')
        timeout = args.get('timeoutSeconds', 120)
        if type(timeout) is not int or not 1 <= timeout <= 300:
            raise TaskError('Use a command timeout from 1 to 300 seconds.')
        directory = args.get('directory') or str(workspace)
        if not isinstance(directory, str):
            raise TaskError('Use a directory path on this computer.')
        path = Path(directory).expanduser()
        path = (workspace / path).resolve() if not path.is_absolute() else path.resolve()
        if not path.is_dir():
            raise TaskError('That working directory does not exist on this computer.')
        env = {**clean_env(), 'HOME': str(Path.home()), 'USER': getpass.getuser(),
               'LOGNAME': getpass.getuser(), 'TERM': 'dumb',
               'PATH': str(Path.home() / '.local/bin') + ':' + str(Path.home() / 'bin') +
                       ':/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'}
        async with self.lock:
            # This is owner shell access, not a physical lease. Never override
            # a fleet lock; inference still goes through the server.
            await self.check_access()
            try:
                code, output = await command(['bash', '--noprofile', '--norc', '-c', text],
                    cwd=path, timeout=timeout, env=env)
            except CommandTimeout as timeout:
                code, output = 124, timeout.output + '\nThe command reached its time limit and was stopped.'
        return {'command': text, 'directory': str(path), 'exitCode': code,
                'output': output[-12000:], 'computer': self.identity(workspace)}
