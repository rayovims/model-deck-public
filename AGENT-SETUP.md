# Installing Model Deck on your own hardware

This is a procedure for an AI coding agent, or a careful person, to install
Model Deck on machines the owner controls. Work through it in order. Each step
says what to run, where, and what a good result looks like. Where the code has
not been exercised on a setup, this document says so; do not paper over those
gaps, tell the owner.

Addresses below are documentation addresses (`192.0.2.x`), the login is
`owner`, and hostnames end in `example.com`. Replace them with the owner’s real
values; never commit real values to the repository.

## Safety rules for the agent

Read these before running anything.

- Never print, echo, log or paste a key. `MODEL_DECK_API_KEY`,
  `MODEL_DECK_DATA_KEY`, Hugging Face tokens and SSH private keys stay in files
  with mode 0600. The commands in this document read keys from those files
  without showing them. If you must confirm a key is set, print its length.
- Ask before you sleep, wake, load or unload a model on any machine, and before
  you delete a model copy, a download, a state directory or anything under a
  models folder. Say exactly which machine and which model or path.
- Do not run long or heavy inference on a fleet someone is using. Verification
  uses the smallest request that proves the path works (`max_tokens` of 8 or
  so), with a prompt that says it is a setup check. Never benchmark unless the
  owner asks.
- Drain before restarting the server: check that nothing is running or queued
  (see “Restarting safely”), then restart. A restart drops requests in flight,
  and with `residentModels` set to `false` it unloads every model.
- Never open llama-swap, a runtime port or the owner API to the LAN or the
  internet directly. The LAN gateway (port 9292) and the TLS proxy in front of
  the owner API are the only ways in.
- Do not change BIOS, firmware, network adapter or power settings on the
  owner’s machines without asking. Changing an adapter setting on Windows
  restarts the adapter and drops your SSH session.
- Keep `MODEL_DECK_DATA_KEY` backed up somewhere the owner chooses. Losing it
  makes stored chats, request details and saved tokens unreadable.

## 1. Ask the owner first

**Stop here if there is no Linux machine.** A Mac or a Windows PC can join a
fleet, but neither can be the head, so Model Deck cannot run on one alone. For a
single Mac or Windows PC, tell the owner to use Ollama or LM Studio instead;
Ownlight connects to both directly.

Collect this inventory before touching anything. Write it down in the
conversation, not in the repository.

| Question                                                                                                                          | Why it matters                                                                             |
| --------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Which machines, and what is each (DGX Spark, Linux PC with an NVIDIA card, Mac Studio, Windows PC)? | Model Deck knows four kinds: `dgx-spark`, `linux-pc`, `mac-studio`, `windows-pc`. |
| Which one runs the server (the head)? | The head must be Linux with systemd: a `dgx-spark`, or a `linux-pc` with an NVIDIA card. |
| OS version, CPU, total memory, GPUs and GPU memory for each                                                                       | Memory budgets in the configuration, which runtimes are possible.                          |
| Which runtimes they want: llama.cpp, vLLM, MLX, NInfer, Ollama                                                                    | Decides what to install on each machine.                                                   |
| LAN address of each machine, the LAN’s broadcast address, and whether addresses are reserved in the router                        | Every machine is reached by a fixed address. Wake-on-LAN needs the broadcast address.      |
| The login on each machine that Model Deck will use, and whether you may add an SSH key to it                                        | The head reaches every other machine over SSH with a key and no password prompt.           |
| For a Windows PC: should Model Deck put it to sleep and wake it? The network adapter’s MAC address.                                 | Adds `power` to that machine’s entry.                                                      |
| Where models should live on each machine, and free disk there                                                                     | `models` folders; each download reserves 8 GiB of free space.                              |
| Which clients: the Ownlight desktop app, web (hosted or local only), iPhone app, or only the OpenAI-compatible LAN endpoint       | Decides whether the owner API must be reachable over HTTPS from outside the LAN.           |
| Remote access: a domain they control, and their preferred way in (reverse proxy with a certificate, Cloudflare Tunnel, Tailscale) | The iPhone app and a hosted web client need an HTTPS address for the owner API.            |
| Do they want Tasks (the orchestrator)? Is Docker available on the head?                                                           | Optional section 8.                                                                        |
| Is anyone using these machines right now?                                                                                         | Safety rules above.                                                                        |

A worked example used throughout this document, described generically:

| Machine                     | Kind         | Role         | Address    | Notes                                                                               |
| --------------------------- | ------------ | ------------ | ---------- | ----------------------------------------------------------------------------------- |
| DGX Spark 1                 | `dgx-spark`  | `head`       | 192.0.2.10 | Runs the server, llama-swap, llama.cpp, vLLM in Docker.                             |
| DGX Spark 2                 | `dgx-spark`  | `partner`    | 192.0.2.12 | Joins Spark 1 for two-node models.                                                  |
| Mac Studio M3 Ultra, 256 GB | `mac-studio` | `standalone` | 192.0.2.21 | MLX and llama.cpp under its own llama-swap.                                         |
| Windows PC, two RTX 5090    | `windows-pc` | `standalone` | 192.0.2.30 | llama.cpp (CUDA) and NInfer in WSL under its own llama-swap; sleep and Wake-on-LAN. |

A fleet can be smaller. Only the head is required; the partner and standalone
machines are optional.

### What has and has not been tested

- The head has run every day on a DGX Spark. A `linux-pc` head sizes models by
  the graphics memory `nvidia-smi` reports, added up over every card, instead of
  system memory. That accounting has tests but little real use, so start with a
  model well under the card's size and tell the owner so.
- A partner must be a DGX Spark. Model Deck does not ship the launchers
  that split one model across two Sparks; those are owner-supplied scripts
  named in the catalog (section 7).
- Standalone machines have been run as one Mac Studio M3 Ultra and one Windows
  PC with two RTX 5090s. Other Macs and other NVIDIA PCs should work within the
  limits noted in their sections, but have not been tried.
- NInfer only accepts GPUs whose name contains “5090”.

## 2. How the pieces connect

```
 web client (Docker) ─┐
 iPhone app ──────────┴─ HTTPS ─> TLS proxy or tunnel ─> head 127.0.0.1:9410
                                                                    /bridge/model-deck/*  (bearer key)
 OpenCode and other LAN clients ─── HTTP ──────────────────────────> head 0.0.0.0:9292
                                                                    OpenAI-compatible gateway (no key)
 head
   model-deck-server  ── loopback ──> llama-swap 127.0.0.1:9293 ──> llama-server, vLLM containers
                      ── loopback ──> Ollama 127.0.0.1:11435 (optional)
                      ── SSH ───────> partner Spark, Mac Studio, Windows PC (helper scripts)
                      ── HTTP ──────> each standalone machine’s llama-swap on port 9293
   model-deck-orchestrator 127.0.0.1:9460 (optional)
```

