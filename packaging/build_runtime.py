"""Build the app runtime: the signed embeddable Python + the app's packages.

Pure-Python packages are compiled and packed into ONE zip (Lib/packages.zip). This keeps the
installed file count small, which makes the installer and the app start faster (fewer files to
write and for antivirus to scan). Packages that ship DLLs or data files stay in Lib/site-packages.

Run with a full Python 3.12 (the same minor version as the embeddable package):
    python build_runtime.py --embed python-3.12.10-embed-amd64.zip --out build/runtime/python
        [--wheels DIR]  install offline from a wheel folder (otherwise from PyPI)
        [--app PATH]    the bep-assistant project folder or wheel (default: ..)
"""

from __future__ import annotations

import argparse
import compileall
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

SOURCE_ONLY = ["proxy_tools==0.1.0"]   # needed by pywebview; no wheel on PyPI
KEEP_ON_DISK = {"bep_assistant", "webview", "pythonnet", "clr_loader", "cffi", "pypdfium2", "pypdfium2_raw"}


def is_pure(path: Path) -> bool:
    if path.is_file():
        return path.suffix == ".py"
    return all(f.suffix in (".py", ".pyc", ".typed") or "__pycache__" in f.parts
               for f in path.rglob("*") if f.is_file())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--embed", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--wheels")
    ap.add_argument("--app", default=str(Path(__file__).resolve().parent.parent))
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    with zipfile.ZipFile(a.embed) as z:
        z.extractall(out)
    site = out / "Lib" / "site-packages"
    site.mkdir(parents=True)
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-compile",
           "--target", str(site), "--platform", "win_amd64", "--python-version", "3.12", "--only-binary=:all:"]
    if a.wheels:
        cmd += ["--no-index", "--find-links", a.wheels, "bep-assistant", "colorama"]
    else:
        # a few pure-Python dependencies are published only as source: build their wheels first
        extra = out.parent / "extra-wheels"
        extra.mkdir(exist_ok=True)
        subprocess.check_call([sys.executable, "-m", "pip", "wheel", "--disable-pip-version-check", "--no-deps",
                               "-w", str(extra), *SOURCE_ONLY])
        cmd += ["--find-links", str(extra), a.app, "colorama"]
    print("+", " ".join(cmd), flush=True)
    subprocess.check_call(cmd)

    # remove what the app never needs
    for p in list(site.iterdir()):
        if p.name.endswith((".dist-info", ".data")) or p.name in ("bin", "__pycache__"):
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
    for p in site.rglob("tests"):
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)

    # pack pure-Python packages into Lib/packages.zip (compiled .pyc only)
    zpath = out / "Lib" / "packages.zip"
    packed = []
    with zipfile.PyZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED, optimize=1) as zf:
        for p in sorted(site.iterdir()):
            name = p.stem if p.is_file() else p.name
            if name in KEEP_ON_DISK or not is_pure(p):
                continue
            zf.writepy(str(p))
            packed.append(p.name)
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    compileall.compile_dir(str(site), quiet=1, optimize=1, legacy=False)
    compileall.compile_dir(str(site), quiet=1, legacy=False)

    pth = next(out.glob("python3*._pth"))
    pth.write_text(f"{pth.stem.replace('._pth', '')}.zip\n.\nLib\\packages.zip\nLib\\site-packages\n", encoding="ascii")
    files = sum(1 for f in out.rglob("*") if f.is_file())
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"packed into packages.zip: {', '.join(packed)}")
    print(f"runtime: {files} files, {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
