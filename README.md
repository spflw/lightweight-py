# Netcrawler Lightweight · Python

Lightweight gives smaller models a focused prompt and structured read, edit, write, find, grep and image tools alongside Bash.

This repository contains one console entry point, `lightweight`. It is a standalone source export from the
[FreeHand](https://github.com/microsoft/FreeHand) fork, not an upstream release or an Electron app.

## Run from this checkout

Use Python 3.10+ and [uv](https://docs.astral.sh/uv/) on macOS, Linux, or Linux under WSL2:

```sh
uv sync --locked
uv run --no-sync lightweight --version
uv run --no-sync lightweight
```

`/connect` adds a provider with a hidden API-key field. `/models` (Alt+P) opens the model/provider list;
Alt+D sets the selected pair for new chats without changing the current one. Switching a chat to another
provider requires a history-sharing decision. A cross-protocol switch shares only the visible conversation text
on the next prompt. The terminal runs commands with your permissions, so use trusted workspaces.

This export has no automatic update feed. Keep edition environments separate: the package retains its
compatibility import and distribution names, so installing both Python editions into the same environment is not supported.

## Checks and Windows

```sh
uv sync --locked --extra dev
uv run --no-sync pytest -q tests/test_fork_release_safety.py tests/test_windows_cli_guard.py tests/test_filelocks.py
```

The test fixtures use temporary homes and mock providers. The [native Windows x64 source preview](WINDOWS.md)
targets AMD64/x64 Windows with x64 CPython 3.13+, Git for Windows, private local state, and a real console.
This is a source-only preview: the Windows workflow tests source and does not upload an installer.
The Linux app under WSL2 is not a native Windows build.

## Attribution

Derived from Microsoft’s [FreeHand](https://github.com/microsoft/FreeHand). See [LICENSE](LICENSE) and
[third-party notices](licenses/third-party.md).
