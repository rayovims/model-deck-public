"""Partner-only cleanup for inference containers orphaned by a head reboot.

Executed over SSH while the head admission lane is reserved. The partner has
no llama-swap registry of its own. Stop only recognized inference entrypoints;
never stop arbitrary containers or ComfyUI. No container logs are read.
"""
import json
from pathlib import PurePosixPath
import subprocess


def inference_container(config):
    argv = (config.get('Entrypoint') or []) + (config.get('Cmd') or [])
    if not isinstance(argv, list) or not all(isinstance(v, str) for v in argv):
        return False
    names = {PurePosixPath(v).name for v in argv}
    return bool(names & {'tensorfold', 'llama-server', 'vllm', 'sglang.launch_server',
                         'vllm.entrypoints.openai.api_server', 'vllm.entrypoints.cli.main'})


def cleanup():
    def run(*argv):
        return subprocess.check_output(argv, text=True, timeout=60)
    ids = run('docker', 'ps', '-q').split()
    stopped = 0
    if ids:
        for row in json.loads(run('docker', 'inspect', *ids)):
            if inference_container(row.get('Config', {})):
                run('docker', 'stop', '--timeout', '30', row['Id'])
                state = json.loads(run('docker', 'inspect', row['Id']))[0]['State']
                if state.get('Running'):
                    raise RuntimeError('Partner inference container did not stop')
                stopped += 1
    print(json.dumps({'stopped': stopped}))


if __name__ == '__main__':
    cleanup()