Every inference request, from any client, goes through the head’s server,
which admits, queues and records it before forwarding it. One load runs at a
time across the fleet; a load holds only its own machine.

## 3. Prerequisites by role

Head (Linux with systemd, the service runs as the owner’s login, not root):

- Python 3.11 or newer with `venv`, `git`, `curl`, `ssh`, `scp`, a C++ compiler,
  `cmake` and `zstd`. On Ubuntu or DGX OS:
  `sudo apt install python3-venv git curl openssh-client build-essential cmake zstd`.
- The CUDA toolkit, to build llama.cpp (`nvcc --version`). A DGX Spark has it.
- NVIDIA driver with `nvidia-smi` on the path (telemetry reads it).
- llama.cpp built with CUDA, `llama-server` at `~/llama.cpp/build/bin/llama-server`
  (or set `llamaServer`).
- llama-swap at `~/llama-swap/llama-swap`. The server calls it with
  `-config`, `-config-dir`, `-listen` and `-validate` and reloads it with
  SIGHUP. Releases v255 and v285 are known to work; 4.5 installs v285.
- For vLLM: Docker at `/usr/bin/docker` (the path is fixed in the code), the
  NVIDIA Container Toolkit, the login in the `docker` group, and a vLLM image
  that supports the GPU.
- Outbound HTTPS to `huggingface.co` (downloads run on the machine that stores
  the copy).
- Optional: Ollama as a system service.

Partner Spark: `python3` on the path, `ssh` access from the head, outbound
HTTPS to `huggingface.co`, disk under `~/models/model-deck`.

Mac Studio: Remote Login (SSH) on, a Python environment with `mlx-vlm`, a
llama.cpp `llama-server` at `<home>/llama.cpp/llama-server`, llama-swap at
`~/llama-swap/llama-swap`, a logged-in user session for the LaunchAgent.

Windows PC: OpenSSH Server, Python 3.12 (standard library only), NVIDIA driver
with `nvidia-smi`, a CUDA build of llama.cpp in `<home>/llama.cpp`, llama-swap
in `<home>/llama-swap`, and for NInfer, WSL 2 with an NVIDIA CUDA-capable
driver.

Ownlight desktop app: an OpenSSH client (`ssh` on the path) on the computer
that runs the app, and a key-based login from that computer to the head with no
password prompt. Web client: Node 22.13 or newer. iPhone app: a Mac with Xcode
26.4 and XcodeGen, and an Apple developer team.

## 4. Install the server on the head

Run these on the head as the owner’s login.

### 4.1 Code and Python environment

```sh
mkdir -p ~/src
git clone https://github.com/rayovims/model-deck-public ~/src/model-deck
cd ~/src/model-deck/server
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock
.venv/bin/python -m unittest discover -s tests
```

The tests reach no network and no other machine. All should pass before you go
on. The systemd units expect the checkout at `~/src/model-deck`; if it lives
elsewhere, edit the paths in the units in 4.5.

### 4.2 Folders

```sh
mkdir -p ~/.config/model-deck ~/models/model-deck ~/model-deck/profiles ~/llama-swap
install -d -m 700 ~/model-deck/state
```

### 4.3 Configuration and catalog

```sh
cp ~/src/model-deck/server/config.example.json ~/.config/model-deck/config.json
printf '{\n  "models": {},\n  "recipes": {},\n  "ninferArtifacts": {}\n}\n' > ~/.config/model-deck/catalog.json
chmod 600 ~/.config/model-deck/config.json
```

The example is a complete one-machine configuration. Edit `config.json`:

- `server.stateDir`: the absolute path of `~/model-deck/state`.
- `server.publicApiBase`: `http://<head LAN address>:9292/v1`, for example
  `http://192.0.2.10:9292/v1`. It is what clients on the LAN are given.
- The head's `kind`: `dgx-spark` or `linux-pc`. Its `name` is the full name the
  machine list shows and `label` the short one used everywhere else. Its `id`
  stays `head`.

Leave `memory` out. The defaults come from the machine: a DGX Spark's unified
memory, or a PC's graphics memory. Paths default to the folders in 4.2, 4.5 and
4.6. Ids never change once a profile, copy or download uses them.

`config.fleet.example.json` shows everything else: a partner Spark, a Mac, a
Windows PC, Ollama (4.7), vLLM (4.6), the orchestrator (section 8) and Duet
Studio. Copy a block from it only when that part is installed; a `studio` entry
without its PC, for one, stops the server.

Check the file before starting anything. This loads it with the server’s own
validator and prints the machine ids, or the exact field that is wrong:

```sh
cd ~/src/model-deck/server
.venv/bin/python -c 'import sys; from pathlib import Path; from model_deck_server import config; l = config.load(sys.argv[1], Path.home()); print([m["id"] for m in l.fleet.machines])' ~/.config/model-deck/config.json
```

Expected: `['head']`.

### 4.4 Secrets

Generate both keys straight into the environment file so they never appear on
screen:

```sh
cd ~/src/model-deck/server
install -m 600 /dev/null ~/.config/model-deck/server.env
{
  key=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))')
  printf 'MODEL_DECK_API_KEY=%s\nOWNLIGHT_API_KEY=%s\n' "$key" "$key"
  printf 'MODEL_DECK_DATA_KEY=%s\n' "$(.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
  printf 'MODEL_DECK_ALERT_TOKEN=\n'
} > ~/.config/model-deck/server.env
unset key
install -d -m 700 ~/.config/ownlight
ln -s ~/.config/model-deck/server.env ~/.config/ownlight/server.env
awk -F= '/^MODEL_DECK_API_KEY=/{print "API key length:", length($2)}' ~/.config/model-deck/server.env
```

`OWNLIGHT_API_KEY` and the link are for the Ownlight desktop app, which reads the key over SSH from
`~/.config/ownlight/server.env` under the name `OWNLIGHT_API_KEY`. Both names
must hold the same value; the server refuses to start if they differ.

The server refuses to start with an API key shorter than 32 characters; the
command above makes one of 64. `MODEL_DECK_ALERT_TOKEN` is the bearer token for
`alertUrl` and may stay empty. Tell the owner to back up `server.env` now.

The web client’s `MODEL_DECK_BRIDGE_KEY`, the iPhone app’s owner key and the
orchestrator’s `MODEL_DECK_API_KEY` all hold the same value as `MODEL_DECK_API_KEY`.

### 4.5 llama-swap on the head

