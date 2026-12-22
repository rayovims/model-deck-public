# NInfer on a Windows PC

NInfer profiles use the same Library, Chat, Model settings, Developer
measurements and LAN Chat Completions gateway as the other runtimes. Discover
accepts native `.ninfer` files and verifies their pinned Hugging Face revision
and digest. A file gets a profile only when the catalog’s `ninferArtifacts`
lists its SHA-256 with its file name, display name, draft decoder (`none` for
MTP only) and reasoning efforts. The templates take only `low`, `medium` and
`xhigh` (the default); a client asking for another level, such as Claude
Code's default `high`, gets the nearest of those. The official v3 artifacts (Qwen3.6-27B and
Qwen3.8-27B in groupwise and NVFP4 formats, and Qwen3.6-35B-A3B) are the ones
this integration was written against; a different artifact needs its own
compatibility review before it is listed.

A Qwen3.8-27B NVFP4 artifact includes vision, MTP, DFlash2 companion weights
and the optimized draft head. Runtime settings expose GPU selection,
speculative decoding, draft count, KV precision and capacity, prefill chunks,
host KV, checkpoint slots, image input, retained reasoning, CUDA graphs and
prefix reuse. Sampling, output budgets and reasoning controls remain per model
or conversation. Changing runtime settings unloads that machine’s models before
applying them.

Each process uses one RTX 5090; profile creation accepts only a GPU whose name
contains “5090”. This runtime does not pool cards or support tensor
parallelism. Independent profiles can select separate GPUs when memory
permits. The server checks the selected card, not the sum of the cards and
system RAM. Logical context and the shared physical KV pool are separate:
simultaneous requests must fit in the pool together. The runtime supports up to
eight active requests and holds more in its bounded pending queue.

Automatic function calling and still-image chat are supported. Forced tools,
strict schemas, constrained JSON and embeddings are unsupported upstream. The
upstream runtime also has video, Responses and Anthropic APIs; Model Deck
exposes its Chat Completions gateway, not those additional endpoints. Do not
open a direct backend port to reach them.

On the PC, llama-swap runs `server/helpers/deck_ninfer_launcher.py` in WSL.
The launcher checks the binary against the SHA-256 pinned in
`ninfer-runtime.json` beside it on every start, isolates the selected physical
GPU as CUDA device zero and binds the backend to loopback. Targeted unload
verifies the saved process identity and stops only that profile’s process
group. Do not run a separate NInfer service that starts with WSL: it would load
a model outside the server’s admission. Installation steps are in
[AGENT-SETUP.md](AGENT-SETUP.md), section 6.3.

The server side is `server/model_deck_server/ninfer.py`. No machine credentials
or binary or model files belong in this repository. `node tests/ninfer.mjs`
checks runtime controls, exact saved settings, errors and reconnects on
desktop Chrome and phone WebKit with fixtures.

Sources: [NInfer](https://github.com/Neroued/ninfer),
[serving contract](https://github.com/Neroued/ninfer/blob/main/docs/serving.md),
[Qwen3.8-27B NVFP4 artifact](https://huggingface.co/neroued/Qwen3.8-27B-nvfp4-NInfer).
