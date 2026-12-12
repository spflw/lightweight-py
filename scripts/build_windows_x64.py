"""Build this edition as a Windows x64 console executable after passing native smoke tests."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from windows_smoke import require, smoke

ROOT = Path(__file__).resolve().parents[1]
EDITION = "lightweight"
NAME = f"{EDITION}-python-windows-x64"
ENTRY = ROOT / "python" / EDITION / "entry.py"


def verify_pe_x64(path: Path) -> None:
    with path.open("rb") as stream:
        dos = stream.read(64)
        require(len(dos) == 64 and dos[:2] == b"MZ", f"{path.name} is not a PE executable")
        offset = struct.unpack_from("<I", dos, 60)[0]
        require(64 <= offset <= path.stat().st_size - 96, "Invalid PE header offset")
        stream.seek(offset)
        require(stream.read(4) == b"PE\0\0", "Missing PE signature")
        machine, sections, _, _, _, optional_size, flags = struct.unpack("<HHIIIHH", stream.read(20))
        require(machine == 0x8664 and sections and flags & 2 and not flags & 0x2000, "Not an x64 executable image")
        require(optional_size >= 70, "Invalid PE optional header")
        optional = stream.read(70)
        require(optional[:2] == b"\x0b\x02", "Not a PE32+ image")
        require(struct.unpack_from("<H", optional, 68)[0] == 3, "The executable is not a Windows console application")


def licenses(target: Path) -> None:
    """Keep redistributable dependency notices with the build artifact, not the build environment."""
    shutil.copyfile(ROOT / "LICENSE", target / "LICENSE")
    shutil.copyfile(ROOT / "licenses" / "third-party.md", target / "THIRD_PARTY_NOTICES.md")
    for name in ("LICENSE.txt", "LICENSE"):
        source = Path(sys.base_prefix) / name
        if source.is_file():
            shutil.copyfile(source, target / "PYTHON-LICENSE.txt")
            break
    prefix = Path(sys.prefix).resolve()
    for dist in importlib.metadata.distributions(path=[str(prefix / "Lib" / "site-packages")]):
        name = dist.metadata.get("Name", "")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", name):
            continue
        for file in dist.files or []:
            if ".dist-info" not in file.parts[0] or not file.name.lower().startswith(
                    ("license", "copying", "notice", "copyright")):
                continue
            src = dist.locate_file(file).resolve()
            if src.is_file() and src.is_relative_to(prefix):
                dest = target / "licenses" / name / file.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dest)


def build(output: Path, bash: Path) -> None:
    require(sys.platform == "win32", "PyInstaller needs a Windows x64 runner; no executable was built.")
    require(sys.version_info[:2] == (3, 13) and struct.calcsize("P") == 8,
            "The build requires x64 CPython 3.13.")
    require(sys.prefix != sys.base_prefix, "Use a fresh build virtual environment from the locked project.")
    require(not output.exists(), f"Output directory already exists: {output}. Choose a new directory.")
    require(bash.name.lower() == "bash.exe" and bash.is_file(), "Pass the absolute Git for Windows bash.exe path.")
    verify_pe_x64(Path(sys.executable))
    version = importlib.metadata.version("freehand-ai")
    require(ENTRY.is_file(), f"Missing {EDITION} entrypoint")
    print("Checking native Windows session, shell and resume before freezing...", flush=True)
    smoke([sys.executable, "-I", "-B", str(ENTRY)], EDITION, version, bash)

    with TemporaryDirectory(prefix="freehand-freeze-") as directory:
        work = Path(directory)
        subprocess.run(
            [sys.executable, "-I", "-B", "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--console",
             "--noupx", "--name", NAME, "--distpath", str(work / "dist"), "--workpath", str(work / "build"),
             "--specpath", str(work), "--collect-all", "freehand", "--collect-all", "anthropic",
             "--collect-all", "prompt_toolkit", "--collect-all", "rich", "--hidden-import", "freehand.__main__",
             "--hidden-import", "freehand.terminal_child", "--hidden-import", "freehand.acp_mcp", str(ENTRY)],
            cwd=ROOT, timeout=600, check=True)
        executable = work / "dist" / f"{NAME}.exe"
        verify_pe_x64(executable)
        # Re-run with only the executable on hand, not the project interpreter or user profile.
        smoke([str(executable)], EDITION, version, bash)

        output.mkdir(parents=True)
        shutil.copyfile(executable, output / executable.name)
        with executable.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        (output / "SHA256SUMS.txt").write_text(f"{digest}  {executable.name}\n", encoding="ascii", newline="\n")
        licenses(output)
        print(f"Verified Windows x64 console executable: {output / executable.name}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "windows-x64",
                        help="Directory for a verified executable and notices (must not already exist)")
    parser.add_argument("--bash", type=Path, required=True, help="Absolute path of Git for Windows bash.exe")
    args = parser.parse_args()
    require(args.bash.is_absolute(), "Pass an absolute path for --bash")
    build(args.out.resolve(), args.bash.resolve())


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Windows build stopped: {exc}")
