# Netcrawler Lightweight · Python

Lightweight gives smaller models a focused prompt and structured read, edit, write, find, grep and image tools alongside Bash.

This repository contains one console entry point, `lightweight`. It is a standalone source export from the
[FreeHand](https://github.com/microsoft/FreeHand) fork, not an upstream release or an Electron app.

## Install or update from a release

Use the [latest stable release](https://github.com/spflw/lightweight-py/releases/latest) on
Apple Silicon (macOS 11+) or x86_64 Linux (glibc 2.17+). To install, you need
curl and Python 3.9+; the installed CLI does not need system Python.

Review the [pinned installer source](https://github.com/spflw/lightweight-py/blob/aff914ffb7f1dde36d0b5d66a78a1a4d0ed87dbe/install.sh).
This command saves it to a new directory, checks its SHA-256, then installs **only if the check passes**:

```sh
(
  installer_dir="$(mktemp -d "${TMPDIR:-/tmp}/lightweight-py-installer.XXXXXX")" || exit 1
  installer="$installer_dir/install.sh"
  curl -q --proto '=https' --tlsv1.2 -fsS -o "$installer" \
    'https://raw.githubusercontent.com/spflw/lightweight-py/aff914ffb7f1dde36d0b5d66a78a1a4d0ed87dbe/install.sh' || exit 1

  if command -v shasum >/dev/null 2>&1; then
    digest="$(shasum -a 256 < "$installer")" || exit 1
  elif command -v sha256sum >/dev/null 2>&1; then
    digest="$(sha256sum < "$installer")" || exit 1
  else
    printf '%s\n' 'Install requires shasum or sha256sum; nothing was run.' >&2
    exit 1
  fi
  if [ "${digest%% *}" != '9a2136e20997044da885101286c934ffb73319fc15a36d03a190b946b1b817f0' ]; then
    printf '%s\n' 'Installer SHA-256 mismatch; the installer was not run.' >&2
    exit 1
  fi

  sh "$installer"
)
```

Rerun the same installer to update lightweight-py. It installs the latest stable standalone
executable and its verified license/notices without changing other tools, shell settings,
or your app data. On success it prints commands to check the version, start and uninstall;
it does not launch the app. In the app, use /connect for a non-default provider, then /models
to choose its model.

Prefer your browser? Download the platform executable from the Release and keep the matching version's [repository notices](release-notices/). Compare the executable's size and SHA-256 with its exact asset fields in the [GitHub Releases API](https://docs.github.com/en/rest/releases/assets). No ZIP or TAR file is needed. macOS builds are not notarized. See
[manual install, repair, rollback, and uninstall](INSTALL-UNIX.md) or the
[native Windows notes](WINDOWS.md).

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
