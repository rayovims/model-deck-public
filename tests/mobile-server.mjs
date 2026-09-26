// Local iOS QA only. API requests terminate in fixtures and never reach a machine.
import http from 'node:http';
import { createDeckFixture } from './fixtures.mjs';
const fixture = createDeckFixture();
const viewports = [];
fixture.state.artifacts = [fixture.artifact()];
fixture.state.models.push({
  ...fixture.profile,
  id: 'deck-' + 'd'.repeat(16),
  name: 'Fixture Qwen3 0.6B · Personal profile with a long model name',
  managed: true,
  artifactId: fixture.artifact().id,
  capabilities: { ...fixture.profile.capabilities, contextMode: 'update' },
});
const server = http.createServer(async (req, res) => {
  if (req.url === '/__viewport' && req.method === 'POST') {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    viewports.push(JSON.parse(Buffer.concat(chunks).toString()));
    if (viewports.length > 100) viewports.shift();
    res.end('ok');
    return;
  }
  if (req.url.startsWith('/__fixture')) {
    const url = new URL(req.url, 'http://localhost:4311');
    for (const key of Object.keys(fixture.flags))
      if (url.searchParams.has(key))
        fixture.flags[key] = url.searchParams.get(key) === 'true';
    if (url.searchParams.has('complete'))
      for (const chat of fixture.chats.values()) fixture.done(chat);
    res.setHeader('Content-Type', 'application/json');
    res.end(
      JSON.stringify({
        state: fixture.state,
        chats: [...fixture.chats.values()],
        traces: fixture.traces,
        viewports,
      }),
    );
    return;
  }
  if (req.url.startsWith('/api/deck/')) {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const raw = Buffer.concat(chunks).toString();
    await fixture.route({
      request: () => ({
        url: () => 'http://localhost:4311' + req.url,
        method: () => req.method,
        postDataJSON: () => (raw ? JSON.parse(raw) : null),
      }),
      fulfill: ({ status, contentType, body }) => {
        res.writeHead(status, { 'Content-Type': contentType });
        res.end(body);
      },
    });
    return;
  }
  const proxy = http.request(
    {
      hostname: 'localhost',
      port: 4310,
      path: req.url,
      method: req.method,
      headers: { ...req.headers, host: 'localhost:4310' },
    },
    (response) => {
      if (response.headers['content-type']?.includes('text/html')) {
        const chunks = [];
        response.on('data', (chunk) => chunks.push(chunk));
        response.on('end', () => {
          const headers = { ...response.headers };
          delete headers['content-length'];
          res.writeHead(response.statusCode, headers);
          const probe = `<script>setInterval(()=>{const v=visualViewport; const bounds=s=>{const r=document.querySelector(s)?.getBoundingClientRect();return r?{x:r.x,y:r.y,width:r.width,height:r.height}:null};fetch('/__viewport',{method:'POST',body:JSON.stringify({at:Date.now(),innerHeight,innerWidth,scrollY,clientHeight:document.documentElement.clientHeight,viewport:{height:v.height,width:v.width,offsetTop:v.offsetTop,pageTop:v.pageTop,scale:v.scale},composer:bounds('.composer'),workspace:bounds('.workspace'),send:bounds('[aria-label="Send message"]')})})},1000)</script>`;
          res.end(
            Buffer.concat(chunks)
              .toString()
              .replace('</head>', probe + '</head>'),
          );
        });
        return;
      }
      res.writeHead(response.statusCode, response.headers);
      response.pipe(res);
    },
  );
  proxy.on('error', () => {
    res.writeHead(502);
    res.end('Preview is unavailable.');
  });
  req.pipe(proxy);
});
server.listen(4311, 'localhost', () =>
  console.log('iOS fixture preview: http://localhost:4311'),
);
