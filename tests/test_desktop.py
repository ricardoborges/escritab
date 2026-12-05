import io
import json
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient
import numpy as np
import soundfile as sf

from app.main import create_app


def _write_wav(path: Path, freq_hz: float = 220.0, duration_s: float = 1.0, sr: int = 22050) -> None:
    t = np.linspace(0, duration_s, int(sr * duration_s), endpoint=False)
    audio = (0.5 * np.sin(2 * np.pi * freq_hz * t)).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV")
    path.write_bytes(buf.getvalue())


def test_settings_api_persists_workspace_soundfonts_and_genius_token(tmp_path: Path, monkeypatch):
    app_data = tmp_path / "appdata"
    monkeypatch.setenv("ESCRITAB_APP_DATA", str(app_data))
    monkeypatch.delenv("ESCRITAB_SOUNDFONTS", raising=False)
    monkeypatch.delenv("GENIUS_TOKEN_ACCESS", raising=False)

    client = TestClient(create_app())
    initial = client.get("/api/settings").json()
    assert initial["installed_desktop"] is True
    assert initial["workspace_dir"] == ""

    custom_ws = tmp_path / "custom_ws"
    custom_sf = tmp_path / "my_sf2"
    custom_sf.mkdir()

    res = client.put(
        "/api/settings",
        json={
            "workspace_dir": str(custom_ws),
            "soundfont_dirs": [str(custom_sf)],
            "genius_token": "super_secret_token_9876",
        },
    )
    assert res.status_code == 200, res.text
    updated = res.json()
    assert updated["workspace_dir"] == str(custom_ws)
    assert updated["effective_workspace_dir"] == str(custom_ws)
    assert str(custom_sf) in updated["soundfont_dirs"]
    assert updated["genius_configured"] is True
    assert updated["genius_token_hint"].endswith("9876")
    assert "super_secret" not in updated["genius_token_hint"]
    assert (custom_ws / "jobs").is_dir()


def test_create_project_from_local_path(tmp_path: Path):
    client = TestClient(create_app(workspace_root=tmp_path / "jobs"))
    audio_file = tmp_path / "02 - Meu Riff (v2).wav"
    _write_wav(audio_file, duration_s=1.5)

    res = client.post(
        "/api/projects/from-path",
        json={"path": str(audio_file), "is_isolated_stem": True, "mode": "classic"},
    )
    assert res.status_code == 200, res.text
    job = res.json()
    assert job["name"] == "Meu Riff"
    assert abs(job["duration"] - 1.5) < 0.05
    assert "guitar" in job["stems"]

    missing = client.post("/api/projects/from-path", json={"path": str(tmp_path / "missing.wav")})
    assert missing.status_code == 404


def test_offline_vendor_assets_and_mjs_mime_type(tmp_path: Path):
    client = TestClient(create_app(workspace_root=tmp_path / "jobs"))
    html = client.get("/").text
    assert "cdn.jsdelivr.net" not in html
    assert "/static/vendor/alphatab/alphaTab.min.js" in html
    assert "/static/desktop.js" in html

    worker_res = client.get("/static/vendor/alphatab/alphaTab.worker.min.mjs")
    assert worker_res.status_code == 200
    assert "javascript" in worker_res.headers.get("content-type", "")


def test_desktop_sidecar_emits_ready_event_on_ephemeral_port(tmp_path: Path):
    env = dict(**__import__("os").environ)
    env["ESCRITAB_APP_DATA"] = str(tmp_path / "sidecar_data")
    proc = subprocess.Popen(
        [sys.executable, "-m", "app.desktop_server", "--host", "127.0.0.1", "--port", "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        payload = json.loads(line)
        assert payload["event"] == "ready"
        assert payload["port"] > 0
        assert payload["url"].startswith("http://127.0.0.1:")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
