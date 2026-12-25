"""Check that every loaded model reports prompt progress the way Ownlight's agents read it.

Run it after adding a model or changing a runtime:

    python -m model_deck_server.check_progress [--gateway URL] [--model ID ...]

It sends each loaded model one long made-up prompt and never loads or unloads anything. Some runtimes publish progress
beside the reply instead of in it; the server reads that into the request's trace, where Ownlight finds it. With the
server's MODEL_DECK_API_KEY in the environment, those readings count too.
"""
import argparse
import json
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from .names import setting


def read(url, key=''):
    request = urllib.request.Request(url, headers={'authorization': 'Bearer ' + key} if key else {})
    with urllib.request.urlopen(request, timeout=20) as reply:
        return json.load(reply)


def traced(api, key, ident, ended):
    """Each reading the server took beside one request's stream, until that stream ends."""
    found = []
    while not ended.wait(0.4):
        progress = read(f'{api}/bridge/model-deck/requests/{ident}', key)['promptProgress']
        if progress and progress not in found:
            found.append(progress)
    return found


def cursors(lines):
    """Each prompt_progress in a Messages stream, and the error that ended it, if one did."""
    found, failure = [], None
    for line in lines:
        if not line.startswith(b'data: {'):
            continue
        event = json.loads(line[6:])
        if event.get('type') == 'error':
            failure = event['error']['message']
        if event.get('prompt_progress'):
            found.append(event['prompt_progress'])
    return found, failure


def midway(found):
    """Whether a reading arrived with the prompt partly done; only the start and the end make no moving percentage."""
    return any(p['cache'] < p['processed'] < p['total'] for p in found)


def check(gateway, model, api, key):
    # New numbers every time, so a cached prefix cannot hide the prefill.
    prompt = ' '.join(f'Item {n}: value {random.randrange(10**6)}.' for n in range(1500)) + '\nReply with OK.'
    body = {'model': model, 'stream': True, 'max_tokens': 16, 'messages': [{'role': 'user', 'content': prompt}]}
    request = urllib.request.Request(gateway + '/v1/messages', json.dumps(body).encode(), {'content-type': 'application/json'})
    began, ended, beside = time.monotonic(), threading.Event(), None
    with ThreadPoolExecutor(1) as pool:
        try:
            with urllib.request.urlopen(request, timeout=300) as reply:
                if key:
                    beside = pool.submit(traced, api, key, reply.headers['X-Model-Deck-Request'], ended)
                found, failure = cursors(reply)
        except urllib.error.HTTPError as refused:
            found, failure = [], refused.read(300).decode(errors='replace')
        finally:
            ended.set()
    if failure:
        return False, 'request failed: ' + failure
    if midway(found):
        return True, f'{len(found)} readings in {time.monotonic() - began:.1f} s'
    try:
        measured = beside.result() if beside else []
    except urllib.error.URLError as refused:
        return False, f"no moving progress in the reply, and the server's own readings could not be read: {refused}"
    if midway(measured):
        return True, f'{len(measured)} readings taken by the server in {time.monotonic() - began:.1f} s'
    if not key:
        return False, "no moving progress in the reply; set MODEL_DECK_API_KEY to check the server's own readings too"
    return False, 'only start and end readings' if found or measured else 'no progress reported'


def main():
    parser = argparse.ArgumentParser(description='Check that loaded models report prompt progress.')
    parser.add_argument('--gateway', default='http://127.0.0.1:9292')
    parser.add_argument('--api', default='http://127.0.0.1:9410', help="the owner API's address")
    parser.add_argument('--model', action='append', help='a loaded model ID; every loaded model when omitted')
    options = parser.parse_args()
    gateway = options.gateway.rstrip('/')
    loaded = [row['model'] for row in read(gateway + '/running')['running'] if row['state'] == 'ready']
    names = {row['id']: row['name'] for row in read(gateway + '/ownlight/models')['models']}
    missing = set(options.model or ()) - set(loaded)
    if missing:
        parser.error('not loaded: ' + ', '.join(sorted(missing)))
    models = options.model or loaded
    if not models:
        parser.error('no model is loaded')
    with ThreadPoolExecutor(len(models)) as pool:
        outcomes = list(pool.map(lambda model: check(gateway, model, options.api.rstrip('/'), setting('API_KEY')), models))
    for model, (passed, detail) in zip(models, outcomes):
        print('ok  ' if passed else 'FAIL', names.get(model, model), '-', detail)
    return 0 if all(passed for passed, _ in outcomes) else 1


if __name__ == '__main__':
    sys.exit(main())