```sh
arch=$(dpkg --print-architecture)   # arm64 on a DGX Spark, amd64 on a PC
curl -fL https://github.com/mostlygeek/llama-swap/releases/download/v285/llama-swap_285_linux_$arch.tar.gz | tar -xz -C ~/llama-swap llama-swap
~/llama-swap/llama-swap -h 2>&1 | grep -- -config-dir
cp ~/src/model-deck/server/deploy/mac/llama-swap.yaml ~/llama-swap/config.yaml
mkdir -p ~/.config/systemd/user/llama-swap.service.d
cat > ~/.config/systemd/user/llama-swap.service <<'EOF'
[Unit]
Description=llama-swap

[Service]
ExecStart=%h/llama-swap/llama-swap -config %h/llama-swap/config.yaml
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
cp ~/src/model-deck/server/deploy/llama-swap.service.d/model-deck.conf ~/.config/systemd/user/llama-swap.service.d/
```

The drop-in replaces `ExecStart` so llama-swap listens on `127.0.0.1:9293` only
and reads Model Deck’s profile folder. The base `config.yaml` has no models;
Model Deck writes one profile file per model into `~/model-deck/profiles`.
Models you configure by hand go in `config.yaml` and need a catalog entry
(section 7). If the owner already has a llama-swap user unit, keep it and add
only the drop-in; the unit name must match `llamaSwap.unit`.

### 4.6 Runtimes on the head

llama.cpp, built with CUDA:

```sh
git clone https://github.com/ggml-org/llama.cpp ~/llama.cpp
cmake -S ~/llama.cpp -B ~/llama.cpp/build -DGGML_CUDA=ON
cmake --build ~/llama.cpp/build --config Release -j
~/llama.cpp/build/bin/llama-server --version
```

vLLM (optional): pull an image that supports the head’s GPU, then pin it by
digest in `vllmImage`:

```sh
docker pull <vllm image>:<tag>
docker image inspect --format '{{index .RepoDigests 0}}' <vllm image>:<tag>
```

Put the printed `name@sha256:...` in the head’s `vllmImage`. With `null`, Model
Deck offers no vLLM profiles. vLLM profiles run the container with
`--gpus all --network host` and keep compile caches in Docker volumes named
`model-deck-vllm-*`.

### 4.7 Ollama on the head (optional)

If the head runs Ollama as the usual system service, move it to loopback and
let the server front it:

```sh
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo cp ~/src/model-deck/server/deploy/ollama.service.d/model-deck.conf /etc/systemd/system/ollama.service.d/
sudo systemctl daemon-reload && sudo systemctl restart ollama
```

Then set the head’s `"ollamaUrl": "http://127.0.0.1:11435"` and
`server.ollamaGateway` to `{"host": "0.0.0.0", "port": 11434}`. Ask first:
this changes where the owner’s existing Ollama clients connect (the port stays
11434, now through Model Deck). llama-swap loads unload Ollama’s models first,
and the other way round, because they share the head’s memory.

### 4.8 systemd units

```sh
cp ~/src/model-deck/server/deploy/model-deck-server.service \
   ~/src/model-deck/server/deploy/model-deck-recover.service \
   ~/src/model-deck/server/deploy/model-deck-recover.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now llama-swap.service
systemctl --user enable --now model-deck-server.service
systemctl --user enable --now model-deck-recover.timer
sudo loginctl enable-linger "$USER"
```

`enable-linger` keeps user units running after logout and starts them at boot.
`model-deck-recover.timer` runs every minute; after the head reboots it reloads
the models the fleet was serving and, in the first hour, sends Wake-on-LAN to
machines with power control that were serving models before. It does nothing
unless the head’s boot id changed. Tell the owner about that behaviour.

```sh
systemctl --user status model-deck-server.service --no-pager
journalctl --user -u model-deck-server.service -n 50 --no-pager
```

Expected: `active (running)` and a log without tracebacks. A configuration
mistake stops the process with `model-deck: <the field and what is wrong>`.

Run the head checks in section 11 now, before adding more machines.

## 5. SSH from the head

The server runs `ssh -oBatchMode=yes` as the service login. BatchMode never
asks for a password or a host key, so both must already be settled.

```sh
test -f ~/.ssh/id_ed25519 || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519 -C model-deck-head
cat ~/.ssh/id_ed25519.pub
```

Give the public key to each machine as its section says. Then, once per
machine, connect interactively to accept its host key after the owner confirms
the fingerprint, and check BatchMode works:

```sh
ssh owner@192.0.2.12 true
ssh -oBatchMode=yes owner@192.0.2.12 true && echo ok
```

## 6. Add each machine

Add one machine at a time: prepare it, check its helper by hand from the head,
add its entry to `config.json`, validate the file (4.3), drain and restart the
server (section 10), then run its checks in section 11. The server reads the
machine list only when it starts.

The web client’s Machines, Add a machine dialog produces a checked entry for a
Mac Studio or a Windows PC that you can paste into `machines`.

### 6.1 Second DGX Spark (partner)

On the partner:

```sh
mkdir -p ~/model-deck ~/models/model-deck
# append the head's public key to ~/.ssh/authorized_keys
```

From the head:

```sh
scp ~/src/model-deck/server/helpers/deck_transfer.py owner@192.0.2.12:model-deck/
ssh -oBatchMode=yes owner@192.0.2.12 python3 model-deck/deck_transfer.py --help
```

Expected: an argparse usage message. Configuration:

```json
{
  "id": "worker",
  "name": "DGX Spark 2",
  "label": "Spark 2",
  "kind": "dgx-spark",
  "role": "partner",
  "ssh": "owner@192.0.2.12"
}
```

and the group, which is required once a partner exists:

```json
"groups": [{"id": "spark-pair", "name": "DGX Spark pair", "label": "Spark pair", "members": ["head", "worker"]}]
```

A partner takes only `ssh`. It has no llama-swap of its own: it runs the
head’s two-node launchers, downloads copies into `~/models/model-deck`
(“Both Sparks” in Discover), and reports memory and GPU readings over SSH.
Connecting the two Sparks for a two-node runtime (their direct network link,
container images, the launcher itself) is outside Model Deck; follow the
runtime’s own two-Spark instructions and register the result as in section 7.

A third or fourth Spark is another `partner` entry, prepared the same way and
left out of `groups`, which holds exactly the head and one partner.

### 6.2 Mac Studio

On the Mac, signed in as the login Model Deck will use:

1. System Settings, General, Sharing: turn on Remote Login for that user. Add
   the head’s public key to `~/.ssh/authorized_keys`.
2. A Python environment with MLX. `/usr/bin/python3` may be blocked behind the
   Xcode licence, so use a separate one:

   ```sh
   python3 -m venv ~/mlx-env
   ~/mlx-env/bin/pip install mlx-vlm
   ```

3. llama.cpp for GGUF profiles. Model Deck launches exactly
   `<home>/llama.cpp/llama-server`, not `build/bin`, and passes `--fit on`, so
   use a recent build:

   ```sh
   git clone https://github.com/ggml-org/llama.cpp ~/llama.cpp
   cmake -S ~/llama.cpp -B ~/llama.cpp/build && cmake --build ~/llama.cpp/build --config Release -j
   ln -sf ~/llama.cpp/build/bin/llama-server ~/llama.cpp/llama-server
   ```

