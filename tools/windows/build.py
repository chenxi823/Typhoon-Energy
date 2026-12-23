"""Build the standalone Windows download from a clean interpreter and locked wheels."""

from __future__ import annotations

import argparse
import hashlib
import platform
import shutil
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PYTHON = "3.12.13"


def uv(*args: str | Path) -> None:
    subprocess.run(["uv", *args], cwd=ROOT, check=True)


def archive_group(rel: Path) -> str | None:
    """Group related packages so each portable archive fits in a regular Git blob."""
    top = rel.parts[0].lower()
    if top in {"bin", "share", ".lock"} or top.endswith(".whl"):
        return None
    if {"tests", "test", "__pycache__", ".agents", "benchmarks"} & set(rel.parts):
        return None
    if rel.suffix.lower() in {".pyc", ".pyo", ".lib", ".a", ".pdb", ".pxi", ".pxd", ".pyx"}:
        return None
    if rel.name in {"direct_url.json", "REQUESTED", "INSTALLER", "RECORD"}:
        return None
    if top.startswith("scipy"):
        return "scipy"
    if top.startswith(("numpy", "pandas", "xarray")):
        return "arrays"
    if top.startswith("pyarrow"):
        return "arrow"
    if top.startswith(("netcdf", "h5", "cftime", "zarr", "numcodecs")):
        return "netcdf"
    if top.startswith(("cartopy", "pyproj", "shapely", "matplotlib", "mpl_", "pil", "fonttools")):
        return "maps"
    return "services"


def add(archive: ZipFile, rel: Path, data: bytes) -> None:
    info = ZipInfo(rel.as_posix())
    info.external_attr = 0o100644 << 16
    archive.writestr(info, data, compress_type=ZIP_DEFLATED)


def pack_runtime(base: Path, deps: Path, packages: Path) -> None:
    with ZipFile(packages / "python.zip", "x") as archive:
        for file in sorted(base.rglob("*")):
            rel = file.relative_to(base)
            if not file.is_file() or file.suffix == ".pyc":
                continue
            if rel.parts[0] not in {"Lib", "DLLs"} and file.name not in {
                "python.exe", "python3.dll", "python312.dll", "LICENSE.txt",
                "vcruntime140.dll", "vcruntime140_1.dll",
            }:
                continue
            if {"site-packages", "__pycache__", "ensurepip", "idlelib", "turtledemo",
                "tkinter", "venv", "test"} & set(rel.parts):
                continue
            if file.name.startswith(("_test", "_ctypes_test", "_tkinter", "tcl86", "tk86")):
                continue
            add(archive, rel, file.read_bytes())
        add(archive, Path("python312._pth"), b".\nDLLs\nLib\nLib/site-packages\n")

    with ExitStack() as stack:
        archives: dict[str, ZipFile] = {}
        for file in sorted(deps.rglob("*")):
            rel = file.relative_to(deps)
            group = archive_group(rel)
            if not group or not file.is_file():
                continue
            if group not in archives:
                archives[group] = stack.enter_context(ZipFile(packages / f"{group}.zip", "x"))
            add(archives[group], rel, file.read_bytes())


def build(out: Path) -> None:
    if sys.platform != "win32" or platform.machine().lower() != "amd64":
        raise SystemExit("Run this build on Windows x64.")
    if out.exists() and any(out.iterdir()):
        raise SystemExit("Please choose an empty output directory.")
    packages = out / "packages"
    packages.mkdir(parents=True)
    with TemporaryDirectory(prefix="tc-ocean-") as tmp:
        work = Path(tmp)
        base = work / "python" / f"cpython-{PYTHON}-windows-x86_64-none"
        deps = work / "deps"
        lock = work / "requirements.txt"
        uv("python", "install", PYTHON, "--install-dir", base.parent, "--no-bin", "--no-registry")
        uv("export", "--locked", "--no-dev", "--no-emit-project", "--no-header", "-q", "-o", lock)
        uv("pip", "install", "--python", base / "python.exe", "--target", deps,
           "--no-build", "--require-hashes", "--link-mode", "copy", "-r", lock)
        uv("build", "--wheel", "--no-create-gitignore", "-o", packages)
        pack_runtime(base, deps, packages)

    checksums = []
    for path in sorted(packages.iterdir()):
        if path.stat().st_size >= 50 * 1024**2:
            raise ValueError(f"{path.name} exceeds the 50 MiB packaging target.")
        checksums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n")
    manifest = "".join(checksums)
    (out / "SHA256SUMS").write_text(manifest, encoding="ascii", newline="\n")
    launcher = (HERE / "Start.cmd").read_text(encoding="ascii")
    version = hashlib.sha256(manifest.encode("ascii")).hexdigest()[:12]
    (out / "Start.cmd").write_text(launcher.replace("@BUNDLE@", version), encoding="ascii", newline="\r\n")
    for name in (".gitattributes", ".gitignore"):
        shutil.copyfile(ROOT / name, out / name)
    shutil.copyfile(HERE / "README.md", out / "README.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    build(parser.parse_args().directory.resolve())
