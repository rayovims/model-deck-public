"""Single-owner orchestration service behind the Model Deck server's authentication."""
import asyncio
import contextlib
import hmac
import json
import os
import sys
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .engine import Hermes
from .assistant import Assistant
from .readiness import Readiness, wake_option, model_computers, asleep
from .store import Store
from .preview import Previews
from .workspace import Sandbox, TaskError, command, git, github_url, check_scope, product_name

ACTIVE = ('queued', 'running', 'stopping')
ID = re.compile(r'[a-f0-9]{24}')
SESSION_DAYS = 14


class Controller:
    def __init__(self, root, config, api_key):
        # Docker reads --mount as CSV, so these characters would split or
        # extend the workspace bind mount's options.
        if any(character in str(root.resolve()) for character in ',"\n'):
            raise ValueError('MODEL_DECK_ROOT ' + str(root.resolve()) + ' contains a comma, double quote or line break, '
                             'which Docker cannot take in a bind mount. Move the orchestrator directory to a path '
                             'without them and update MODEL_DECK_ROOT.')
        self.root, self.config, self.api_key = root, config, api_key
        self.product = product_name(config)
        self.store = Store(root / 'state')
        self.store.recover()
        self.prune_sessions()
        self.sandbox = Sandbox(config['sandboxImage'], str(root.resolve()))
        self.previews = Previews(root / 'previews')
        self.hermes = Hermes(config, root, self.sandbox, self.store.event)
        self.jobs = {}
        self.imports = set()
        self.run_lock = asyncio.Lock()
        self.http = httpx.AsyncClient(timeout=30, follow_redirects=False)
        self.assistant = Assistant(self)
        self.readiness = Readiness(self)
        self.sleeping_models = []

    def prune_sessions(self):
        # Each agent turn gets its own HERMES_HOME, which nothing reads after the
        # turn ends, and no turn is running while the service starts.
        cutoff = time.time() - SESSION_DAYS * 86400
        sessions = self.root / 'sessions'
        if sessions.is_dir():
            for home in sessions.iterdir():
                if home.is_dir() and not home.is_symlink() and home.stat().st_mtime < cutoff:
                    shutil.rmtree(home)

    def project_path(self, ident):
        if not ID.fullmatch(ident):
            raise TaskError('Invalid project identity.')
        return self.root / 'projects' / ident / 'repository'

    def task_path(self, ident):
        if not ID.fullmatch(ident):
            raise TaskError('Invalid task identity.')
        return self.root / 'workspaces' / ident

    async def fleet(self):
        try:
            response = await self.http.get(self.config['guardUrl'].rstrip('/') + '/bridge/model-deck/state',
                                           headers={'Authorization': 'Bearer ' + self.api_key})
            response.raise_for_status()
            fleet = response.json()
            if not isinstance(fleet, dict):
                raise TaskError(self.unexpected_answer())
            self.remember_models(fleet)
            return fleet
        except (httpx.HTTPError, ValueError):
            raise TaskError('The fleet could not be reached. Restore the machine connection and retry.')

    def unexpected_answer(self):
        return 'The ' + self.product + ' server answered unexpectedly. Check that it is running and up to date, then retry.'

    def remember_models(self, fleet):
        # Sleeping standalone computers disappear from the server's live
        # catalog. Retain verified metadata, never treat it as live readiness.
        saved = self.store.get('catalog', 'models') or {'id': 'models', 'models': []}
        known = {m['id']: m for m in saved['models']}
        live = {m['id']: m for m in fleet.get('models', [])}
        for ident, model in list(known.items()):
            computers = model_computers(fleet, model)
            if ident not in live and (not computers or all(m.get('online') and not asleep(m) for m in computers)):
                del known[ident]
        for ident, model in live.items():
            known[ident] = {**model, 'status': 'offline', 'available': False}
        value = {'id': 'models', 'models': list(known.values())[:1000]}
        if value != saved:
            self.store.put('catalog', value)
        self.sleeping_models = [{**m, 'sleepingCatalog': True} for m in value['models'] if m['id'] not in live
            and any(asleep(pc) for pc in model_computers(fleet, m))]
        fleet['models'] = [*fleet.get('models', []), *self.sleeping_models]

    def save(self, row, **updates):
        saved = self.store.get('tasks', row['id'])
        if saved:
            row['guidance'] = list(dict.fromkeys([*saved.get('guidance', []), *row.get('guidance', [])]))
        row.update(updates, updatedAt=time.time())
        self.store.put('tasks', row)

    def public_task(self, row):
        return {key: value for key, value in row.items() if key not in ('guidance',)}

    def runtime(self):
        ready = Path(self.config.get('hermesPython', '')).is_file() and any(Path(self.config.get('hermesSource', ''), name).is_file() for name in ('.model-deck-revision', '.ownlight-revision', '.talos-revision'))
        return {'name': 'Hermes', 'ready': ready, 'computer': self.assistant.host.identity(),
                'detail': 'Hermes is ready in its isolated ' + self.product + ' environment.' if ready else 'The ' + self.product + ' Hermes runtime is not installed. Complete the local service setup.'}

    def index(self):
        return {'projects': sorted(self.store.all('projects'), key=lambda row: row['name']),
                'sleepingModels': self.sleeping_models,
                'tasks': [{**{key: row[key] for key in ('id', 'title', 'status')}, 'kind': row.get('kind', 'coding')} for row in sorted(self.store.all('tasks'), key=lambda row: row['createdAt'], reverse=True)[:100]],
                'defaults': {**self.config.get('defaults', {'coordinator': '', 'workers': []}),
                             'project': next((p['id'] for p in self.store.all('projects') if p.get('kind') == 'assistant' and p['status'] == 'ready'), '')},
                'runtime': self.runtime()}

    async def import_project(self, data):
        if data.get('kind') == 'assistant':
            return self.assistant.add_project(data)
        name, source, test = data.get('name'), github_url(data.get('source')), data.get('testCommand')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise TaskError('Name the coding project using 1 to 100 characters.')
        if not isinstance(test, str) or not 1 <= len(test.strip()) <= 1000:
            raise TaskError('Provide the project test command.')
        if len(self.imports) >= 2:
            raise TaskError('Two projects are importing. Wait for one to finish.')
        if len(self.store.all('projects')) >= 50:
            raise TaskError('This installation supports up to 50 projects.')
        ident = secrets.token_hex(12)
        row = {'id': ident, 'name': name.strip(), 'source': source, 'testCommand': test.strip(), 'status': 'importing'}
        self.store.put('projects', row)

        async def run():
            try:
                path = self.project_path(ident)
                path.parent.mkdir(parents=True, mode=0o700)
                code, output = await command(['git', '-c', 'core.hooksPath=/dev/null',
                    'clone', '--no-recurse-submodules', '--', source, str(path)], timeout=180)
                if code:
                    raise TaskError('Repository import failed. Check that it is public and reachable. ' + output[-1000:])
                await git(path, 'rev-parse', '--verify', 'HEAD')
                row['status'] = 'ready'
            except Exception as error:
                row.update(status='failed', error=str(error)[:2000])
            finally:
                self.store.put('projects', row)
        job = asyncio.create_task(run())
        self.imports.add(job)
        job.add_done_callback(self.imports.discard)
        return row

    async def create(self, data, parent=None):
        data = dict(data)
        project_id = data.get('projectId')
        selected_project = self.store.get('projects', project_id) if isinstance(project_id, str) else None
        if data.get('conversationId') or (selected_project and selected_project.get('kind') == 'assistant'):
            return await self.assistant.send(data)
        data['wakeSleeping'] = wake_option(data)
        if isinstance(data.get('prompt'), str):
            data['prompt'] = data['prompt'].strip()
        ident = data.get('id') or secrets.token_hex(12)
        if not isinstance(ident, str) or not ID.fullmatch(ident):
            raise TaskError('Invalid task identity.')
        old = self.store.get('tasks', ident)
        if old:
            for field in ('projectId', 'prompt', 'coordinator', 'workers', 'wakeSleeping'):
                if old.get(field, False if field == 'wakeSleeping' else None) != data.get(field):
                    raise TaskError('This task identity was already used. Start a new task.')
            return self.public_task(old)
        project = selected_project
        prompt, coordinator, workers = data.get('prompt'), data.get('coordinator'), data.get('workers')
        if not project or project['status'] != 'ready':
            raise TaskError('Choose a project that has finished importing.')
        if not isinstance(prompt, str) or not 10 <= len(prompt.strip()) <= 12000:
            raise TaskError('Describe the coding task using 10 to 12,000 characters.')
        if not isinstance(coordinator, str) or not isinstance(workers, list) or not 1 <= len(workers) <= 4 or any(not isinstance(v, str) for v in workers):
            raise TaskError('Choose a coordinator and one to four coding workers.')
        if len(set(workers)) != len(workers) or coordinator in workers:
            raise TaskError('Choose different model instances for the coordinator and each worker.')
        if not self.runtime()['ready']:
            raise TaskError(self.runtime()['detail'])
        fleet = await self.fleet()
        wake_models = self.readiness.check(fleet, coordinator, workers, data['wakeSleeping'])
        if self.store.get('tasks', ident):
            # A concurrent send may have been admitted while fleet was read.
            return await self.create(data, parent)
        if len(self.jobs) >= 8:
            raise TaskError('Eight coding tasks are queued. Wait for a task to finish.')
        now = time.time()
        row = {'id': ident, 'projectId': project['id'], 'title': prompt.strip().splitlines()[0][:100],
               'prompt': prompt.strip(), 'coordinator': coordinator, 'workers': workers,
               'status': 'queued', 'phase': 'preparing', 'createdAt': now, 'updatedAt': now,
               'steps': [], 'guidance': [], 'parentId': parent,
               'wakeSleeping': data['wakeSleeping'], 'wakeModels': wake_models}
        if parent:
            previous = self.store.get('tasks', parent)
            row['guidance'] = previous.get('guidance', [])[-18:]
            row['guidance'].append('Previous attempt needs correction: ' + previous.get('error', '') + '\n' +
                                   previous.get('review', {}).get('summary', ''))
        self.store.put('tasks', row)
        self.store.event(ident, 'queued', 'Task saved. It will run when the coding team is available.')
        job = asyncio.create_task(self.run(row))
        self.jobs[ident] = job
        job.add_done_callback(lambda _: self.jobs.pop(ident, None))
        return self.public_task(row)

    @staticmethod
    def check_team(fleet, coordinator, workers, require_loaded=True):
        if fleet.get('locked'):
            raise TaskError('The fleet is unavailable for personal tasks. Wait for the current reservation or recovery to finish.')
        models = {row['id']: row for row in fleet.get('models', [])}
        placements = set()
        for ident in [coordinator, *workers]:
            model = models.get(ident)
            if not model or not model.get('capabilities', {}).get('tools'):
                raise TaskError('One of the selected models is unavailable or does not support tools.')
            if require_loaded and (ident not in fleet.get('running', []) or model.get('status') != 'loaded'):
                raise TaskError('Load the selected models in Library, then try again.')
            if int(model.get('context') or 0) < 65536:
                raise TaskError('Hermes agents need models with at least 65,536 tokens of context. Increase the model context in Library and reload it.')
            device = (model.get('runtimeSettings') or {}).get('ninfer')
            if device:
                placement = (model.get('machine'), device['device'])
                if placement in placements:
                    raise TaskError('Select one NInfer worker per physical GPU.')
                placements.add(placement)

    def guidance(self, ident):
        row = self.store.get('tasks', ident)
        return '\n'.join(row.get('guidance', []))

    async def review_current(self, row, integration, prompt):
        for attempt in range(3):
            guidance = self.guidance(row['id'])
            reviewed = await self.hermes.execute(row['id'], 'review', row['coordinator'],
                                                 integration, prompt, 'review', guidance)
            if guidance == self.guidance(row['id']):
                return reviewed, guidance
            self.store.event(row['id'], 'review-updated',
                             'New owner guidance arrived during review. Reviewing it before approval.')
        raise TaskError('Guidance kept changing during review. Saved changes are retained; retry to review the latest instructions.')

    async def run(self, row):
        ident = row['id']
        folder = self.task_path(ident)
        integration = folder / 'integration'
        project = self.store.get('projects', row['projectId'])
        repo = self.project_path(project['id'])
        try:
            async with self.run_lock:
                await self.readiness.prepare(row)
                self.save(row, status='running', phase='preparing')
                folder.mkdir(parents=True, mode=0o700)
                if project['source'].startswith('https://github.com/'):
                    await git(repo, 'fetch', '--no-recurse-submodules', 'origin', timeout=120)
                    base = await git(repo, 'rev-parse', 'refs/remotes/origin/HEAD')
                else:
                    base = await git(repo, 'rev-parse', 'HEAD')
                branch = 'model-deck/task-' + ident
                await git(repo, 'worktree', 'add', '-b', branch, str(integration), base)
                self.save(row, baseCommit=base, branch=branch, phase='planning')
                planning = await self.hermes.execute(ident, 'plan', row['coordinator'], integration,
                    row['prompt'] + '\nProject test command: ' + project['testCommand'], 'plan', self.guidance(ident))
                row['steps'] = planning['steps']
                if planning.get('preview'):
                    row['previewRequest'] = planning['preview']
                self.save(row, phase='implementing')
                self.store.event(ident, 'plan', planning['summary'])
                completed = set()
                while len(completed) < len(row['steps']):
                    ready = [step for step in row['steps'] if step['id'] not in completed and set(step['dependsOn']) <= completed]
                    ready = ready[:len(row['workers'])]
                    if not ready:
                        raise TaskError('The plan has unresolved dependencies.')
                    revision = await git(integration, 'rev-parse', 'HEAD')

                    async def worker(step, model):
                        location = folder / step['id']
                        await git(repo, 'worktree', 'add', '--detach', str(location), revision)
                        step.update(status='running', model=model, startedAt=time.time())
                        self.save(row)
                        context = '\n'.join(s['title'] + ': ' + s.get('summary', '') for s in row['steps'] if s['id'] in completed)
                        try:
                            result = await self.hermes.execute(ident, step['id'], model, location,
                                'Overall request:\n' + row['prompt'] + '\nYour assigned task:\n' + step['goal'] +
                                '\nCompleted work:\n' + context + '\nProject test command: ' + project['testCommand'],
                                'worker', self.guidance(ident), files=step['files'])
                            await check_scope(location, step['files'])
                            # Git metadata must still identify the controller-owned worktree.
                            expected = await git(repo, 'rev-parse', '--git-common-dir')
                            actual = await git(location, 'rev-parse', '--git-common-dir')
                            if (location / actual).resolve() != (repo / expected).resolve():
                                raise TaskError('Workspace Git metadata changed. The task was stopped.')
                            await git(location, 'add', '--all')
                            patch = await git(location, 'diff', '--cached', '--binary', '--no-ext-diff', revision)
                            if len(patch.encode()) > 2 * 1024 * 1024:
                                raise TaskError('The proposed change exceeds the 2 MiB task limit.')
                            (folder / (step['id'] + '.patch')).write_text(patch + '\n' if patch else '')
                            step.update(summary=result['summary'], status='completed', completedAt=time.time())
                            self.save(row)
                            return step, patch
                        except Exception as failure:
                            step.update(status='failed', error=str(failure)[:4000], completedAt=time.time())
                            self.save(row)
                            raise

                    jobs = [asyncio.create_task(worker(step, row['workers'][(len(completed) + i) % len(row['workers'])])) for i, step in enumerate(ready)]
                    try:
                        results = await asyncio.gather(*jobs, return_exceptions=True)
                    except BaseException:
                        for job in jobs:
                            job.cancel()
                        await asyncio.gather(*jobs, return_exceptions=True)
                        raise
                    failures = []
                    for outcome in results:
                        if isinstance(outcome, BaseException):
                            failures.append(outcome)
                            continue
                        step, patch = outcome
                        if patch:
                            patch_path = folder / (step['id'] + '.patch')
                            patch_path.write_text(patch + '\n')
                            # A conflict remains visible for inspection; never discard worker changes.
                            await git(integration, 'apply', '--index', '--3way', str(patch_path))
                            await git(integration, 'commit', '-m', step['title'])
                        completed.add(step['id'])
                    self.save(row)
                    if failures:
                        raise failures[0]
                for cycle in range(2):
                    self.save(row, phase='testing')
                    test = await self.sandbox.run(integration, project['testCommand'], ident + '-tests', timeout=300)
                    self.save(row, test=test)
                    await self.capture_diff(row, integration)
                    self.save(row, phase='reviewing')
                    review_prompt = ('Original request:\n' + row['prompt'] + '\nWorker results:\n' +
                        '\n'.join(step['title'] + ': ' + step.get('summary', '') for step in row['steps']) +
                        '\nTest evidence:\n' + json.dumps(test) + '\nCombined diff:\n' + (folder / 'result.patch').read_text()[:100000])
                    reviewed, reviewed_guidance = await self.review_current(row, integration, review_prompt)
                    self.save(row, review=reviewed['review'], summary=reviewed['summary'])
                    if test['exitCode'] == 0 and reviewed['review']['approved']:
                        break
                    if cycle == 0:
                        self.store.event(ident, 'revision', 'Sending test and review findings back to a coding worker for one correction pass.')
                        self.save(row, phase='implementing')
                        revision = await git(integration, 'rev-parse', 'HEAD')
                        repair = {'id': 'review-fix-' + secrets.token_hex(3), 'title': 'Address test and review findings',
                                  'goal': 'Correct the combined implementation using this evidence. Preserve passing behavior.\n' +
                                          json.dumps(test) + '\nReview findings:\n' + reviewed['review']['summary'],
                                  'files': list(dict.fromkeys(path for item in row['steps'] for path in item['files'])),
                                  'dependsOn': list(completed), 'status': 'pending'}
                        row['steps'].append(repair)
                        step, patch = await worker(repair, row['workers'][0])
                        if patch:
                            patch_path = folder / (step['id'] + '.patch')
                            patch_path.write_text(patch + '\n')
                            await git(integration, 'apply', '--index', '--3way', str(patch_path))
                            await git(integration, 'commit', '-m', step['title'])
                if test['exitCode'] != 0:
                    raise TaskError('The project tests did not pass. Review the test output and saved changes, then retry with guidance.')
                if not reviewed['review']['approved']:
                    raise TaskError('The reviewer found issues. Review the findings and saved changes before retrying.')
                if row.get('previewRequest'):
                    self.save(row, phase='previewing')
                    preview = await self.previews.start(ident, integration, row['previewRequest'])
                    self.save(row, preview=preview)
                    response = await self.http.get(preview['url'])
                    if response.status_code != 200 or not response.content:
                        raise TaskError('The preview did not return its website. Inspect the generated entry page and retry.')
                    self.save(row, summary=(row.get('summary') or '') +
                              '\n\nPreview verified on the orchestration computer: ' + preview['url'] +
                              ' (HTTP 200). This is the server computer’s localhost; remote clients need a local port forward.')
                    self.store.event(ident, 'preview', 'Persistent preview is running: ' + preview['url'])
                result_commit = await git(integration, 'rev-parse', 'HEAD')
                if reviewed_guidance != self.guidance(ident):
                    raise TaskError('New guidance arrived after the final review. Saved changes are retained; retry to include it before approval.')
                self.save(row, status='completed', phase='ready', resultCommit=result_commit)
                self.store.event(ident, 'completed', 'Tests passed and the coordinator approved the change. The patch is ready for your review.')
        except asyncio.CancelledError:
            self.save(row, status='cancelled', error='The task was stopped. Completed changes are retained.')
            self.store.event(ident, 'cancelled', 'Task stopped. No changes were published.')
        except Exception as failure:
            self.save(row, status='blocked', error=str(failure)[:5000])
            self.store.event(ident, 'blocked', row['error'])
        finally:
            if row['status'] != 'completed' and row.get('preview'):
                await self.previews.stop(ident)
                row['preview']['status'] = 'stopped'
            if integration.exists() and row.get('baseCommit'):
                with contextlib.suppress(Exception):
                    await self.capture_diff(row, integration)
            for step in row['steps']:
                if step['status'] == 'running':
                    step['status'] = 'cancelled' if row['status'] == 'cancelled' else 'interrupted'
            self.save(row)

    async def capture_diff(self, row, integration):
        diff = await git(integration, 'diff', '--binary', '--no-ext-diff', row['baseCommit'])
        (self.task_path(row['id']) / 'result.patch').write_text(diff + '\n' if diff else '')

    def detail(self, ident):
        row = self.store.get('tasks', ident)
        if not row:
            raise TaskError('Task not found.')
        path = self.task_path(ident) / 'result.patch'
        diff = path.read_text() if path.is_file() and path.stat().st_size <= 2 * 1024 * 1024 else ''
        return {'task': self.public_task(row), 'events': self.store.events(ident), 'diff': diff}

    async def stop(self, ident):
        row = self.store.get('tasks', ident)
        if not row:
            raise TaskError('Task not found.')
        if row.get('preview', {}).get('status') == 'running':
            await self.previews.stop(ident)
            row = self.store.get('tasks', ident)
            row['preview']['status'] = 'stopped'
            self.save(row)
        if row['status'] in ACTIVE:
            self.save(row, status='stopping')
            job = self.jobs.get(ident)
            if job:
                job.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await job
                latest = self.store.get('tasks', ident)
                if latest['status'] == 'stopping':
                    if latest.get('kind') == 'assistant':
                        latest['messages'][-1]['status'] = 'cancelled'
                    self.save(latest, status='cancelled', error='The queued task was stopped.')
            else:
                self.save(row, status='interrupted')
        return {'id': ident}

    async def close(self):
        for job in [*self.jobs.values(), *self.imports]:
            job.cancel()
        await asyncio.gather(*self.jobs.values(), *self.imports, return_exceptions=True)
        await self.sandbox.cleanup()
        await self.previews.close()
        await self.http.aclose()


