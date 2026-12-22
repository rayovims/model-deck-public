# Create and ComfyUI

Model Deck's **Create** screen on web and iOS sends a simple prompt, optional
negative prompt, size and seed to ComfyUI on a registered GPU machine.
It shows the queue, generated images and silent MP4 videos. Jobs and prompts are encrypted in the
server database; images stay in ComfyUI's output directory and are served only
through the authenticated owner API. The screen shows the latest 200 jobs.
There is no public ComfyUI proxy or client-supplied shell command or URL.
Trusted server integrations can submit API graphs through the owner-only
`images/instances/<id>/submit` route; neither client exposes that route.

## Discovery and service controls

Opening Create probes `/system_stats` and `/queue` on ports 8188 and 8189 of the
registry's DGX Sparks and Windows PCs. It never scans a subnet. The head uses
loopback; other machines use their configured SSH host. An unreachable endpoint
is **not** proof that ComfyUI is absent or stopped. A stopped installation cannot
be identified from HTTP alone.

For nonstandard ports and start/stop controls, add a top-level `comfy` array to
`config.json`. Configured entries replace automatic candidates for that machine.
One entry represents one process/port, including when a machine has several GPUs.
Use the actual existing machine id; do not rename it. For example:

```json
{
  "comfy": [
    {
      "id": "image-service",
      "name": "ComfyUI port 8188",
      "machine": "head",
      "url": "http://127.0.0.1:8188",
      "start": ["systemctl", "--user", "start", "comfyui.service"],
      "stop": ["systemctl", "--user", "stop", "comfyui.service"]
    }
  ]
}
```

`start` and `stop` are trusted argv arrays run **on the head**. They must return
within 20 seconds. Use a service manager, not a foreground ComfyUI command. For
another Spark, an argv may invoke SSH with BatchMode, a connect timeout and a
fixed remote systemctl command. For Windows, use SSH with a fixed owner-managed
service or scheduled-task wrapper, following that host's actual shell quoting.
Do not infer a process to kill from a matching Python name. Model Deck does not
install services, change firewalls or guess arbitrary installation paths.

Verify each command with the owner before deploying. Keep installation-specific
addresses and paths in ignored config; never put them in client code. Keep
ComfyUI private, reachable only from the head and trusted existing local clients.
Follow AGENT-SETUP.md's drain checks before restarting the server to pick up
configuration. Never stop an instance or unload its models during a live test
without the owner's authorization.

## Built-in models

The picker lists supported installed models, not personal workflows. SD / SDXL
uses 20 Euler/normal steps, CFG 7 and one image. LTX 2 uses a single pass with
LTXVScheduler, Euler, CFG 3, a matching checkpoint and a Gemma 12B text encoder.
Its default is 768 × 512, 73 frames at 24 fps (about three seconds). The form
also offers about two or five seconds. Videos are silent: audio latents remain
part of the joint model's sampling, but audio is not encoded into the MP4.

Discovery recognizes common SDXL and LTX 2 filenames and checks the required
video nodes and encoder. For renamed checkpoints, an instance's optional `models`
array declares `{"checkpoint":"renamed.safetensors","family":"sd"}` or family
`ltx2`. A declaration does not convert architectures or download dependencies.
Unknown architectures are omitted instead of offered with an incompatible graph.
Legacy trusted `workflows` configuration remains readable by older clients, but
neither current client displays it or imports saved Studio workflows.

An optional starting image uses LTXVImgToVideoInplace. Clients resize/re-encode it;
the server verifies a still PNG/JPEG/WebP up to 1 MiB and 16 megapixels before
uploading under a random Model Deck filename. These inputs remain on the selected
ComfyUI installation and are included in its input storage reading. No image URL
or user-provided server filesystem path is fetched. Outputs are limited to
32 MiB per image or 256 MiB per video read and support authenticated byte ranges.

## Disk accounting

A configured instance may supply a `storage` argv, executed on the head with a
20-second timeout. `helpers/deck_comfy_storage.py` accepts trusted `Label=Path`
arguments, for example:

```json
"storage": ["python3", "/opt/model-deck/deck_comfy_storage.py",
            "ComfyUI models=/srv/comfy/models", "ComfyUI outputs=/srv/comfy/output",
            "ComfyUI inputs=/srv/comfy/input", "Studio outputs=/srv/studio/outputs"]
```

Use SSH for another machine. Configure a physical directory set on only one
instance when multiple GPU processes share it. Shared network storage likewise
belongs to one reporting entry. The helper reads file sizes, not file contents;
it deduplicates hard links and overlapping roots. It follows configured root
paths but excludes nested symlinks and Windows junctions. Add their external model folders explicitly
if they should be counted. Totals are logical file bytes, not filesystem allocated
blocks, and are separate from the fleet's device-wide free space.

Reads are cached for two minutes, work while ComfyUI is stopped, and appear in
Create and Machines. Inaccessible folders/timeouts produce partial or unavailable
readings, never an invented zero. The helper does not delete files. Model Deck
also keeps Comfy Studio's existing outputs and private job journal in Studio.

## Memory and admission