4. llama-swap: put the darwin arm64 release at `~/llama-swap/llama-swap` and
   create the folders:

   ```sh
   mkdir -p ~/model-deck/profiles ~/models/model-deck ~/Library/LaunchAgents
   ```

From the head, copy the helpers and the llama-swap files:

```sh
cd ~/src/model-deck/server
scp helpers/deck_mac.py helpers/mac_memory.py helpers/mac_gpu.py helpers/deck_transfer.py owner@192.0.2.21:model-deck/
scp deploy/mac/llama-swap.yaml owner@192.0.2.21:llama-swap/config.yaml
scp deploy/mac/dev.model-deck.llama-swap.plist owner@192.0.2.21:Library/LaunchAgents/
```

On the Mac, replace `/Users/owner` in
`~/Library/LaunchAgents/dev.model-deck.llama-swap.plist` with the real home
folder, then load it into the logged-in user’s session:

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/dev.model-deck.llama-swap.plist
curl -s http://127.0.0.1:9293/v1/models
```

Expected: a JSON model list, empty for now. The agent listens on
`0.0.0.0:9293` because the head reaches it over the LAN. Keep the label
`dev.model-deck.llama-swap`: the helper reloads llama-swap with
`launchctl kill SIGHUP gui/<uid>/dev.model-deck.llama-swap`, which only works
while that user is logged in at the Mac. If the Mac restarts to the login
window, profile changes fail until someone signs in; automatic login is the
owner’s call. Model Deck cannot wake a Mac, so set it not to sleep.

Allow only the head to reach port 9293 if the owner uses the macOS firewall or
a network firewall; llama-swap has no key.

Check the helper from the head:

```sh
ssh -oBatchMode=yes owner@192.0.2.21 /Users/owner/mlx-env/bin/python3 model-deck/deck_mac.py telemetry
```

Expected: one line of JSON with the Mac’s memory and its GPU’s power, use and
temperature. Configuration:

```json
{
  "id": "mac-studio",
  "name": "Mac Studio M3 Ultra",
  "label": "M3 Ultra",
  "kind": "mac-studio",
  "role": "standalone",
  "ssh": "owner@192.0.2.21",
  "swapUrl": "http://192.0.2.21:9293",
  "python": "/Users/owner/mlx-env/bin/python3",
  "home": "/Users/owner",
  "memory": { "budgetGiB": 240 }
}
```

- `home` must be the login’s real home folder. The helper and the transfer
  worker keep models in `~/models/model-deck`; do not set `models` to anything
  else on a Mac.
- `memory.budgetGiB` caps a profile’s memory estimate. 240 is the default and
  suits a 256 GB Mac; lower it for a smaller one (for example about 110 on a
  128 GB Mac). This figure is a suggestion, not a tested value.
- Paths may contain letters, digits, `.`, `_`, `+`, `-` and `/`, no spaces.

MLX profiles launch `mlx_vlm.server` from the `python` above; GGUF copies on the
Mac can get llama.cpp profiles.

#### Native mlx-serve (optional)

For [mlx-serve v26.9.6](https://github.com/ddalcu/mlx-serve/releases/tag/v26.9.6),
use macOS 26.2 or newer on Apple Silicon. Download that release's
`mlx-serve-bin-macos-arm64.tar.gz`, check its SHA-256 against the release asset's
digest, and extract it into a versioned runtime folder on the Mac. Keep the
binary beside its bundled `lib` directory. Run `mlx-serve --version` before
changing a profile.

Add `mlxServe` to the Mac's machine entry in `config.json`:

```json
"mlxServe": {
  "binary": "/Users/owner/model-deck/runtimes/mlx-serve/v26.9.6/mlx-serve-macos-arm64/mlx-serve",
  "mtp": true
}
```

`mtp` enables native speculative decoding when the checkpoint has a compatible
draft head. Use false when it does not. Leave `python` pointing at the existing
Python environment for telemetry, metadata and transfers. Model Deck starts one
runtime per model on loopback, under llama-swap, and reads its Prometheus
metrics. It passes the profile's context and parallel request limits to the
runtime; it does not start the mlx-serve app or enable LAN sharing.

Existing profiles keep `mlx_vlm.server`. Native profiles save
`"mlxRuntime": "mlx-serve"`; changing their context or parallelism preserves
that choice. The configure API accepts that field for other compatible MLX
snapshots, too. A native Qwen3.8 Flash Next pack needs its separate
`ngram_table.bin`, folded normalization weights and MTP head: an ordinary
mlx-vlm conversion is not interchangeable. Discover includes the n-gram table
in the verified snapshot and automatically selects mlx-serve for these packs.

Validate the configuration, drain and restart the server as in section 10.
Download the mlx-serve checkpoint through Discover. With the owner's agreement
to unload the Mac's models, create its profile in Library, then load it and run
the small setup check in section 11. Keep existing model copies and profiles
for rollback. Never switch a native-only checkpoint to mlx-vlm.

### 6.3 Windows PC with NVIDIA GPUs

Use an administrator account on the PC. Everything below runs in an elevated
PowerShell unless it says otherwise.

OpenSSH Server:

```powershell
Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
Set-Service sshd -StartupType Automatic
Start-Service sshd
```

For an administrator account, Windows reads keys from
`C:\ProgramData\ssh\administrators_authorized_keys`, not the user’s own
`authorized_keys`, and ignores the file unless only Administrators and SYSTEM
can access it:

```powershell
Add-Content -Path C:\ProgramData\ssh\administrators_authorized_keys -Value '<the head public key line>'
icacls C:\ProgramData\ssh\administrators_authorized_keys /inheritance:r /grant "Administrators:F" /grant "SYSTEM:F"
```

The existing Windows PC uses PowerShell as the OpenSSH default shell. The
helper commands also look valid under `cmd.exe`, but that has not been tried.

Software, all under the login’s home, written below as `C:/Users/owner`:

- Python 3.12 from python.org, installed for the user. Note the full path of
  `python.exe`, such as
  `C:/Users/owner/AppData/Local/Programs/Python/Python312/python.exe`.
- A CUDA build of llama.cpp unpacked into `C:/Users/owner/llama.cpp`, with
  `llama-server.exe` and the CUDA runtime DLLs in that folder. It must be
  recent enough to accept `--fit on`.
- llama-swap for Windows at `C:/Users/owner/llama-swap/llama-swap.exe`, with
  `config.yaml` beside it copied from `server/deploy/mac/llama-swap.yaml`.
- Folders `C:/Users/owner/model-deck/profiles` and the models folder. A PC can
  keep models on another drive, such as `D:/model-deck/models`.

llama-swap must start when the owner logs on and reread its configuration when
the helper touches it. One way, from the owner’s own (not elevated) session:

```powershell
$swap = "$HOME\llama-swap\llama-swap.exe"
$args = "-config $HOME\llama-swap\config.yaml -config-dir $HOME\model-deck\profiles -listen 0.0.0.0:9293 -watch-config"
Register-ScheduledTask -TaskName "llama-swap" -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) `
  -Action (New-ScheduledTaskAction -Execute $swap -Argument $args) -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0)
Start-ScheduledTask -TaskName "llama-swap"
```

