# Assistant projects and coding teams

Tasks adds general assistant conversations and coding workflows to Model
Deck. Hermes runs the agent turns; the orchestrator in `orchestrator/` owns
projects, durable task state, scheduling, workspaces, tool access, tests and
the final change. Any personal Hermes installation the owner already runs
stays separate.

## Example installation

- The head runs the task service and independent Hermes processes. A large
  model on the Spark pair plans work and reviews the combined result.
- Each RTX 5090 in a dual-GPU PC runs a separate NInfer worker model.
  Independent coding steps use these model endpoints concurrently. Both
  instances can share the downloaded weight files but have their own GPU
  allocation and runtime.
- Project files and command containers stay on the head. The worker machines
  perform inference; they do not receive shell access to the host or
  repository.
- Team choices come from the fleet catalog, so the UI does not embed machine
  or model identities. `defaults` in the orchestrator's configuration names the
  default coordinator and workers.
- The General assistant project uses the coordinator model by default and,
  when host commands are enabled, executes requested commands directly on the
  head as the owner's login. Its files and conversation history persist
  between replies. Additional assistant projects need only a name, with no
  GitHub repository or test command.

Every inference request uses the server's LAN gateway and admission. There is no second direct route to the model servers. Loading,
unloading, downloads and machine management remain in the existing controls.
Load the selected team in Library before starting a task. Hermes requires tool
support and at least 65,536 context tokens in this integration.

Tasks and assistant follow-up messages offer **Wake sleeping computers if
needed**, unchecked by default. The saved choice belongs to the task or
conversation. A conversation with a model on the Spark pair does not depend on the PC;
only computers hosting selected models are considered. Coding teams consider the
coordinator and selected workers together and wake a shared computer once.

When enabled, the orchestrator uses the server's Wake-on-LAN control, waits for
confirmed connectivity and loads selected models on the awakened computers
only when needed. Already loaded models are preserved. Missing memory stops
preparation with an instruction to choose models in Library; it never approves
unloading automatically. Models already unloaded on awake computers still
need to be loaded in Library. Unknown offline machines and machines without
power controls require manual attention.

Wake and load progress stays with the saved task across browser reconnects.
Tasks retains verified model details while their computer is asleep, including
across service restarts. Once it wakes, the server's live catalog must confirm the
selected models again before any load or inference begins. Removed profiles on
awake computers are dropped from that cache.
Wake waits up to 150 seconds; each model can take up to 15 minutes to load.
Stop cancels the task's wait and prevents its agent from starting. A wake or
load already accepted by the server may finish independently; Stop does not
put the computer back to sleep or unload a model. Ready models on other
computers can answer while preparation is waiting.

## General assistant conversations

Choose an assistant project, select a loaded model and start a conversation.
Follow-up messages stay in that conversation. Hermes can identify its command
computer, inspect files, run installed tools and make requested changes through
two orchestrator tools: computer identity and terminal execution. The interface shows
the command computer separately from the model's inference machine, with
expandable command output and streamed replies.

Each project has a default working directory. Direct access is explicitly
enabled in the installation configuration: commands run as the owner on the
host with normal filesystem and network access, not inside a project container.
Service credentials are not inherited in the command environment; this does
not restrict access to files that the owner account can read. Changes apply
immediately. Stop terminates the current agent and command process group but
does not undo completed commands. A personal Hermes installation remains
independent, with its own configuration and sessions.

Conversations retain up to 50 turns. Each reply receives the most recent 20
messages within a 48,000-character history budget; older messages remain
visible and the UI indicates when history is shortened. Interrupted replies
retain their partial text and can be followed by a new message. Request IDs
prevent network retries from repeating an accepted message. Separate
conversations can run concurrently; host commands are serialized.

Host commands check for server recovery before execution. This is an owner
shell capability outside the server's admission, not a sandbox. All inference
continues through the server. The agent is instructed to avoid service or model
lifecycle changes; use Model Deck's fleet controls for those operations.

General conversations currently execute on the service's configured host.
Remote command computers and automatic delegation from general chat to worker
models are future extensions. Coding projects already use the team workflow
below.

## Coding workflow

1. Connect a public GitHub repository and supply its test command.
2. Describe a coding task and choose the coordinator and one to four workers.
3. The coordinator reads the project and submits up to six dependent steps,
   each with an explicit file or directory assignment. Unrelated starter
   exercises and pre-existing failures are outside the requested feature.
