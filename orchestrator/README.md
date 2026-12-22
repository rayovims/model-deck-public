# Model Deck task orchestrator

See [the product and architecture guide](../ORCHESTRATION.md) for behavior and
current limits. The browser uses the owner-only Model Deck API; this service
listens only on the head's loopback interface and is reached through the
Model Deck server.

## Runtime layout

```text
~/model-deck/
  config.json
  service.env                 # mode 0600, ignored, never commit
  service/model_deck_orchestrator/
  service-venv/
  hermes-src/                  # independent pinned source, not ~/.hermes
  hermes-venv/                 # independent Python 3.11 environment
  state/tasks.sqlite
  state/data.key
  projects/<id>/repository/
  projects/<id>/workspace/     # assistant project default working directory
  workspaces/<task-id>/        # integration and worker worktrees, patches
  sessions/<session-id>/       # one HERMES_HOME per agent turn, removed at
                               # startup once 14 days old
```

The installed Hermes revision is
`fbf04ae079b7cfc14a96903bcfffeb02fc52813d`. Archive that revision from the
existing installation into a separate `hermes-src`, retaining its upstream
license, and write that commit to `hermes-src/.model-deck-revision`. Create an
independent Python 3.11 environment for its pinned dependencies; do not point
the orchestrator at a mutable personal gateway environment. The adapter currently uses
the Python API in `run_agent.AIAgent` and explicitly verifies its tool set.
Upgrades need an adapter smoke test before changing the pin.

Create a Python 3.12 service environment and install `requirements.lock`.
Copy `model_deck_orchestrator` into `~/model-deck/service`. The service's `config.json`
uses these fields (replace paths and model IDs with your installation):

```json
{
  "hermesSource": "/home/USER/model-deck/hermes-src",
  "hermesPython": "/home/USER/model-deck/hermes-venv/bin/python",
  "inferenceUrl": "http://127.0.0.1:9292/v1",
  "guardUrl": "http://127.0.0.1:9410",
  "productName": "Model Deck",
  "listen": { "host": "127.0.0.1", "port": 9460 },
  "hostCommandsEnabled": false,
  "hostMachine": "YOUR_MACHINE_ID",
  "hostName": "YOUR_MACHINE_LABEL",
  "maxOutputTokens": 32768,
  "sandboxImage": "node@sha256:8a34c4ab3ea2c5cd194f07e317b2a8f09461d3c8b05c4e34c8ccd56d56024c4d",
  "defaults": {
    "coordinator": "YOUR_COORDINATOR_MODEL_ID",
    "workers": ["YOUR_GPU_0_MODEL_ID", "YOUR_GPU_1_MODEL_ID"]
  }
}
```

`guardUrl` is the Model Deck server's owner API, its `server.api` address in
the server's `config.json`; the name predates the server. `productName` is the
name task messages and agent instructions use, `Model Deck` when omitted.
`listen` is where this service accepts the server's requests, `127.0.0.1` port
9460 when omitted. Keep it on loopback.

Enable `hostCommandsEnabled` only when the owner requests direct host access.
Set `hostMachine` from the server's machine configuration and `hostName` from that machine's
label. General assistant commands run under the service account, using the
project directory by default, with that account's filesystem and network
access. They can use absolute working directories elsewhere on the host.
The service environment's credentials are excluded from spawned shells, but
account-readable files remain accessible. This mode is not container isolation.

`maxOutputTokens` accepts 1,024 to 32,768, either as one value or a mapping of
`plan`, `worker`, `review` and `assistant` budgets. The default is 32,768.
Optional `requestOverrides` maps live model IDs to Hermes request overrides;
for a NInfer worker, `{"extra_body":{"enable_thinking":false}}` can keep
bounded coding steps focused on tool execution. This affects only task
requests, not the server's saved model defaults. Keep coordinator reasoning as
configured. Workers receive explicit write scopes and their patches are checked
before integration. Plans with overlapping independent scopes are rejected.

Static previews are controller-owned listeners on `127.0.0.1`, created only
after successful tests and review. Their immutable assets live in `previews/`
and are restored on restart. Include that directory in backups. An authenticated
`POST /orchestration/tasks/<id>/stop` stops a completed task's preview. These
listeners are local to the server; use an owner SSH forward to reach them on
another computer. They do not expose project directories or arbitrary commands.

For coding projects, pre-pull the sandbox image and verify the owner account
can start Docker containers. The controller uses the Docker daemon; coding commands never
receive its socket or host environment. Custom dependency images should be
prepared by the owner and pinned by digest before use.

In the ignored `service.env`, set `MODEL_DECK_ROOT` to the absolute orchestrator
directory and `MODEL_DECK_API_KEY` to the Model Deck server's `MODEL_DECK_API_KEY`.
The service refuses a `MODEL_DECK_ROOT` containing a comma, double quote or line
break, because Docker's bind-mount syntax cannot carry them. Do not copy any
personal Hermes credentials. Install `deploy/model-deck-orchestrator.service` as a
user systemd unit, reload user units and enable it. It starts after
`model-deck-server.service` and listens on `listen` (127.0.0.1:9460 by
default). Installing this unit does not modify or restart
`hermes-gateway.service`.

Controller commands run with a minimal environment whose `PATH` is
`/usr/local/bin:/usr/bin:/bin` plus the directories where the service found
`git` and `docker` when it started. If they live elsewhere, such as
`/opt/homebrew/bin` or `/snap/bin`, set `PATH` in `service.env` so the service
can find them.

The Model Deck server (`../server`) is the bridge this service calls at
`guardUrl` and the one that forwards the browser's `orchestration/*` requests
here; set its `orchestratorUrl` to this service's `listen` address,
`http://127.0.0.1:9460` by default.

## Verification and recovery

```sh
python -m unittest discover -s tests -v
```

`diagnostic/` is a synthetic two-function repository for an actual coordinator,
two-worker, test and review check. Register a committed isolated copy as a local
diagnostic project using the encrypted Store API during operator setup. It
uses no real project data or external dependencies. Validate the returned diff,
unchanged test expectations and overlapping worker execution independently.

Stop active tasks before updating the service. Back up `config.json`,
`service.env`, `state/`, `projects/` and `workspaces/` with owner-only access.
Never lose `state/data.key`; the database alone is insufficient for recovery.
After an unexpected restart, unfinished tasks and replies are marked
interrupted. Retrying a coding task starts from a fresh worktree, while previous
attempts remain available. An assistant conversation keeps its messages and
project files; a new message continues it.

`test_assistant.py` covers real temporary-file command execution, host access
checks, timeouts, conversation history, concurrent duplicate sends, cancellation
and restart recovery. For a live owner diagnostic, create an assistant project,
ask for its identity and a small explicitly named file write/read, then verify a
follow-up remembers the previous message. Use synthetic content only.

`test_readiness.py` uses a scoped HTTP server fixture to cover optional wake,
selected-machine routing, shared coding workers, model loading through the server,
duplicate sends, follow-up preferences, timeouts, failures, memory pressure and
cancellation. `readiness.py` uses only the existing `machines/<id>/wake` and
`models/load` controls, with no unload authorization. Its state lives in task
records; no server schema or new server endpoint is needed.

There is no automatic garbage collector yet. Stop the service before manual
archival of old task worktrees and use Git's worktree removal/prune commands
to preserve repository metadata. Do not remove a task still shown as active.
