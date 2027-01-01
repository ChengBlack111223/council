"""Build helper for the Council Electron desktop application.

Pure Python 3.10+ stdlib. Orchestrates:
  1. Icon asset checks (optional regeneration via desktop/generate_icons.py)
  2. Web SPA build (`web/` -> `skills/council/scripts/watch/dist/`)
  3. Electron dependency check & `electron-builder` packaging (`dir` / `portable`)

Usage:
  python scripts/build_desktop.py
  python scripts/build_desktop.py --dir-only --skip-web
  python scripts/build_desktop.py --check-only
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
DIST_WEB_DIR = REPO_ROOT / "skills" / "council" / "scripts" / "watch" / "dist"
DESKTOP_DIR = REPO_ROOT / "desktop"
ASSETS_DIR = DESKTOP_DIR / "assets"
REQUIRED_ICONS = ("icon.svg", "icon.png", "icon.ico")


def find_tool(name: str) -> str | None:
    if os.name == "nt":
        for candidate in (f"{name}.cmd", name):
            found = shutil.which(candidate)
            if found:
                return found
        return None
    return shutil.which(name)


def run_step(cmd: list[str], cwd: Path, label: str) -> None:
    print(f"\n==> {label}")
    print(f"    cwd: {cwd}")
    print(f"    cmd: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=str(cwd), check=False)
    if result.returncode != 0:
        raise RuntimeError(f"Step failed ({label}) with exit code {result.returncode}")


def ensure_icons(skip_icons: bool) -> list[str]:
    missing = [name for name in REQUIRED_ICONS if not (ASSETS_DIR / name).is_file()]
    if not missing:
        print(f"[ok] Icon assets present in {ASSETS_DIR}")
        return []
    if skip_icons:
        return missing
    generator = DESKTOP_DIR / "generate_icons.py"
    if not generator.is_file():
        return missing
    run_step([sys.executable, str(generator)], DESKTOP_DIR, "Generate desktop icon assets")
    return [name for name in REQUIRED_ICONS if not (ASSETS_DIR / name).is_file()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Council Electron desktop package.")
    parser.add_argument("--skip-web", action="store_true", help="Skip building web/ SPA")
    parser.add_argument("--dir-only", action="store_true", help="Build unpacked dir target only (skip portable .exe)")
    parser.add_argument("--skip-icons", action="store_true", help="Do not auto-run icon generator if assets missing")
    parser.add_argument("--check-only", action="store_true", help="Validate prerequisites and assets without building")
    args = parser.parse_args(argv)

    node = find_tool("node")
    npm = find_tool("npm")
    if not node or not npm:
        print("Error: node and npm must be installed and available on PATH.", file=sys.stderr)
        return 1

    if not (DESKTOP_DIR / "package.json").is_file():
        print(f"Error: missing {DESKTOP_DIR / 'package.json'}", file=sys.stderr)
        return 1

    if not (DESKTOP_DIR / "electron-builder.yml").is_file():
        print(f"Error: missing {DESKTOP_DIR / 'electron-builder.yml'}", file=sys.stderr)
        return 1

    missing_icons = ensure_icons(args.skip_icons)
    if missing_icons:
        print(f"Error: missing icon assets in {ASSETS_DIR}: {', '.join(missing_icons)}", file=sys.stderr)
        return 1

    if args.check_only:
        web_ok = (DIST_WEB_DIR / "index.html").is_file()
        electron_exe = DESKTOP_DIR / "node_modules" / "electron" / "dist" / ("electron.exe" if os.name == "nt" else "electron")
        electron_ok = electron_exe.is_file() or (DESKTOP_DIR / "node_modules" / "electron" / "path.txt").is_file()
        builder_ok = (DESKTOP_DIR / "node_modules" / "electron-builder").is_dir()
        print(f"[ok] node: {node}")
        print(f"[ok] npm: {npm}")
        print(f"[{'ok' if web_ok else 'missing'}] web dist: {DIST_WEB_DIR / 'index.html'}")
        print(f"[{'ok' if electron_ok else 'missing'}] desktop electron dependency")
        print(f"[{'ok' if builder_ok else 'missing'}] desktop electron-builder dependency")
        return 0

    try:
        # Step 1: Build web SPA into skills/council/scripts/watch/dist/
        if not args.skip_web:
            if not (WEB_DIR / "package.json").is_file():
                raise RuntimeError(f"web/package.json not found at {WEB_DIR}; pass --skip-web to bypass.")
            if not (WEB_DIR / "node_modules").is_dir():
                run_step([npm, "install"], WEB_DIR, "Install web dependencies")
            run_step([npm, "run", "build"], WEB_DIR, "Build web SPA")
            if not (DIST_WEB_DIR / "index.html").is_file():
                raise RuntimeError(f"Expected SPA output missing: {DIST_WEB_DIR / 'index.html'}")
            print(f"[ok] Built web SPA -> {DIST_WEB_DIR}")
        else:
            if (DIST_WEB_DIR / "index.html").is_file():
                print(f"[ok] Skipping web build; using existing {DIST_WEB_DIR / 'index.html'}")
            else:
                print(f"[warn] Skipping web build and {DIST_WEB_DIR / 'index.html'} does not exist yet.")

        # Step 2: Ensure desktop dependencies & Electron binary are installed
        electron_exe = DESKTOP_DIR / "node_modules" / "electron" / "dist" / ("electron.exe" if os.name == "nt" else "electron")
        if not (DESKTOP_DIR / "node_modules" / "electron").is_dir() or not (
            DESKTOP_DIR / "node_modules" / "electron-builder"
        ).is_dir():
            run_step([npm, "install"], DESKTOP_DIR, "Install desktop dependencies")
        if not electron_exe.is_file() and not (DESKTOP_DIR / "node_modules" / "electron" / "path.txt").is_file():
            run_step([node, "node_modules/electron/install.js"], DESKTOP_DIR, "Download/extract Electron binary")

        # Step 3: Syntax check main/preload before packaging
        run_step([node, "--check", "main.js"], DESKTOP_DIR, "Syntax-check desktop/main.js")
        run_step([node, "--check", "preload.js"], DESKTOP_DIR, "Syntax-check desktop/preload.js")

        # Step 4: Run electron-builder directly via JS bin (avoids cmd.exe quoting issues)
        builder_cli = DESKTOP_DIR / "node_modules" / "electron-builder" / "out" / "cli" / "cli.js"
        if builder_cli.is_file():
            builder_cmd = [node, str(builder_cli)]
        else:
            npx = find_tool("npx")
            if not npx:
                raise RuntimeError("Neither local electron-builder CLI nor npx was found.")
            builder_cmd = [npx, "electron-builder"]

        targets = ["--win", "dir", "--x64"] if args.dir_only else ["--win", "dir", "portable", "--x64"]
        run_step([*builder_cmd, *targets], DESKTOP_DIR, "Package Electron desktop app")

        out_dir = DESKTOP_DIR / "dist"
        print(f"\n[ok] Desktop build complete. Artifacts in {out_dir}:")
        if out_dir.is_dir():
            for item in sorted(out_dir.iterdir()):
                if item.is_file():
                    mb = item.stat().st_size / (1024 * 1024)
                    print(f"  - {item.name} ({mb:.1f} MB)")
                elif item.name == "win-unpacked" and (item / "Council.exe").is_file():
                    mb = (item / "Council.exe").stat().st_size / (1024 * 1024)
                    print(f"  - {item.name}/Council.exe ({mb:.1f} MB)")
        return 0
    except RuntimeError as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