`-watch-config` is required: the helper reloads llama-swap by updating the
modification time of `config.yaml`. The scheduled-task form above is one
option and has not been tested as written; the owner’s PC starts llama-swap at
logon with the same arguments.

Allow the head, and only the head, through the Windows firewall:

```powershell
New-NetFirewallRule -DisplayName "llama-swap from Model Deck head" -Direction Inbound -Protocol TCP -LocalPort 9293 -RemoteAddress 192.0.2.10 -Action Allow
```

From the head, copy the helpers (create `C:/Users/owner/model-deck` first) and
check one:

```sh
cd ~/src/model-deck/server
scp helpers/deck_pc.py helpers/deck_transfer.py owner@192.0.2.30:C:/Users/owner/model-deck/
ssh -oBatchMode=yes owner@192.0.2.30 C:/Users/owner/AppData/Local/Programs/Python/Python312/python.exe \
  C:/Users/owner/model-deck/deck_pc.py --models D:/model-deck/models telemetry
curl -s http://192.0.2.30:9293/v1/models
```

Expected: JSON with `"online": true`, a `gpus` list from `nvidia-smi`, system
and GPU memory, and `disk`; then llama-swap’s model list. Configuration:

```json
{
  "id": "gpu-pc",
  "name": "Dual RTX 5090 desktop",
  "label": "Dual 5090",
  "kind": "windows-pc",
  "role": "standalone",
  "ssh": "owner@192.0.2.30",
  "swapUrl": "http://192.0.2.30:9293",
  "python": "C:/Users/owner/AppData/Local/Programs/Python/Python312/python.exe",
  "home": "C:/Users/owner",
  "models": "D:/model-deck/models",
  "power": { "mac": "00:00:5e:00:53:01", "broadcast": "192.0.2.255" }
}
```

- Windows paths use forward slashes and no spaces. `home` must be the SSH
  login’s home: the helper finds llama-swap, its configuration and the profile
  folder under it.
- The helper reports GPU and system memory together as the machine’s memory,
  because llama.cpp maps a model across both; profiles launch
  `llama-server.exe` with `--fit on` so it keeps as many layers on the GPUs as
  fit. `memory.budgetGiB` is optional on a PC.
- Leave out `power` if the owner does not want sleep and wake.

#### Sleep and Wake-on-LAN

With `power` set, the machine’s panel offers Put to sleep and Wake up.

- Sleep runs the helper’s `sleep` command: it enables the account’s shutdown
  privilege and calls `SetSuspendState(0, 0, 0)`, which is standby, never
  hibernate, with wake events left armed. The server refuses while the machine
  is serving a request or a model operation, or while a download to it runs.
- Wake sends magic packets for `power.mac` to `power.broadcast` on UDP ports 9
  and 7, from the head, at once and then every five seconds until the helper
  answers or 120 seconds pass. The head must be on the same network segment as
  the PC. After 120 seconds the panel says the machine did not answer.

Prepare the PC, asking the owner before each change:

1. In the firmware setup, enable wake from the network (often “Wake on LAN”,
   “Power On by PCI-E” or similar) and turn off deep power-saving modes such as
   ErP that cut power to the network adapter in standby.
2. In Device Manager, on the wired adapter the head reaches: Power Management,
   allow the device to wake the computer and only with a magic packet;
   Advanced, `Wake on Magic Packet` enabled.
3. Turn Energy-Efficient Ethernet off on that adapter. On the reference PC,
   repeated magic packets alone did not wake it reliably; with EEE off, three
   sleep and wake cycles in a row succeeded. That is evidence for this one
   machine, not an understood cause. The property name varies by driver; on
   many it is `*EEE`:

   ```powershell
   Get-NetAdapterAdvancedProperty -Name "<adapter name>" | Where-Object RegistryKeyword -like '*EEE*'
   Set-NetAdapterAdvancedProperty -Name "<adapter name>" -RegistryKeyword "*EEE" -RegistryValue 0
   ```

   This restarts the adapter and drops SSH. Run it from the PC’s own console,
   or arrange a way back before running it remotely.

4. Record the adapter’s MAC address (`Get-NetAdapter`) for `power.mac`, and the
   LAN’s broadcast address for `power.broadcast`.

Test sleep and wake only with the owner’s go-ahead and with nothing running on
the PC (section 11).

#### NInfer in WSL (optional)

NInfer serves native `.ninfer` Qwen artifacts on one RTX 5090 per process. See
[NINFER.md](NINFER.md) for what it does. To install:

1. Install WSL 2 with a Linux distribution as the default, with the NVIDIA
   Windows driver’s CUDA support working inside it (`nvidia-smi` in WSL shows
   the cards). `python3` must be on the default distribution’s path, because
   llama-swap runs `wsl.exe --exec python3 <launcher>`.
