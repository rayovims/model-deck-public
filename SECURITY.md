# Security

## Reporting a vulnerability

Report it privately through GitHub: on this repository’s Security tab, choose
Report a vulnerability. Please do not open a public issue. Include what you
found, how to reproduce it, and which part it affects (web client, server,
helpers, orchestrator). You will get a reply in the advisory thread.

## The access model

Model Deck has one user, the owner, by design.

- Web client: every page and every `/api/deck/*` request checks the signed-in
  account against `MODEL_DECK_OWNER_EMAIL`, and mutations must come from
  `MODEL_DECK_ORIGIN`. The proxy forwards only an allowlist of methods and
  paths. See [AUTH.md](AUTH.md).
- Server owner API (`/bridge/model-deck/*`): one bearer key,
  `MODEL_DECK_API_KEY`, listening on loopback behind a TLS proxy or tunnel the
  owner provides. Whoever holds the key has full owner control.
- LAN gateway (port 9292): no key. It is meant for a trusted LAN; anyone who
  can reach it can run and load models. It must never reach the internet.
- Other machines are driven over SSH with the head’s key, running the helper
  scripts in `server/helpers/`.
- Orchestrator: listens on loopback, accepts only the server’s key, and runs
  coding commands in Docker without network or GPU access. Assistant host
  commands, when the owner enables them, run as the owner’s login on purpose.

In scope: anything that lets someone other than the owner reach the owner API
or the web workspace, read stored chats, requests or tokens, run commands on a
machine, escape the coding sandbox, reach private addresses through the web
tools, or read files outside the managed model folders through downloads or
storage cleanup.

Out of scope: the unauthenticated LAN gateway on a trusted LAN, host commands
the owner enabled, and vulnerabilities in llama.cpp, llama-swap, vLLM, MLX,
NInfer, Ollama or Hermes themselves (report those upstream).
