# Contributing

Bug reports, fixes, and documentation improvements are welcome. For issues, include your Endstone and Bedrock Dedicated Server versions, platform, and steps to reproduce. [GitHub Issues](https://github.com/ReallocAll/endstone-spectator/issues)

From the checkout, run the unit tests with `uv` and CPython 3.13 on x86-64 Windows or Linux. This setup installs the Endstone 0.11 SDK and the codec needed by the model-hiding tests.

```sh
uv run --no-project --python 3.13 --with . --with "endstone>=0.11,<0.12" python -B -m unittest discover -s tests
```

Build the plugin wheel into `dist/`.

```sh
uv build --wheel
```

For camera, packet, or recovery changes, include the results from a disposable server in your pull request. [Manual validation](docs/manual-validation.md)

## Commit messages

Write commit subjects in English using Conventional Commits. Use an imperative verb and choose the prefix that describes the change.

```text
feat: select a packet layout for the server
fix: preserve compatible packet payloads
test: cover packet layout selection
docs: describe server compatibility
build: update the wheel build configuration
chore: release vX.Y.Z
```
