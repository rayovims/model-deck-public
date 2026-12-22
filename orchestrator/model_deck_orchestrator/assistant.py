"""Durable general conversations with explicit owner-account tools."""
import asyncio
import secrets
import time

from .host import Host
from .readiness import wake_option
from .workspace import TaskError

ACTIVE = ('queued', 'running', 'stopping')


def history_for(messages):
    selected, size = [], 0
    for row in reversed(messages):
        content = row.get('content', '')
        if row['role'] == 'assistant' and row.get('status') != 'completed':
            content = '[The previous assistant turn did not finish.]'
        if len(selected) >= 20 or size + len(content) > 48000:
            break
        selected.append({'role': row['role'], 'content': content})
        size += len(content)
    return list(reversed(selected))


class Assistant:
    def __init__(self, controller):
        self.c = controller
        self.host = Host(controller.config, self.check_access)

    async def check_access(self):
        fleet = await self.c.fleet()
        if fleet.get('locked'):
            raise TaskError('Computer access is paused during the current reservation or recovery.')

    def add_project(self, data):
        name = data.get('name')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise TaskError('Name the assistant project using 1 to 100 characters.')
        if not self.host.identity()['enabled']:
            raise TaskError('Direct computer access is not enabled on this installation.')
        if len(self.c.store.all('projects')) >= 50:
            raise TaskError('This installation supports up to 50 projects.')
        ident = secrets.token_hex(12)
        workspace = self.c.root / 'projects' / ident / 'workspace'
        workspace.mkdir(parents=True, mode=0o700)
        row = {'id': ident, 'kind': 'assistant', 'name': name.strip(), 'status': 'ready',
               'source': 'local assistant', 'testCommand': '', 'computer': self.host.identity(workspace)}
        self.c.store.put('projects', row)
        return row

    async def send(self, data):
        # IDs are also request keys: a reconnect cannot execute a command twice.
        import re
        request_id = data.get('id') or secrets.token_hex(12)
        ident = data.get('conversationId') or request_id
        if any(not isinstance(v, str) or not re.fullmatch(r'[a-f0-9]{24}', v) for v in (request_id, ident)):
            raise TaskError('Invalid conversation identity.')
        prompt = data.get('prompt')
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 12000:
            raise TaskError('Write a message using 1 to 12,000 characters.')
        prompt = prompt.strip()
        row = self.c.store.get('tasks', ident)
        if row:
            if row.get('kind') != 'assistant':
                raise TaskError('Choose a general assistant conversation.')
            old = next((m for m in row['messages'] if m['id'] == request_id and m['role'] == 'user'), None)
            if old:
                if old['content'] != prompt:
                    raise TaskError('This message identity was already used. Write a new message.')
                return self.c.public_task(row)
            if row['status'] in ACTIVE or ident in self.c.jobs:
                raise TaskError('Wait for the current reply or stop it before sending another message.')
            project_id, model = row['projectId'], row['coordinator']
            if len(row['messages']) >= 100:
                raise TaskError('This conversation has reached 50 turns. Start a new conversation in this project.')
        else:
            if data.get('conversationId'):
                raise TaskError('Conversation not found.')
            project_id, model = data.get('projectId'), data.get('coordinator')
        if not isinstance(project_id, str) or not isinstance(model, str):
            raise TaskError('Choose an assistant project and model.')
        project = self.c.store.get('projects', project_id)
        if not project or project.get('kind') != 'assistant' or project['status'] != 'ready':
            raise TaskError('Choose a general assistant project.')
        if not self.host.identity()['enabled'] or not self.c.runtime()['ready']:
            raise TaskError('The assistant runtime or computer access is unavailable.')
        wake = wake_option(data, row.get('wakeSleeping', False) if row else False)
        wake_models = self.c.readiness.check(await self.c.fleet(), model, [], wake)
        if len(self.c.jobs) >= 8:
            raise TaskError('Eight agent jobs are active. Wait for a job to finish.')
        # Recheck after the asynchronous fleet lookup to serialize two sends.
        latest = self.c.store.get('tasks', ident)
        if latest:
            old = next((m for m in latest.get('messages', []) if m['id'] == request_id and m['role'] == 'user'), None)
            if old:
                if old['content'] != prompt:
                    raise TaskError('This message identity was already used.')
                return self.c.public_task(latest)
            if latest['status'] in ACTIVE or ident in self.c.jobs:
                raise TaskError('A reply is already running in this conversation.')
            row = latest
        now = time.time()
        if not row:
            row = {'id': ident, 'kind': 'assistant', 'projectId': project_id,
                   'title': prompt.splitlines()[0][:100], 'prompt': prompt, 'coordinator': model,
                   'workers': [], 'steps': [], 'guidance': [], 'messages': [], 'createdAt': now}
        row['messages'].extend([
            {'id': request_id, 'role': 'user', 'content': prompt, 'at': now, 'status': 'completed'},
            {'id': secrets.token_hex(12), 'role': 'assistant', 'content': '', 'at': now, 'status': 'running'}])
        row['computer'] = self.host.identity(self.c.root / 'projects' / project_id / 'workspace')
        row.update(wakeSleeping=wake, wakeModels=wake_models, preparation='')
        row.pop('error', None)
        self.c.save(row, status='queued', phase='responding')
        job = asyncio.create_task(self.run(row))
        self.c.jobs[ident] = job
        job.add_done_callback(lambda _: self.c.jobs.pop(ident, None))
        return self.c.public_task(row)

    async def run(self, row):
        message = row['messages'][-1]
        last_save = 0
        def delta(text):
            nonlocal last_save
            message['content'] = (message['content'] + text)[-20000:]
            if time.monotonic() - last_save > .4:
                self.c.save(row)
                last_save = time.monotonic()
        try:
            await self.c.readiness.prepare(row)
            self.c.save(row, status='running', phase='responding')
            history = history_for(row['messages'][:-2])
            row['historyLimited'] = len(history) < len(row['messages']) - 2
            result = await self.c.hermes.execute(row['id'], message['id'], row['coordinator'],
                self.c.root / 'projects' / row['projectId'] / 'workspace',
                row['messages'][-2]['content'], 'assistant', self.c.guidance(row['id']),
                history=history, host=self.host, on_text=delta)
            message.update(content=result['summary'], status='completed')
            self.c.save(row, status='completed', phase='ready')
        except asyncio.CancelledError:
            message['status'] = 'cancelled'
            self.c.save(row, status='cancelled', error='The reply was stopped. Commands already completed remain applied.')
        except Exception as failure:
            message['status'] = 'failed'
            self.c.save(row, status='blocked', error=str(failure)[:5000])
        finally:
            self.c.save(row)