def create_app(controller):
    @asynccontextmanager
    async def lifespan(app):
        await controller.sandbox.cleanup()
        for row in controller.store.all('tasks'):
            if row.get('preview', {}).get('status') == 'running':
                try:
                    row['preview'] = controller.previews.restore(row['id'], row['preview'])
                except (OSError, ValueError, TaskError) as error:
                    row['preview'].update(status='failed', error=str(error))
                controller.save(row)
        yield
        await controller.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware('http')
    async def authenticate(request, call_next):
        expected = 'Bearer ' + controller.api_key
        supplied = request.headers.get('authorization', '')
        if not controller.api_key or not hmac.compare_digest(expected, supplied):
            return JSONResponse({'error': {'message': 'Task service authentication required.'}}, status_code=401)
        try:
            response = await call_next(request)
            response.headers['Cache-Control'] = 'no-store'
            return response
        except Exception:
            return JSONResponse({'error': {'message': 'The task service could not finish this operation.'}}, status_code=500)

    @app.exception_handler(TaskError)
    async def task_error(request, failure):
        return JSONResponse({'error': {'message': str(failure)}}, status_code=409)

    async def body(request):
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 64000:
                raise TaskError('Keep task requests under 64 KB.')
        try:
            value = json.loads(raw)
        except ValueError:
            raise TaskError('Send a JSON object.')
        if not isinstance(value, dict):
            raise TaskError('Send a JSON object.')
        return value

    @app.get('/orchestration')
    async def index():
        with contextlib.suppress(TaskError):
            await controller.fleet()
        return controller.index()

    @app.post('/orchestration/projects')
    async def projects(request: Request):
        return await controller.import_project(await body(request))

    @app.post('/orchestration/tasks')
    async def tasks(request: Request):
        return await controller.create(await body(request))

    @app.get('/orchestration/tasks/{ident}')
    async def detail(ident: str):
        if not ID.fullmatch(ident):
            raise TaskError('Invalid task identity.')
        return controller.detail(ident)

    @app.post('/orchestration/tasks/{ident}/{action}')
    async def action(ident: str, action: str, request: Request):
        if not ID.fullmatch(ident):
            raise TaskError('Invalid task identity.')
        data = await body(request)
        row = controller.store.get('tasks', ident)
        if not row:
            raise TaskError('Task not found.')
        if action == 'stop':
            return await controller.stop(ident)
        if action == 'retry':
            if row['status'] in ACTIVE:
                raise TaskError('Stop this task before retrying it.')
            if row.get('kind') == 'assistant':
                message = next(m['content'] for m in reversed(row['messages']) if m['role'] == 'user')
                return await controller.assistant.send({'conversationId': ident,
                    'prompt': 'Please retry my previous request: ' + message[:11800]})
            return await controller.create({**{key: row[key] for key in ('projectId', 'prompt', 'coordinator', 'workers')},
                'wakeSleeping': row.get('wakeSleeping', False)}, parent=ident)
        if action == 'guidance':
            message = data.get('message')
            if row['status'] not in ACTIVE or not isinstance(message, str) or not 1 <= len(message.strip()) <= 4000:
                raise TaskError('Send 1 to 4,000 characters of guidance to an active task.')
            if len(row.get('guidance', [])) >= 20:
                raise TaskError('This task already has 20 guidance messages.')
            row.setdefault('guidance', []).append(message.strip())
            controller.save(row)
            controller.store.event(ident, 'guidance', 'Owner guidance saved for the next agent stage.')
            return {'id': ident}
        raise TaskError('Task operation not found.')

    return app


def listen_address(config):
    listen = config.get('listen', {})
    host = listen.get('host', '127.0.0.1') if isinstance(listen, dict) else None
    port = listen.get('port', 9460) if isinstance(listen, dict) else None
    if not isinstance(host, str) or not host or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Set listen in config.json to a host and a port from 1 to 65535, '
                         'such as {"host": "127.0.0.1", "port": 9460}, or remove it to use that default.')
    return host, port


def setting(name):
    """MODEL_DECK_<name>, or the value an installation made under an earlier product name set."""
    return next((os.environ[key] for key in ('MODEL_DECK_' + name, 'OWNLIGHT_' + name, 'TALOS_' + name) if os.environ.get(key)), None) or sys.exit(f'Set MODEL_DECK_{name}.')


def main():
    import uvicorn
    root = Path(setting('ROOT')).resolve()
    config = json.loads((root / 'config.json').read_text())
    host, port = listen_address(config)
    controller = Controller(root, config, setting('API_KEY'))
    uvicorn.run(create_app(controller), host=host, port=port, access_log=False)


if __name__ == '__main__':
    main()
