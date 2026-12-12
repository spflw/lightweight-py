"""Build and smoke-test this edition and its current-user Windows x64 installer."""

from __future__ import annotations

import argparse
import importlib.metadata
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from windows_installer import compile_setup, digest, verify_setup
from windows_smoke import require, smoke

ROOT = Path(__file__).resolve().parents[1]
EDITION = "lightweight"
NAME = f"{EDITION}-python-windows-x64"
ENTRY = ROOT / "python" / EDITION / "entry.py"
RECIPE = ROOT / "installer" / "setup.nsi"


def pe_identity(path: Path) -> tuple[int, int, int]:
    with path.open("rb") as stream:
        dos = stream.read(64)
        require(len(dos) == 64 and dos[:2] == b"MZ", f"{path.name} is not a PE executable")
        offset = struct.unpack_from("<I", dos, 60)[0]
        require(64 <= offset <= path.stat().st_size - 96, "Invalid PE header offset")
        stream.seek(offset)
        require(stream.read(4) == b"PE\0\0", "Missing PE signature")
        machine, sections, _, _, _, optional_size, flags = struct.unpack("<HHIIIHH", stream.read(20))
        require(sections and flags & 2 and not flags & 0x2000, "Not an executable image")
        require(optional_size >= 70, "Invalid PE optional header")
        optional = stream.read(70)
        return machine, struct.unpack_from("<H", optional)[0], struct.unpack_from("<H", optional, 68)[0]


def verify_pe_x64(path: Path) -> None:
    require(pe_identity(path) == (0x8664, 0x20B, 3), "Expected an x64 Windows console executable")


def verify_installer_pe(path: Path) -> None:
    require(pe_identity(path) in ((0x14C, 0x10B, 2), (0x8664, 0x20B, 2)),
            "Expected a Windows installer executable")


def licenses(target: Path, nsis: Path) -> None:
    """Keep redistributable notices with the payload, not the build environment."""
    shutil.copyfile(ROOT / "LICENSE", target / "LICENSE")
    shutil.copyfile(ROOT / "licenses/third-party.md", target / "THIRD_PARTY_NOTICES.md")
    notes: list[str] = []
    for name in ("LICENSE.txt", "LICENSE"):
        source = Path(sys.base_prefix) / name
        if source.is_file():
            notes.append("CPython\n" + source.read_text(encoding="utf-8", errors="replace"))
            break
    require(bool(notes), "No CPython license found in the build interpreter")
    shutil.copyfile(nsis.parent / "COPYING", target / "NSIS-LICENSE.txt")
    prefix = Path(sys.prefix).resolve()
    for dist in importlib.metadata.distributions(path=[str(prefix / "Lib" / "site-packages")]):
        name = dist.metadata.get("Name", "")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", name):
            continue
        for file in dist.files or []:
            notice = "licenses" in file.parts[1:-1] or file.name.lower().startswith(
                ("license", "copying", "notice", "copyright"))
            if not notice or not file.parts[0].endswith(".dist-info"):
                continue
            src = dist.locate_file(file).resolve()
            if src.is_file() and src.is_relative_to(prefix):
                notes.append(f"{name} {dist.version}: {file.name}\n" +
                             src.read_text(encoding="utf-8", errors="replace"))
    (target / "DEPENDENCY_NOTICES.txt").write_text("\n\n".join(notes), encoding="utf-8", newline="\n")


def build(output: Path, bash: Path, nsis: Path) -> None:
    require(sys.platform == "win32", "PyInstaller needs a Windows x64 runner; no executable was built.")
    require(sys.version_info[:2] == (3, 13) and struct.calcsize("P") == 8,
            "The build requires x64 CPython 3.13.")
    require(sys.prefix != sys.base_prefix, "Use a fresh build virtual environment from the locked project.")
    require(not output.exists(), f"Output directory already exists: {output}. Choose a new directory.")
    require(bash.name.lower() == "bash.exe" and bash.is_file(), "Pass the absolute Git for Windows bash.exe path.")
    verify_pe_x64(Path(sys.executable))
    version = importlib.metadata.version("freehand-ai")
    require(ENTRY.is_file(), f"Missing {EDITION} entrypoint")
    require(bool(re.fullmatch(r"[0-9]{1,5}(\.[0-9]{1,5}){2}", version)) and
            all(int(part) <= 65535 for part in version.split(".")), "Installer needs a three-part numeric version")
    require(nsis.is_file() and (nsis.parent / "COPYING").is_file(),
            "Use makensis.exe from a complete NSIS distribution (including COPYING).")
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

        def smoke_exe(path: Path) -> None:
            smoke([str(path)], EDITION, version, bash)

        smoke_exe(executable)
        # Setup receives only the verified payload and explicit notices, never the build environment.
        licenses(executable.parent, nsis)
        setup = work / f"{NAME}-setup.exe"
        compile_setup(nsis, RECIPE, executable.parent, setup, version)
        verify_installer_pe(setup)
        verify_setup(setup, executable, EDITION, work, smoke_exe)

        output.mkdir(parents=True)
        shutil.copyfile(setup, output / setup.name)
        sha256 = digest(setup)
        (output / "SHA256SUMS.txt").write_text(f"{sha256}  {setup.name}\n", encoding="ascii", newline="\n")
        print(f"Verified Windows x64 installer: {output / setup.name}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "windows-x64",
                        help="Directory for a verified setup and SHA256 receipt (must not already exist)")
    parser.add_argument("--bash", type=Path, required=True, help="Absolute path of Git for Windows bash.exe")
    parser.add_argument("--nsis", type=Path, required=True, help="Absolute path of NSIS makensis.exe")
    args = parser.parse_args()
    require(args.bash.is_absolute() and args.nsis.is_absolute(), "Pass absolute paths for --bash and --nsis")
    build(args.out.resolve(), args.bash.resolve(), args.nsis.resolve())


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Windows build stopped: {exc}")
