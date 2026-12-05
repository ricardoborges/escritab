import io
from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
import soundfile as sf

from app.main import create_app


def _wav_bytes(freq_hz: float = 220.0, duration_s: float = 1.0, sr: int = 22050) -> bytes:
    t = np.linspace(0, duration_s, int(sr * duration_s), endpoint=False)
    audio = (0.4 * np.sin(2 * np.pi * freq_hz * t)).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV")
    return buf.getvalue()


def _create_song(client: TestClient, name: str, playlist_id: str = "") -> str:
    res = client.post(
        "/api/projects",
        files={"file": (f"{name}.wav", _wav_bytes(), "audio/wav")},
        data={"name": name, "mode": "classic", "is_isolated_stem": "true", "playlist_id": playlist_id},
    )
    assert res.status_code == 200, res.text
    return res.json()["job_id"]


def test_playlist_crud_reordering_and_song_membership(tmp_path: Path):
    client = TestClient(create_app(workspace_root=tmp_path / "jobs"))
    s1 = _create_song(client, "Música 1")
    s2 = _create_song(client, "Música 2")
    s3 = _create_song(client, "Música 3")

    assert client.get("/api/playlists").json() == []

    # Create playlist with initial song
    res_pl = client.post("/api/playlists", json={"name": "Repertório Show", "job_ids": [s1]})
    assert res_pl.status_code == 200, res_pl.text
    pl = res_pl.json()
    pl_id = pl["playlist_id"]
    assert pl["name"] == "Repertório Show"
    assert pl["job_ids"] == [s1]

    # Add songs (deduplicating duplicates)
    pl = client.post(f"/api/playlists/{pl_id}/items", json={"job_id": s2}).json()
    pl = client.post(f"/api/playlists/{pl_id}/items", json={"job_id": s1}).json()
    assert pl["job_ids"] == [s1, s2]

    # Create a new song directly into this playlist (both upload and from-path)
    s4 = _create_song(client, "Música 4", playlist_id=pl_id)
    local_wav = tmp_path / "local.wav"
    local_wav.write_bytes(_wav_bytes())
    s5 = client.post(
        "/api/projects/from-path",
        json={"path": str(local_wav), "name": "Música 5", "is_isolated_stem": True, "playlist_id": pl_id},
    ).json()["job_id"]

    pl = [p for p in client.get("/api/playlists").json() if p["playlist_id"] == pl_id][0]
    assert pl["job_ids"] == [s1, s2, s4, s5]

    # Reorder & rename playlist
    patched = client.patch(
        f"/api/playlists/{pl_id}",
        json={"name": "Setlist Acústico", "job_ids": [s5, s2, s1, s4]},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Setlist Acústico"
    assert patched.json()["job_ids"] == [s5, s2, s1, s4]

    # Remove single song from playlist (song project remains intact)
    after_rem = client.delete(f"/api/playlists/{pl_id}/items/{s2}").json()
    assert after_rem["job_ids"] == [s5, s1, s4]
    assert client.get(f"/api/projects/{s2}").status_code == 200

    # Multi-playlist membership + deleting a project removes it from all playlists
    pl2_id = client.post("/api/playlists", json={"name": "Estudo Solos", "job_ids": [s1, s3]}).json()["playlist_id"]
    client.delete(f"/api/projects/{s1}")

    all_pls = {p["playlist_id"]: p for p in client.get("/api/playlists").json()}
    assert all_pls[pl_id]["job_ids"] == [s5, s4]
    assert all_pls[pl2_id]["job_ids"] == [s3]

    # Deleting a playlist keeps songs intact
    assert client.delete(f"/api/playlists/{pl_id}").status_code == 200
    assert len(client.get("/api/playlists").json()) == 1
    assert client.get(f"/api/projects/{s5}").status_code == 200
