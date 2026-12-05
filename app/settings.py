"""Persistent desktop/app settings stored as JSON in app_data_dir()/settings.json."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from app import paths

SETTINGS_FILENAME = "settings.json"


def settings_file() -> Path:
    return paths.app_data_dir() / SETTINGS_FILENAME


def load_raw_settings() -> dict[str, Any]:
    path = settings_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_raw_settings(data: dict[str, Any]) -> None:
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def effective_workspace_dir() -> Path:
    raw = str(load_raw_settings().get("workspace_dir") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return paths.default_workspace_dir()


def effective_jobs_dir() -> Path:
    return effective_workspace_dir() / "jobs"


def effective_models_dir() -> Path:
    env_models = os.environ.get("ESCRITAB_MODELS", "").strip()
    if env_models:
        return Path(env_models).expanduser()
    return effective_workspace_dir() / "models"


def configured_soundfont_dirs() -> list[str]:
    raw = load_raw_settings().get("soundfont_dirs")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        s = str(item or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def effective_soundfont_dirs() -> list[Path]:
    env_sf = os.environ.get("ESCRITAB_SOUNDFONTS")
    if env_sf is not None:
        return [Path(p).expanduser() for p in env_sf.split(os.pathsep) if p.strip()]
    custom = [Path(p).expanduser() for p in configured_soundfont_dirs()]
    defaults = paths.default_soundfont_dirs()
    merged: list[Path] = []
    seen: set[str] = set()
    for p in custom + defaults:
        key = os.path.normcase(str(p))
        if key not in seen:
            seen.add(key)
            merged.append(p)
    return merged


def get_genius_token() -> str | None:
    token = str(load_raw_settings().get("genius_token") or "").strip()
    return token or None


def _mask_token(token: str | None) -> str:
    if not token:
        return ""
    if len(token) <= 8:
        return "••••••••"
    return f"••••••••{token[-4:]}"


def public_settings(genius_effective_token: str | None = None) -> dict[str, Any]:
    raw = load_raw_settings()
    ws_override = str(raw.get("workspace_dir") or "").strip()
    ws_effective = effective_workspace_dir()
    saved_token = str(raw.get("genius_token") or "").strip() or None
    effective_token = genius_effective_token if genius_effective_token is not None else saved_token
    return {
        "workspace_dir": ws_override,
        "effective_workspace_dir": str(ws_effective),
        "default_workspace_dir": str(paths.default_workspace_dir()),
        "soundfont_dirs": configured_soundfont_dirs(),
        "effective_soundfont_dirs": [str(p) for p in effective_soundfont_dirs()],
        "genius_configured": bool(effective_token),
        "genius_from_settings": bool(saved_token),
        "genius_token_hint": _mask_token(effective_token),
        "installed_desktop": paths.is_installed_desktop(),
    }


def update_settings(
    workspace_dir: str | None = None,
    soundfont_dirs: list[str] | None = None,
    genius_token: str | None = None,
) -> dict[str, Any]:
    data = load_raw_settings()
    if workspace_dir is not None:
        cleaned = workspace_dir.strip()
        if cleaned:
            target = Path(cleaned).expanduser()
            (target / "jobs").mkdir(parents=True, exist_ok=True)
            data["workspace_dir"] = str(target)
        else:
            data.pop("workspace_dir", None)
    if soundfont_dirs is not None:
        cleaned_dirs: list[str] = []
        for item in soundfont_dirs:
            s = str(item or "").strip()
            if s and s not in cleaned_dirs:
                cleaned_dirs.append(s)
        if cleaned_dirs:
            data["soundfont_dirs"] = cleaned_dirs
        else:
            data.pop("soundfont_dirs", None)
    if genius_token is not None:
        tok = genius_token.strip()
        if tok:
            data["genius_token"] = tok
        else:
            data.pop("genius_token", None)
    save_raw_settings(data)
    return data
