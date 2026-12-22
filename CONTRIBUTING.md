# Contributing

Run the checks for what you changed before opening a pull request.

Web client:

```sh
npm ci
npm test && npm run typecheck && npm run lint && npm run build
```

With `npm run dev -- --host localhost --port 4310` running, the browser
suites (`npm run test:browser`, `npm run test:tools`, `npm run test:mobile`
and `node tests/<name>.mjs`) use fixtures and never touch a real machine.

Server, from `server/`:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m unittest discover -s tests
```

Orchestrator, from `orchestrator/`:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m unittest discover -s tests -v
```

Commits get a one-line imperative subject in sentence case, such as “Keep
resident models across a server restart”, and a body only when the reason is
not obvious. Run `oxfmt` on the TypeScript files you change; do not reformat
files you did not otherwise touch.

Interface copy, design and the rules for requests and live measurements are in
[AGENTS.md](AGENTS.md); the visual system is in [DESIGN.md](DESIGN.md). Never
commit addresses, logins, keys or model paths from your own installation.

Report security problems privately as described in [SECURITY.md](SECURITY.md).
