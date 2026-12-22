# Contributing

Run the checks for what you changed before opening a pull request:

```sh
xcodegen generate            # after adding files or changing project.yml
./scripts/test.sh --unit-only
./scripts/test.sh --ui-only  # after changing a screen; about 25 minutes
```

The tests use the in-process demo backend and never touch a real server or
machine. Build with your own team through `Config/Local.xcconfig` (see the
README); never commit that file.

Commits get a one-line imperative subject in sentence case, such as “Ask
before unloading a model or putting a busy machine to sleep”, and a body only
when the reason is not obvious. Do not reformat files you did not otherwise
touch, and commit the regenerated Xcode project with the `project.yml` change
that produced it.

Interface copy, design and the rules for requests and live measurements are in
[AGENTS.md](AGENTS.md); the visual system is in [DESIGN.md](DESIGN.md). Behaviour
mirrors the web client in the
[Model Deck repository](https://github.com/rayovims/model-deck-public);
change both together where a rule says so. Never commit addresses, logins, keys,
team IDs or model paths from your own installation.

Report security problems privately as described in [SECURITY.md](SECURITY.md).
