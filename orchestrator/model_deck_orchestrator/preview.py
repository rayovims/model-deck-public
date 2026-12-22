"""Controller-owned, loopback-only previews of immutable static task outputs."""
import asyncio
import functools
import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import unquote, urlsplit

from .workspace import TaskError, git, scoped_file


ASSETS = {'.html', '.css', '.js', '.mjs', '.json', '.png', '.jpg', '.jpeg',
          '.webp', '.gif', '.svg', '.ico', '.woff', '.woff2', '.wav', '.mp3', '.ogg'}


class LoopbackServer(ThreadingHTTPServer):
    def server_bind(self):
        # A local static preview does not need a blocking reverse DNS lookup.
        TCPServer.server_bind(self)
        self.server_name = 'localhost'
        self.server_port = self.server_address[1]


def preview_request(value):
    directory, port = value.get('directory'), value.get('port')
    if (not isinstance(directory, str) or not directory or len(directory) > 500
            or directory.startswith('/') or '\\' in directory
            or any(not part or part.startswith('.') for part in directory.split('/'))):
        raise TaskError('Choose a relative directory containing only the static website, such as public.')
    if type(port) is not int or not 1024 <= port <= 65535:
        raise TaskError('Choose a preview port from 1024 to 65535.')
    return {'directory': directory, 'port': port}


class Handler(BaseHTTPRequestHandler):
    def __init__(self, *args, assets, **kwargs):
        self.assets = assets
        super().__init__(*args, **kwargs)

    def log_message(self, *args):
        pass

    def do_GET(self):
        # Reject cross-origin DNS rebinding; no directory listings or disk reads.
        if self.headers.get('Host') not in (
                'localhost:' + str(self.server.server_port),
                '127.0.0.1:' + str(self.server.server_port)):
            self.send_error(403)
            return
        name = unquote(urlsplit(self.path).path).lstrip('/') or 'index.html'
        if name not in self.assets:
            self.send_error(404)
            return
        body = self.assets[name]
        self.send_response(200)
        self.send_header('Content-Type', mimetypes.guess_type(name)[0] or 'application/octet-stream')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    do_HEAD = do_GET


class Previews:
    def __init__(self, root):
        self.root = root
        self.servers = {}

    async def start(self, ident, workspace, request):
        request = preview_request(request)
        folder = scoped_file(workspace, request['directory'])
        if not folder.is_dir():
            raise TaskError('The requested preview directory was not created.')
        # Serve only committed web assets, never repository metadata or secrets.
        names = (await git(workspace, 'ls-files', '-z', '--', request['directory'])).split('\0')
        assets, size = {}, 0
        for name in filter(None, names):
            relative = Path(name).relative_to(request['directory'])
            if any(part.startswith('.') for part in relative.parts) or relative.suffix.lower() not in ASSETS:
                continue
            path = scoped_file(workspace, name)
            size += path.stat().st_size
            if size > 20 * 1024 * 1024 or len(assets) >= 300:
                raise TaskError('Keep preview assets under 20 MiB and 300 files.')
            assets[str(relative)] = path.read_bytes()
        if 'index.html' not in assets:
            raise TaskError('The preview requires a committed index.html in its directory.')
        snapshot = self.root / ident
        snapshot.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name, content in assets.items():
            path = snapshot / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        (snapshot / '.model-deck-assets.json').write_text(json.dumps(list(assets)))
        return self.serve(ident, assets, request)

    def serve(self, ident, assets, request):
        if ident in self.servers:
            return self.servers[ident][1]
        if len(self.servers) >= 8:
            raise TaskError('Eight previews are running. Stop an existing task preview before starting another.')
        handler = functools.partial(Handler, assets=assets)
        for port in range(request['port'], min(request['port'] + 20, 65536)):
            try:
                server = LoopbackServer(('127.0.0.1', port), handler)
            except OSError:
                continue
            info = {**request, 'port': port, 'url': f'http://127.0.0.1:{port}/',
                    'status': 'running', 'computer': 'orchestration host'}
            self.servers[ident] = (server, info)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return info
        raise TaskError('No preview port is available in the requested range. Choose another port.')

    def restore(self, ident, info):
        snapshot = self.root / ident
        manifest = snapshot / '.model-deck-assets.json'
        if not manifest.is_file():
            manifest = snapshot / '.ownlight-assets.json'
        names = json.loads(manifest.read_text())
        assets = {name: scoped_file(snapshot, name).read_bytes() for name in names}
        return self.serve(ident, assets, info)

    async def stop(self, ident):
        saved = self.servers.pop(ident, None)
        if saved:
            await asyncio.to_thread(saved[0].shutdown)
            saved[0].server_close()

    async def close(self):
        for ident in list(self.servers):
            await self.stop(ident)