ComfyUI queue counts include work submitted outside Model Deck. Once discovered,
instances are polled by the server in the background;
configured instances are monitored without first opening Create. Machines and
the sidebar carry the detected activity and lane hold. A running or queued
ComfyUI job blocks model controls and new inference on its lane; other machines
keep serving. The Spark pair shares the existing head lane. A previously busy
instance that becomes unreachable keeps its lane held until a successful queue
read confirms it is idle. Image submission and service controls use the same
admission lock as model operations, releasing it during remote calls while
retaining a marker on the affected lane.

Existing resident language models are not automatically unloaded for image
generation. Use Library to unload them if ComfyUI needs more memory. ComfyUI
handles allocation and reports an execution failure if the recipe cannot fit.

On CUDA devices, `torch_vram_total` is the ComfyUI process's PyTorch reservation,
including cached allocations. `vram_free` is a device-wide reading that also
reflects other processes. CPU/MPS totals are not shown as PyTorch reservations.
These readings overlap: **never add them to machine memory usage**. System RAM,
GPU memory, Python overhead, other applications and filesystem cache are not
fully attributable from this API. A nonzero reservation with an empty queue is
normal. **Unload ComfyUI models** asks ComfyUI to unload and free its cache; it
does not stop the service, and the next probe verifies the observed result.

Start and stop require configured service commands. Stop and unload refuse when
the queue is busy or cannot be read. There is no automatic forced cancellation.
External clients can still submit directly to ComfyUI after a queue read; polling
cannot provide an exclusive lease over those clients. To make Model Deck the sole
scheduler for a client, that client must submit through Model Deck and its direct
submission path must be disabled or coordinated. The Comfy Studio adapter below
does this for configured backends; unrelated direct ComfyUI clients remain outside
that admission boundary.

## Comfy Studio adapter

`integrations/install-comfy-studio.py <studio-directory>` installs the adjacent
`comfy-studio-deck.cjs` adapter into the existing Studio server, preserving a backup
and refusing unexpected source layouts. Read the Studio's own agent guidance first.
Add `modelDeckInstance` to each managed backend in its private configuration, using
the corresponding Model Deck instance id. Supply `MODEL_DECK_URL` (including
`/bridge/model-deck`) and `MODEL_DECK_API_KEY` through its server service environment,
never its browser. Restart only when Studio's waiting, queued and running counts
are zero.

Mapped starts, stops, restarts, cache releases and prompt submissions go through
Model Deck. A missing key or admission refusal fails closed. Reads, uploads,
progress feeds and Studio's existing job-specific cancellation stay on ComfyUI;
Studio retains its own durable job journal. The adapter never retries a submission.
Unmapped backends preserve Studio's existing behavior. Run Studio's syntax and
`check-backends` checks after installation.

For portable Windows installations, `helpers/deck_comfy_windows.ps1` controls one
owner-created scheduled task and one port. It verifies the listener's executable
and exact port argument before stopping it, so a second GPU instance and unrelated
Python processes remain intact. Create each task from its actual installed launch
command, preserving GPU selection and database path; do not reuse a task that
controls several GPU instances.

## Reconnects and errors

Submission is persisted before the upstream call, with a client-selected prompt
UUID. A lost acknowledgement is **unknown**, not failed or automatically retried.
Modern ComfyUI versions honor that UUID and the queue/history reconciles the job
on reconnect. Older versions may generate their own UUID; if their reply is lost,
the job can remain unknown. Inspect the instance's queue before submitting again.
ComfyUI's own history/output retention determines whether an old result remains
available. A restart or history clearing is never reported as successful generation.

## Owner API

All paths below are relative to `/bridge/model-deck/` and require the existing
owner bearer key. The web app uses its own authenticated `/api/deck/` proxy.

| Method | Path                             | Purpose                                                                                                                    |
| ------ | -------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| GET    | `images`                         | Instance/model readings, recent jobs and aggregate storage                                                                 |
| POST   | `images/jobs`                    | Generate from `instance`, `model`, `prompt`, optional `negative`, `width`, `height`, `steps`, `seed`, `frames` and `image` |
| POST   | `images/instances/<id>/start`    | Start the configured service                                                                                               |
| POST   | `images/instances/<id>/stop`     | Stop an idle configured service                                                                                            |
| POST   | `images/instances/<id>/free`     | Ask an idle instance to release cached models                                                                              |
| GET    | `images/jobs/<id>/files/<index>` | Retrieve one verified job output                                                                                           |

Do not retry a POST automatically after a disconnect. Refresh `images` first.
Use the returned relative image paths rather than constructing filesystem paths.

## Verification

- `server/.venv/bin/python -m unittest discover -s server/tests -p test_comfy.py`
- `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`
- With a loopback preview on 4310: `node tests/images.mjs` (Chrome and phone WebKit)
- iOS: `scripts/test.sh --unit-only` and `scripts/test.sh --ui-only`

All suites use isolated fixtures, including image bytes. None contacts the fleet.
The API contract follows [ComfyUI server routes](https://github.com/Comfy-Org/ComfyUI/blob/master/server.py)
and its [memory reporting](https://github.com/Comfy-Org/ComfyUI/blob/master/comfy/model_management.py).

Built-in video nodes follow the public [ComfyUI LTX examples](https://github.com/Comfy-Org/workflow_templates/blob/main/templates/video_ltx2_3_t2v.json).
