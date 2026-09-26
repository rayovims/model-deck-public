# Contributing to Ownlight

Read [AGENTS.md](AGENTS.md), [DESIGN.md](DESIGN.md) and the component-specific
README before making changes. The app is owner-only; preserve the authentication
boundaries and use fixtures for tests. Never commit environment files, model
state, API keys, signing settings, logs from a real fleet, or personal addresses.

The web client, server and orchestrator are at the repository root, `server/`
and `orchestrator/`. The native client is in `ios/`. Submit a focused pull request
with the behavior changed and the checks you ran. Use the test commands in each
README, and include browser verification for visual changes.

Use `npm run format -- <changed files>` for supported web and documentation
files. Keep native formatting consistent with adjacent Swift. The project and
bundled font licenses are included in the source distribution.
