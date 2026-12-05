"""Playlist storage: ordered song lists stored in playlists.json next to workspace jobs/."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from app.models import Playlist


PLAYLISTS_FILENAME = "playlists.json"


def _dedup_ids(job_ids: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for jid in job_ids:
        s = str(jid or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


class PlaylistStore:
    def __init__(self, jobs_root: Path) -> None:
        self.set_jobs_root(jobs_root)

    def set_jobs_root(self, jobs_root: Path) -> None:
        self.jobs_root = Path(jobs_root)

    @property
    def file_path(self) -> Path:
        return self.jobs_root.parent / PLAYLISTS_FILENAME

    def _load_raw(self) -> list[Playlist]:
        path = self.file_path
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            out: list[Playlist] = []
            for item in raw:
                try:
                    pl = Playlist.model_validate(item)
                    pl.job_ids = _dedup_ids(pl.job_ids)
                    out.append(pl)
                except Exception:
                    continue
            return out
        except (OSError, ValueError):
            return []

    def _save_raw(self, items: list[Playlist]) -> None:
        path = self.file_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        payload = [p.model_dump() for p in items]
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def list_playlists(self, valid_job_ids: set[str] | None = None) -> list[Playlist]:
        items = self._load_raw()
        if valid_job_ids is not None:
            dirty = False
            for pl in items:
                filtered = [jid for jid in pl.job_ids if jid in valid_job_ids]
                if filtered != pl.job_ids:
                    pl.job_ids = filtered
                    dirty = True
            if dirty:
                self._save_raw(items)
        return items

    def get_playlist(self, playlist_id: str) -> Playlist:
        for pl in self._load_raw():
            if pl.playlist_id == playlist_id:
                return pl
        raise FileNotFoundError(f"Playlist '{playlist_id}' not found.")

    def create_playlist(self, name: str, job_ids: list[str] | None = None) -> Playlist:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("O nome da playlist não pode ficar vazio.")
        items = self._load_raw()
        pl = Playlist(
            playlist_id=uuid.uuid4().hex[:12],
            name=clean_name[:60],
            created_at=datetime.now(timezone.utc).isoformat(),
            job_ids=_dedup_ids(job_ids or []),
        )
        items.append(pl)
        self._save_raw(items)
        return pl

    def update_playlist(
        self,
        playlist_id: str,
        name: str | None = None,
        job_ids: list[str] | None = None,
    ) -> Playlist:
        items = self._load_raw()
        for pl in items:
            if pl.playlist_id == playlist_id:
                if name is not None:
                    clean_name = name.strip()
                    if not clean_name:
                        raise ValueError("O nome da playlist não pode ficar vazio.")
                    pl.name = clean_name[:60]
                if job_ids is not None:
                    pl.job_ids = _dedup_ids(job_ids)
                self._save_raw(items)
                return pl
        raise FileNotFoundError(f"Playlist '{playlist_id}' not found.")

    def add_job(self, playlist_id: str, job_id: str) -> Playlist:
        items = self._load_raw()
        for pl in items:
            if pl.playlist_id == playlist_id:
                if job_id and job_id not in pl.job_ids:
                    pl.job_ids.append(job_id)
                    self._save_raw(items)
                return pl
        raise FileNotFoundError(f"Playlist '{playlist_id}' not found.")

    def remove_job(self, playlist_id: str, job_id: str) -> Playlist:
        items = self._load_raw()
        for pl in items:
            if pl.playlist_id == playlist_id:
                if job_id in pl.job_ids:
                    pl.job_ids = [j for j in pl.job_ids if j != job_id]
                    self._save_raw(items)
                return pl
        raise FileNotFoundError(f"Playlist '{playlist_id}' not found.")

    def remove_job_everywhere(self, job_id: str) -> None:
        items = self._load_raw()
        dirty = False
        for pl in items:
            if job_id in pl.job_ids:
                pl.job_ids = [j for j in pl.job_ids if j != job_id]
                dirty = True
        if dirty:
            self._save_raw(items)

    def delete_playlist(self, playlist_id: str) -> None:
        items = self._load_raw()
        remaining = [pl for pl in items if pl.playlist_id != playlist_id]
        if len(remaining) == len(items):
            raise FileNotFoundError(f"Playlist '{playlist_id}' not found.")
        self._save_raw(remaining)
