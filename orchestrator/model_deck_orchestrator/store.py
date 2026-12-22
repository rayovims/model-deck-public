"""Encrypted durable task records and an append-only, bounded activity stream."""
import json
import os
import sqlite3
import time
from pathlib import Path

from cryptography.fernet import Fernet


class Store:
    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = root / 'data.key'
        if not key.exists():
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(Fernet.generate_key())
        self.cipher = Fernet(key.read_bytes())
        self.db = sqlite3.connect(root / 'tasks.sqlite', check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS records (
            kind TEXT NOT NULL, id TEXT NOT NULL, value BLOB NOT NULL,
            PRIMARY KEY(kind,id));
          CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL,
            value BLOB NOT NULL);
          CREATE INDEX IF NOT EXISTS task_events ON events(task,id);
        ''')
        self.db.commit()
        os.chmod(root / 'tasks.sqlite', 0o600)

    def seal(self, value):
        return self.cipher.encrypt(json.dumps(value, ensure_ascii=False).encode())

    def unseal(self, value):
        return json.loads(self.cipher.decrypt(value))

    def get(self, kind, ident):
        row = self.db.execute('SELECT value FROM records WHERE kind=? AND id=?', (kind, ident)).fetchone()
        return self.unseal(row[0]) if row else None

    def all(self, kind):
        return [self.unseal(row[0]) for row in self.db.execute('SELECT value FROM records WHERE kind=?', (kind,))]

    def put(self, kind, value):
        with self.db:
            self.db.execute('INSERT INTO records VALUES (?,?,?) ON CONFLICT(kind,id) DO UPDATE SET value=excluded.value',
                            (kind, value['id'], self.seal(value)))

    def event(self, task, kind, message, step=''):
        value = {'at': time.time(), 'kind': kind, 'message': str(message)[:12000], 'step': step}
        with self.db:
            self.db.execute('INSERT INTO events(task,value) VALUES (?,?)', (task, self.seal(value)))
            self.db.execute('DELETE FROM events WHERE task=? AND id NOT IN (SELECT id FROM events WHERE task=? ORDER BY id DESC LIMIT 1000)', (task, task))

    def events(self, task):
        return [{'id': row[0], **self.unseal(row[1])} for row in self.db.execute(
            'SELECT id,value FROM events WHERE task=? ORDER BY id', (task,))]

    def recover(self):
        for row in self.all('tasks'):
            if row['status'] in ('queued', 'running', 'stopping'):
                row.update(status='interrupted', error='The task service restarted. Saved changes are available; retry starts a fresh attempt.', updatedAt=time.time())
                for step in row['steps']:
                    if step['status'] == 'running':
                        step['status'] = 'interrupted'
                for message in row.get('messages', []):
                    if message.get('status') == 'running':
                        message['status'] = 'interrupted'
                self.put('tasks', row)
                self.event(row['id'], 'interrupted', row['error'])
        for row in self.all('projects'):
            if row['status'] == 'importing':
                row.update(status='failed', error='Import was interrupted. Connect the project again.')
                self.put('projects', row)