2. Build NInfer in WSL from [its source](https://github.com/Neroued/ninfer)
   at a revision you record, following its instructions.
3. Copy `server/helpers/deck_ninfer_launcher.py` into
   `C:/Users/owner/model-deck/` beside `deck_pc.py`.
4. Beside it, write `ninfer-runtime.json` pinning the binary by WSL path and
   SHA-256, which the launcher checks on every start:

   ```json
   {
     "binary": "/home/owner/ninfer/build/apps/ninfer-serve",
     "sha256": "<sha256sum of that file>",
     "revision": "<NInfer commit>"
   }
   ```

5. Make sure nothing else starts NInfer when WSL starts, such as a systemd
   service inside the distribution. A second, unguarded NInfer process would
   take GPU memory the server does not know about.
6. Add each qualified artifact to the catalog’s `ninferArtifacts` (section 7).

Once both files exist, the helper’s telemetry reports `ninferAvailable` and
Library offers NInfer profiles for `.ninfer` copies on that PC. Models must sit
on a drive WSL sees as `/mnt/<letter>/`.

#### Duet Studio (optional)

If the owner renders videos with Duet Studio on this PC, add a top-level
`studio` entry to `config.json`, beside `server` and `machines`:
`{"url": "http://<PC address>:8190", "machine": "<this PC's id>"}`. The server
then adds Studio to the clients, reads the studio’s job and machine rows every
few seconds with a 2-second timeout while a client is open, holds this PC’s
lane while a studio job uses its GPUs (and refuses model loads there until it
ends), and proxies the studio’s projects, runs and files under
`/bridge/model-deck/studio/`. Drain and restart the server after adding it
(section 10); a studio that is down only shows as a problem line in Studio.

Duet Studio listens on port 8190 without authentication, and Windows Firewall
blocks it from other machines by default. With the owner’s go-ahead, allow it
from the head’s address only, on the private network profile, then check from
the head with `curl -s http://<PC address>:8190/api/job`:

```powershell
New-NetFirewallRule -DisplayName "Duet Studio from the head" -Direction Inbound -Protocol TCP -LocalPort 8190 -RemoteAddress <head address> -Profile Private -Action Allow
```

## 7. The catalog

`catalog.json` describes models that llama-swap’s own `config.yaml` serves and
that Model Deck did not create. Most owners can leave it empty: models
downloaded through Discover become profiles that Model Deck writes and
describes itself.

Add a catalog entry when you hand-write a llama-swap entry, typically a
custom launcher such as a two-Spark runtime:

1. Add the model to `~/llama-swap/config.yaml` on the head, with `cmd`,
   `cmdStop` if it needs one, `checkEndpoint` and `ttl: 0`. The check has to
   fail until the model can answer, as `/health` does in most runtimes: some
   list `/v1/models` while they still read the weights.
2. Add the same id under `models` in `catalog.json`:

   ```json
   "my-model-tp2": {
     "profile": {"context": 262144, "nodes": 2, "concurrency": 2, "format": "FP8", "ttl": 900, "memoryGiB": 105, "typicalLoadSeconds": 600},
     "engine": "vllm",
     "tools": true,
     "storage": {"paths": ["models/my-model-tp2"], "launcherSha256": "<sha256 of the launcher>"}
   }
   ```

   `profile` is what clients see. `nodes` is how many DGX Sparks it runs
   across, the head first, then its partner in the pair, then the further
   partners in the order of `machines`; `memoryGiB` is what it needs on each.
   `engine`, `effortLevels`, `thinking`, `thinkingKey`, `reasoning`, `tools`,
   `vision`, `contextEditable` and `memoryReserveGiB` describe what the runtime
   and template accept; `storage` protects the files a custom launcher uses
   from storage cleanup. [server/README.md](server/README.md) lists every key.

3. Validate with the command in 4.3, validate llama-swap with
   `~/llama-swap/llama-swap -config ~/llama-swap/config.yaml -config-dir ~/model-deck/profiles -validate`,
   then drain and restart llama-swap and the server.

`recipes` pins a two-Spark launcher to one downloaded checkpoint so Library
can create profiles for it. `ninferArtifacts` maps a `.ninfer` file’s SHA-256
to its file name, display name, draft decoder (`none` for MTP only) and
reasoning efforts; an artifact not listed there cannot get a profile.

## 8. The orchestrator (optional)

Tasks runs assistant conversations and bounded coding tasks with Hermes agents.
Read [ORCHESTRATION.md](ORCHESTRATION.md) for what it does and
[orchestrator/README.md](orchestrator/README.md) for the full setup. In short,
on the head:

1. Create `~/model-deck/` with the layout in the orchestrator README. The folder
   and the `MODEL_DECK_*` names are the service’s existing identifiers.
2. Install Hermes Agent from source at the pinned revision into
   `~/model-deck/hermes-src` with its own Python 3.11 environment in
   `~/model-deck/hermes-venv`. The pin was taken from an existing installation and
   has not been checked against a fresh clone; if the revision is missing
   upstream, stop and ask the owner.
3. Create `~/model-deck/service-venv` with Python 3.12 and install
   `orchestrator/requirements.lock`; copy `orchestrator/model_deck_orchestrator`
   into `~/model-deck/service/`.
4. Write `~/model-deck/config.json` from the orchestrator README. `guardUrl` is
   `http://127.0.0.1:9410`, `inferenceUrl` is `http://127.0.0.1:9292/v1`,
   `hostMachine` is `head`. Leave `hostCommandsEnabled` false unless the owner
   asks for agents to run commands directly on the head as their login.
5. `~/model-deck/service.env` (mode 0600): `MODEL_DECK_ROOT` and `MODEL_DECK_API_KEY`, the
   latter copied from `server.env` without printing it:

   ```sh
   install -m 600 /dev/null ~/model-deck/service.env
   { echo "MODEL_DECK_ROOT=$HOME/model-deck"; sed -n 's/^MODEL_DECK_API_KEY=/MODEL_DECK_API_KEY=/p' ~/.config/model-deck/server.env; } > ~/model-deck/service.env
   ```

6. For coding tasks, `docker pull` the pinned `sandboxImage` and check the
   login can start containers.
7. Install `orchestrator/deploy/model-deck-orchestrator.service` as a user unit,
   enable it, set `server.orchestratorUrl` to `http://127.0.0.1:9460`, then
   drain and restart the server.

Hermes needs models with tool support and at least 65,536 tokens of context.

## 9. Clients

### Ownlight desktop app

[Ownlight](https://ownlight.ai) is a separate, closed-source app. It connects in
two steps, and both matter: the first gives it the models, the second lets it load
and unload them.

1. **Models.** In the app, open Local, choose Connect, then Model Deck, and enter
   the gateway address, `http://192.0.2.10:9292`. If the app runs on the head
   itself, use `http://127.0.0.1:9292`. The models appear in Local and in every
   agent's model picker.
2. **Machines.** Open Local, Machines and set the fleet head to the login and
   address of the head, `owner@192.0.2.10`. The app opens its own SSH connection
   to the owner API, so it needs no HTTPS address (section 10) and no copy of the
   key. Machines then lists the fleet with Load and Unload.

Step 2 runs `ssh` without a password prompt, so the computer running the app needs
a key-based login to the head. Check from that computer first:

```sh
ssh -oBatchMode=yes owner@192.0.2.10 'grep -c ^OWNLIGHT_API_KEY= ~/.config/ownlight/server.env'
```

Expected: `1`. `Permission denied` means the key is not set up; run
`ssh-copy-id owner@192.0.2.10`. When the app runs on the head itself, it still
connects over SSH: the head needs an SSH server, and its own public key in
`~/.ssh/authorized_keys`.

### Web client

The quickest look needs no sign-in and no hosting. On the computer the owner sits
at, with Node 22.13 or newer, forward the owner API and run the client locally. It
acts as the owner only for that computer's own browser:

```sh
ssh -N -L 9410:127.0.0.1:9410 owner@192.0.2.10 &
git clone https://github.com/rayovims/model-deck-public && cd model-deck-public
npm ci
cp .env.example .env
# in .env: MODEL_DECK_OWNER_EMAIL, MODEL_DECK_LOCAL_OWNER=1,
# MODEL_DECK_BRIDGE_URL=http://127.0.0.1:9410, MODEL_DECK_BRIDGE_KEY
npm run dev -- --host localhost --port 4310
```

Open `http://localhost:4310`. Skip the `ssh` line on the head itself.

To reach it from every device, run it in Docker behind HTTPS with Google or
email sign-in: see [HOSTING.md](HOSTING.md) and [AUTH.md](AUTH.md).

### iPhone app

The native client is in [ios/](ios/). It talks to the owner API directly and accepts only HTTPS addresses, so it needs
section 10 first.

- Server address: `https://<your host>/bridge/model-deck`, with the path.
  The app ships no address; the connection screen asks for it.
- Key: the value of `MODEL_DECK_API_KEY`. Move it to the phone with a secure
  method the owner already uses; it is stored in the phone’s Keychain.
- Building needs your own Apple developer team and bundle identifier. Copy
  `Config/Local.xcconfig.example` to `Config/Local.xcconfig` (ignored by git),
  set `DEVELOPMENT_TEAM` and `BUNDLE_ID_PREFIX`, and build in Xcode. Without it
  the bundle identifiers fall back to `com.example.model-deck`.

The iPhone app sends only the bearer key. It does not send Cloudflare Access
headers, so a path protected by an Access service-token policy blocks it.

### OpenCode and other LAN clients

Point any OpenAI-compatible client at `http://192.0.2.10:9292/v1`. No key is
needed on the LAN. Developer, Connect an app, OpenCode produces a ready
configuration for the chosen model.

The gateway also serves the OpenAI Responses API at `/v1/responses` (what Codex
speaks, translated to chat completions) and the Anthropic Messages API at
`/v1/messages`. To run a model in an app the way `ollama launch` does, install
the `model-deck` command from the gateway on each computer (Python 3.9 or later):

```sh
curl -fsS --create-dirs -o ~/.local/bin/model-deck http://192.0.2.10:9292/model-deck/cli && chmod +x ~/.local/bin/model-deck
model-deck launch claude --model <model id>     # also codex, opencode
model-deck launch chatgpt --model <model id>    # the ChatGPT app's Codex, macOS
model-deck launch chatgpt --restore
```

On Windows, in PowerShell (the ChatGPT app setup is macOS only; Claude Code
inside the Claude desktop app is found without being on PATH):

```powershell
New-Item -ItemType Directory -Force $HOME\.model-deck | Out-Null; Invoke-WebRequest -UseBasicParsing http://192.0.2.10:9292/model-deck/cli -OutFile $HOME\.model-deck\model-deck.py
python $HOME\.model-deck\model-deck.py launch claude --model <model id>
```

Claude Code, Codex and OpenCode are configured for that run only. The ChatGPT
app has one address for all its models, so `launch chatgpt` points it at a small
router on `127.0.0.1:11530` (a launchd agent) that sends Model Deck models to the
gateway and everything else where it went before. The ChatGPT login never
leaves the computer. `--restore` puts the previous address back.

## 10. Exposing the owner API remotely

Keep `server.api` on `127.0.0.1:9410` and put TLS in front of it. Forward only
`/bridge/model-deck/*`. Choose one:

- A reverse proxy on the head with a certificate, for example Caddy:

  ```
  deck-api.example.com {
      handle /bridge/model-deck/* {
          reverse_proxy 127.0.0.1:9410
      }
      respond 404
  }
  ```

  This needs ports 80 and 443 forwarded to the head and a DNS record.

- A tunnel that ends on the head, such as Cloudflare Tunnel or Tailscale Serve
  or Funnel, pointing at `http://127.0.0.1:9410`. A tailnet-only address works
  for the iPhone app on the same tailnet; a hosted web client needs a public
  HTTPS address.

The bearer key is the only credential the server checks. Anything reaching
`/bridge/model-deck/*` with it has full owner control. An optional Cloudflare
Access service token in front is supported by the web client
(`CF_ACCESS_CLIENT_ID`, `CF_ACCESS_CLIENT_SECRET`) but not by the iPhone app.

Never expose port 9292 (the gateway has no key) or 9293 to the internet.

### Restarting safely

Before any restart of `model-deck-server`, llama-swap or the head:

```sh
sed -n 's/^MODEL_DECK_API_KEY=/Authorization: Bearer /p' ~/.config/model-deck/server.env \
  | curl -sS -H @- http://127.0.0.1:9410/bridge/model-deck/state \
  | python3 -c 'import json,sys; s=json.load(sys.stdin); print("active", s["activeRequests"], "queued", s["queuedRequests"], "loading", s["loading"] is not None, "operations", sum(o["status"] == "running" for o in s["operations"]), "downloads", sum(d["status"] in ("queued", "downloading", "verifying") for d in s["downloads"]))'
```

Restart only when it prints
`active 0 queued 0 loading False operations 0 downloads 0`, and tell the owner
first. Pause running downloads rather than cutting them off. With `residentModels` true the server keeps
loaded models across its own restart unless a load or unload was cut short;
restarting llama-swap stops its models.

## 11. Verification

Run these from the head unless noted. Each has the expected result. Define
`auth` first; it prints the header for curl to read from standard input, which
keeps the key off the command line and the screen:

```sh
auth() { sed -n 's/^MODEL_DECK_API_KEY=/Authorization: Bearer /p' ~/.config/model-deck/server.env; }
```

| Check                        | Command                                                                                                                                                                                                        | Expected                                                                                           |
| ---------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| Server running               | `systemctl --user is-active model-deck-server llama-swap`                                                                                                                                                        | `active` twice                                                                                     |
| API refuses no key           | `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:9410/bridge/model-deck/state`                                                                                                                         | `401`                                                                                              |
| API refuses a wrong key      | `curl -s -o /dev/null -w '%{http_code}\n' -H 'Authorization: Bearer wrong' http://127.0.0.1:9410/bridge/model-deck/state`                                                                                        | `401`                                                                                              |
| API answers the owner        | `auth \| curl -sS -H @- http://127.0.0.1:9410/bridge/model-deck/state \| python3 -c 'import json,sys; s=json.load(sys.stdin); print(s["online"], s["locked"], [(m["id"], m["online"]) for m in s["machines"]])'` | `True False [('head', True), ...]`, one row per configured machine, each `True` when reachable     |
| Only bridge paths on the API | `auth \| curl -s -o /dev/null -w '%{http_code}\n' -H @- http://127.0.0.1:9410/v1/models`                                                                                                                       | `404`                                                                                              |
| Gateway health               | `curl -s http://192.0.2.10:9292/health`                                                                                                                                                                        | `OK` from llama-swap                                                                               |
| Gateway lists models         | `curl -s http://192.0.2.10:9292/v1/models`                                                                                                                                                                     | JSON `data` with the head’s and every standalone machine’s offered models (empty on a new install) |
| Gateway hides the bridge     | `curl -s -o /dev/null -w '%{http_code}\n' http://192.0.2.10:9292/bridge/model-deck/state`                                                                                                                        | `404`                                                                                              |
| llama-swap is loopback only  | from another LAN machine: `curl -s -m 3 http://192.0.2.10:9293/health; echo $?`                                                                                                                                | a connection error (non-zero exit), not `OK`                                                       |
| Owner API is loopback only   | from another LAN machine: `curl -s -m 3 http://192.0.2.10:9410/; echo $?`                                                                                                                                      | a connection error                                                                                 |
| Partner helper               | `ssh -oBatchMode=yes owner@192.0.2.12 python3 model-deck/deck_transfer.py --help`                                                                                                                                | usage text                                                                                         |
| Mac helper                   | `ssh -oBatchMode=yes owner@192.0.2.21 /Users/owner/mlx-env/bin/python3 model-deck/deck_mac.py telemetry`                                                                                                         | one JSON line with memory                                                                          |
| PC helper                    | the `deck_pc.py ... telemetry` command in 6.3                                                                                                                                                                  | JSON with `"online": true` and `gpus`                                                              |
| Remote API                   | from outside the LAN: `curl -s -o /dev/null -w '%{http_code}\n' https://deck-api.example.com/bridge/model-deck/state`                                                                                            | `401` without a key; `200` with it                                                                 |
| Remote API scope             | `curl -s -o /dev/null -w '%{http_code}\n' https://deck-api.example.com/v1/models`                                                                                                                              | `404` (the proxy forwards only the bridge path)                                                    |
| Web client boundary          | `curl -s -o /dev/null -w '%{http_code}\n' https://deck.example.com/api/deck/state`                                                                                                                             | `401` for an anonymous request                                                                     |

With the owner’s go-ahead, one small end-to-end request once a model is
loaded in Library (use a model that is already loaded; do not load one just
for this unless the owner agrees):

```sh
curl -sS http://192.0.2.10:9292/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"<loaded model id>","max_tokens":8,"messages":[{"role":"user","content":"Setup check. Reply with OK."}]}'
```

Expected: a chat completion, and the request appears in Developer.

Then check that the loaded models report prefill progress, which Ownlight needs
for its prompt percentage and speed. Repeat this for every model you add:

```sh
cd ~/src/model-deck/server && (set -a; . ~/.config/model-deck/server.env; .venv/bin/python -m model_deck_server.check_progress --gateway http://192.0.2.10:9292)
```

Expected: `ok` for each model. The README explains a `FAIL` under
[Prefill progress for every model](README.md#prefill-progress-for-every-model).

Power control, only with the owner’s go-ahead and the PC idle:

```sh
auth | curl -sS -H @- -H 'Content-Type: application/json' -d '{}' -X POST http://127.0.0.1:9410/bridge/model-deck/machines/gpu-pc/sleep
# wait, then
auth | curl -sS -H @- -H 'Content-Type: application/json' -d '{}' -X POST http://127.0.0.1:9410/bridge/model-deck/machines/gpu-pc/wake
```

Expected: `{"machine": "gpu-pc", "power": {"control": true, "state": "sleeping", ...}}`,
then `"state": "waking"`, and `awake` in `state` within about two minutes. If
it stays asleep, see troubleshooting.

## 12. Troubleshooting

| Symptom                                                               | Cause and fix                                                                                                                                                                                                                                |
| --------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The service exits with `model-deck: ...`                                | The configuration or catalog is invalid; the message names the field. Fix it and validate with the command in 4.3.                                                                                                                           |
| `Set MODEL_DECK_API_KEY to a random value of at least 32 characters`    | `server.env` is missing, not readable, or the key is short. Regenerate as in 4.4.                                                                                                                                                            |
| Every bridge route answers 503 `machine_registry_mismatch`            | A stored profile, copy or download names a machine that is no longer in `machines`. Put the machine back and restart. For a machine that is gone for good, remove its profiles and copies; those calls still work while paused.              |
| `state.locked` is true with a quarantine reason                       | A cleanup failed and the server locked model changes and inference. Check each machine by hand, then `POST recovery/resume` (the web client offers it). It unloads every machine and waits for the head’s memory to settle before reopening. |
| A standalone machine shows offline                                    | Check `ssh -oBatchMode=yes` from the head as the service login, the helper command by hand, and `curl <swapUrl>/v1/models` from the head. An unreachable machine’s models drop out of the catalog until it answers.                          |
| `Host key verification failed` or `Permission denied (publickey)`     | Accept the host key interactively once (section 5). On Windows administrator accounts, the key belongs in `administrators_authorized_keys` with the restricted ACL.                                                                          |
| Mac profile changes fail                                              | The LaunchAgent is not loaded in the logged-in GUI session, or its label is not `dev.model-deck.llama-swap`. Sign in at the Mac and bootstrap it again.                                                                                        |
| PC profile changes do not take effect                                 | llama-swap on the PC was started without `-watch-config`.                                                                                                                                                                                    |
| vLLM is not offered                                                   | The head’s `vllmImage` is `null`, or Docker cannot start GPU containers as the service login.                                                                                                                                                |
| “Install the NInfer WSL adapter on this PC”                           | `deck_ninfer_launcher.py` or `ninfer-runtime.json` is missing from `<home>/model-deck/`.                                                                                                                                                       |
| “The installed NInfer binary changed”                                 | The binary’s SHA-256 differs from `ninfer-runtime.json`. Verify the build and update the pin.                                                                                                                                                |
| Wake times out                                                        | Check the MAC and broadcast address, that the head shares the PC’s network segment, firmware wake settings, the adapter’s wake settings, and Energy-Efficient Ethernet (6.3). The server retries every five seconds for 120 seconds.         |
| Sleep is refused                                                      | The PC is serving a request or model operation, or a download to it is running. Wait, or pause the download.                                                                                                                                 |
| Web client: “The server rejected … bridge credential” (HTTP 502)      | `MODEL_DECK_BRIDGE_KEY` differs from `MODEL_DECK_API_KEY`.                                                                                                                                                                                       |
| Web client: “not connected” (HTTP 503)                                | `MODEL_DECK_BRIDGE_URL` or `MODEL_DECK_BRIDGE_KEY` is unset.                                                                                                                                                                                     |
| Web client: actions refused with “Refresh … and try the action again” | `MODEL_DECK_ORIGIN` does not match the address in the browser.                                                                                                                                                                                 |
| iPhone app will not accept the address                                | It must be `https://`, include `/bridge/model-deck`, and have no user, query or fragment.                                                                                                                                                      |
| A load is refused for memory                                          | The load needs memory other models hold. The owner chooses which models to unload in the dialog; nothing is unloaded without that choice.                                                                                                    |

The interface shows the name in `MODEL_DECK_NAME` (default Model Deck) and each
machine by its `label`. See [BRAND.md](BRAND.md).