4. Independent steps run concurrently, each in a separate Git worktree.
   Concurrent assignments cannot overlap. File tools enforce each assignment;
   shell changes are checked before accepting a worker's patch.
5. The orchestrator applies worker patches to a dedicated task branch. Conflicts stop the
   task with its work retained for inspection.
6. A command container runs the project tests. The coordinator reads the actual
   combined diff and test evidence, then records a review verdict.
7. Failed tests or review findings receive one bounded correction pass and
   another test/review cycle. Only passing tests plus approval produce
   **Ready for review**. The owner can inspect and download the final patch.

Nothing pushes or merges changes upstream. Stop cancels agent processes and
command containers. Guidance is picked up at the next agent stage; guidance
received during review invalidates that verdict and triggers another review
before approval. Sequential steps rotate through the selected workers. Retry
creates a fresh attempt and carries forward guidance and the previous failure
and review findings. A restart marks unfinished tasks interrupted and preserves
their work. Completed tasks survive browser reconnects and service restarts.

Agent responses have a configurable output budget of 32,768 tokens by default.
Workers write small files or use bounded replacements instead of emitting a
whole application in one response. Exhausted continuations report a specific
failure and retain workspace changes. A successful sibling's patch is integrated
even when another worker fails; the task still remains blocked.

For a requested static website, the coordinator calls `model_deck_preview` with its
asset directory and preferred port. After tests and review succeed, the
controller snapshots committed web assets and serves them on its own loopback
interface. It verifies HTTP 200 before completing the task. Occupied ports fall
back through the next 19 ports, and the task summary records the selected URL.
Previews survive individual command calls and are restored after service restarts.
The authenticated task Stop operation also stops a completed task's preview.
Only static assets are served, with no directory listing, symlinks or hidden
files. The service allows eight concurrent previews, each at most 20 MiB.
Localhost refers to the orchestration computer; another computer needs a port
forward. This does not provide a persistent general shell or application backend.

## Boundaries and first-release limits

The browser and server retain their owner checks. A separate loopback service
on port 9460 accepts only the server's bearer key. The bridge exposes an
explicit allowlist of task operations; no general process or file API is added.

Hermes receives only the orchestrator's tools. For coding projects, planning and review can read files but cannot
edit or execute commands. Workers can read and edit their worktree and execute
commands in a pinned Docker image. Commands have no network or GPU access,
run as the owner UID with no Linux capabilities, and have CPU, memory, process,
time and output limits. Git metadata is mounted read-only. Host files,
credentials and the Docker socket are not mounted into agent containers.

The initial command image has Node 22, Python 3.11 and Git. Network-dependent
dependency installation is not available: use a prepared dependency image or
a project whose checks can run with the installed tools. The UI imports public
GitHub repositories only; authenticated private-repository enrollment and
managed dependency preparation need a separate follow-up. No credentials are
accepted in repository URLs. Imports use committed source without submodules.

Task records and activity are encrypted in a separate local SQLite store.
Git worktrees, patches and isolated Hermes session files are owner-protected
local files, not encrypted application records. Back up the complete
orchestrator directory (`~/model-deck/` by default), including its encryption key,
to preserve recoverability.

One coding task runs at a time, with up to four distinct workers inside it and
eight queued tasks. Agent stages have turn and time limits; a failed stage is
visible rather than retried indefinitely. Plans follow declared dependencies;
the orchestrator does not try to resolve conflicting patches automatically. This is a
bounded coding workflow, alongside general conversations on the configured
command host. Private-repository enrollment and distributed command execution
are not implemented.

## Code and deployment

- `components/tasks.tsx`, `components/assistant-conversation.tsx` and
  `lib/task-types.ts`: owner task and conversation UI and contracts.
- `orchestrator/model_deck_orchestrator`: independent service, encrypted store,
  workspaces, scheduler and the Hermes adapter.
- `server/model_deck_server/orchestration.py`: the server's narrow
  authenticated bridge to the service.
- [Orchestrator setup](orchestrator/README.md): runtime pins and service setup.

The adapter isolates the Hermes dependency so other agent engines can later
implement the same task contracts. Keeping machine and model discovery in the
server and task scheduling in this service also permits future machine
adapters without changing the coding UI.
