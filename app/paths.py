"""Filesystem paths and subprocess helpers for both local dev and installed desktop mode."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def is_installed_desktop() -> bool:
    """True when launched from an installed desktop bundle rather than a source checkout."""
    if os.environ.get("ESCRITAB_APP_DATA") or os.environ.get("ESCRITAB_DESKTOP_INSTALLED") == "1":
        return True
    # In a normal checkout pyproject.toml sits right above app/
    return not (repo_root() / "pyproject.toml").is_file()


def app_data_dir() -> Path:
    """Writable directory for user settings and (when installed) projects, models, and caches."""
    override = os.environ.get("ESCRITAB_APP_DATA", "").strip()
    if override:
        return Path(override).expanduser()
    if is_installed_desktop():
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        return base / "EscriTab"
    return repo_root() / "workspace"


def default_workspace_dir() -> Path:
    """Default root folder holding jobs/, soundfont_cache/, and models/."""
    if is_installed_desktop():
        return app_data_dir() / "workspace"
    return repo_root() / "workspace"


def default_soundfont_dirs() -> list[Path]:
    """Default SoundFont search folders when ESCRITAB_SOUNDFONTS is not set."""
    dirs: list[Path] = []
    if is_installed_desktop():
        dirs.append(app_data_dir() / "soundfonts")
    repo_sf = repo_root() / "soundfonts"
    if repo_sf not in dirs and (not is_installed_desktop() or repo_sf.exists()):
        dirs.append(repo_sf)
    return dirs


def prepend_bundled_bins() -> None:
    """Expose bundled binaries (ffmpeg, ffprobe) on PATH so librosa/audioread find them."""
    candidates: list[Path] = []
    env_bin = os.environ.get("ESCRITAB_BIN_DIR", "").strip()
    if env_bin:
        candidates.extend(Path(p).expanduser() for p in env_bin.split(os.pathsep) if p.strip())
    candidates.append(repo_root() / "bin")

    current_parts = os.environ.get("PATH", "").split(os.pathsep)
    norm_current = {os.path.normcase(os.path.abspath(p)) for p in current_parts if p}
    to_prepend: list[str] = []
    for folder in candidates:
        if folder.is_dir():
            norm = os.path.normcase(str(folder.resolve()))
            if norm not in norm_current:
                to_prepend.append(str(folder.resolve()))
                norm_current.add(norm)
    if to_prepend:
        os.environ["PATH"] = os.pathsep.join(to_prepend + current_parts)


def no_window_kwargs() -> dict[str, Any]:
    """Prevent child console tools (nvidia-smi, demucs, ffmpeg) from flashing a CMD window on Windows."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}
