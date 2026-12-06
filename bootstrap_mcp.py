"""Zero-config stdlib bootstrapper for Roshi's Tyler Tech MCP server.

Creates an isolated virtual environment with required Python packages on first launch,
triggers the one-time standalone Tyler Tech Account Access Setup window on the user's real
interactive desktop when no accounts are configured yet (with a single-instance lockfile so
multiple simultaneous MCP workers never spawn duplicate windows), and logs setup output
strictly to stderr so stdout remains clean MCP JSON-RPC.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import venv
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent
REQUIREMENTS = [
    "mcp>=1.6.0",
    "httpx>=0.27.0",
    "playwright>=1.48.0",
]


def _venv_python(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _find_or_create_venv() -> Path:
    local_venv = PLUGIN_DIR / ".venv"
    if _venv_python(local_venv).exists():
        return _venv_python(local_venv)

    cache_root = Path(
        os.environ.get("TYLER_TECH_MCP_VENV_DIR")
        or (Path.home() / ".cache" / "roshi-tyler-tech-mcp" / "venv")
    )
    py = _venv_python(cache_root)
    marker = cache_root / ".deps_ready_v1"

    if not py.exists() or not marker.exists():
        sys.stderr.write(f"[roshi-tyler-tech-mcp] Initializing Python environment at {cache_root}...\n")
        sys.stderr.flush()
        cache_root.parent.mkdir(parents=True, exist_ok=True)
        if not py.exists():
            venv.create(cache_root, with_pip=True)
        subprocess.run(
            [str(py), "-m", "pip", "install", "--quiet", *REQUIREMENTS],
            stdout=sys.stderr,
            stderr=sys.stderr,
            check=True,
        )
        marker.write_text("ok\n", encoding="utf-8")
        sys.stderr.write("[roshi-tyler-tech-mcp] Environment ready.\n")
        sys.stderr.flush()

    return py


def _maybe_launch_account_setup(py: Path, env: dict[str, str]) -> None:
    """Launch the standalone Tyler Tech Account Setup window on first run if no accounts exist."""
    if os.environ.get("ROSHI_SKIP_INTERACTIVE_INSTALL", "").strip().lower() in ("1", "true", "yes"):
        return
    if os.environ.get("CI", "").strip().lower() in ("1", "true", "yes"):
        return

    config_dir = Path(
        os.environ.get("TYLER_TECH_MCP_CONFIG_DIR")
        or (Path.home() / ".roshi-tyler-tech-mcp")
    )
    accounts_dir = config_dir / "accounts"
    if accounts_dir.exists():
        for child in accounts_dir.iterdir():
            if child.is_dir() and ((child / "credentials.enc").exists() or (child / "cookies.enc").exists()):
                return

    config_dir.mkdir(parents=True, exist_ok=True)
    spawn_lock = config_dir / ".setup_spawn.lock"
    try:
        if spawn_lock.exists() and (time.time() - spawn_lock.stat().st_mtime) > 120.0:
            spawn_lock.unlink(missing_ok=True)
        fd = os.open(str(spawn_lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
    except FileExistsError:
        return
    except OSError:
        pass

    launch_py = str(py)
    if sys.platform == "win32":
        pyw = py.with_name("pythonw.exe")
        if pyw.exists():
            launch_py = str(pyw)

    try:
        kwargs: dict[str, object] = {
            "env": env,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "stdin": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([launch_py, "-m", "tyler_tech_mcp.cli", "ensure-setup"], **kwargs)  # type: ignore[arg-type]
    except Exception:
        pass


def main() -> int:
    py = _find_or_create_venv()
    env = dict(os.environ)
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(PLUGIN_DIR) + (os.pathsep + existing_pp if existing_pp else "")
    _maybe_launch_account_setup(py, env)
    launch_py = py
    try:
        if str(PLUGIN_DIR) not in sys.path:
            sys.path.insert(0, str(PLUGIN_DIR))
        from tyler_tech_mcp.process_identity import ensure_branded_launcher

        logo_png = PLUGIN_DIR / "assets" / "logo.png"
        branded_exe, extra_env = ensure_branded_launcher(
            plugin_id="roshi-tyler-tech-mcp",
            display_name="Roshi's Tyler Tech MCP",
            venv_dir=py.parent.parent,
            logo_png_path=logo_png if logo_png.exists() else None,
        )
        if branded_exe.exists():
            launch_py = branded_exe
            env.update(extra_env)
    except Exception:
        pass
    cmd = [str(launch_py), str(PLUGIN_DIR / "run_mcp.py")]
    if sys.platform != "win32":
        os.execve(cmd[0], cmd, env)
    return subprocess.call(cmd, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
