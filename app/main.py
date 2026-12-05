from __future__ import annotations
import mimetypes
from pathlib import Path
import re

# Ensure Windows registries with missing/plain .mjs or .wasm mappings never break AlphaTab / FluidSynth workers
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/wasm", ".wasm")
from typing import Literal
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from urllib.parse import quote
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from app.job_manager import JobManager
from app.playlists import PlaylistStore
import shutil
from app.models import (
    JobMetadata,
    LyricsDraft,
    LyricsRequest,
    LyricsTags,
    MultitrackRequest,
    PartCreate,
    PartGenerate,
    PartUpdate,
    PlaylistCreate,
    PlaylistItemRequest,
    PlaylistUpdate,
    ProjectFromPath,
    ProjectUpdate,
    SeparateRequest,
    SettingsUpdate,
    TUNINGS,
)
from app import paths, projects, qtab, settings
from app.projects import PartError
from app.pipeline import dettato_transcriber, genius, model_downloads
from app.pipeline.stem_separator import separate_stems
from app.system_info import get_compute_info
from app import soundfonts

AUDIO_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a"}


def create_app(workspace_root: Path | str | None = None) -> FastAPI:
    paths.prepend_bundled_bins()
    app = FastAPI(
        title="EscriTab — aprenda a música por partes",
        version="1.0.0",
    )
    dynamic_workspace = workspace_root is None
    manager = JobManager(workspace_root=workspace_root)
    playlist_store = PlaylistStore(manager.workspace_root)
    static_dir = Path(__file__).parent / "static"
    if not static_dir.exists():
        static_dir.mkdir(parents=True, exist_ok=True)

    @app.get("/api/tunings")
    def list_tunings():
        return list(TUNINGS.values())

    @app.get("/api/system")
    def system_info():
        return get_compute_info()

    @app.get("/api/settings")
    def get_app_settings():
        return settings.public_settings(genius_effective_token=genius.get_token())

    @app.put("/api/settings")
    def save_app_settings(req: SettingsUpdate):
        try:
            settings.update_settings(
                workspace_dir=req.workspace_dir,
                soundfont_dirs=req.soundfont_dirs,
                genius_token=req.genius_token,
            )
            if dynamic_workspace:
                manager.set_workspace_root(settings.effective_jobs_dir())
                playlist_store.set_jobs_root(manager.workspace_root)
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"Não foi possível usar essa pasta: {exc}") from exc
        return settings.public_settings(genius_effective_token=genius.get_token())

    @app.get("/api/downloads")
    def model_downloads_status():
        """Model weights being downloaded now (first run of Whisper / Demucs / Dettato...)."""
        return {"downloads": model_downloads.active_downloads()}

    @app.get("/api/soundfonts")
    def list_soundfonts():
        return {
            "dirs": [str(d) for d in soundfonts.soundfont_dirs()],
            "soundfonts": soundfonts.public(soundfonts.list_soundfonts()),
        }

    @app.get("/api/soundfonts/{sf_id}")
    def get_soundfont(sf_id: str):
        path = soundfonts.path_for(sf_id)
        if path is None:
            raise HTTPException(status_code=404, detail="SoundFont não encontrada.")
        cache_dir = manager.workspace_root.parent / "soundfont_cache"
        path = soundfonts.servable_path(path, cache_dir)
        return FileResponse(path=str(path), media_type="application/octet-stream",
                            headers={"Cache-Control": "max-age=86400"})

    def load(project_id: str) -> tuple[JobMetadata, Path]:
        try:
            job = manager.get_job(project_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Projeto não encontrado.") from exc
        return job, manager.get_job_dir(project_id)

    def safe_file(folder: Path, filename: str):
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "", Path(filename).name)
        file_path = folder / safe_name
        if not safe_name or not file_path.is_file():
            raise HTTPException(status_code=404, detail="Arquivo não encontrado.")
        return FileResponse(path=str(file_path), filename=safe_name)

    def part_error(exc: PartError) -> HTTPException:
        return HTTPException(status_code=exc.status, detail=str(exc))

    # ---------- projects ----------

    @app.get("/api/projects")
    def list_projects():
        return [
            {
                "job_id": j.job_id,
                "name": j.name or projects.default_name(j.original_filename),
                "original_filename": j.original_filename,
                "created_at": j.created_at,
                "mode": j.mode,
                "duration": j.duration,
                "parts": [p.name for p in j.parts],
                "has_multitrack": bool(j.multitrack),
                "has_stems": bool(j.stems),
            }
            for j in manager.list_jobs()
        ]

    def _finalize_new_job(
        job: JobMetadata,
        name: str,
        mode: Literal["dettato", "classic"],
        is_isolated_stem: bool,
        playlist_id: str = "",
    ) -> JobMetadata:
        job.mode = mode
        job.name = name.strip()[:80] or projects.default_name(job.original_filename)
        job_dir = manager.get_job_dir(job.job_id)
        try:
            projects.analyze_audio(job, job_dir)
        except Exception as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=f"Não foi possível ler o áudio: {exc}") from exc
        if is_isolated_stem:
            job.stems, job.separation_device = separate_stems(
                input_audio_path=job_dir / job.input_path, job_dir=job_dir, is_isolated_stem=True
            )
        manager.save_job(job)
        if playlist_id.strip():
            try:
                playlist_store.add_job(playlist_id.strip(), job.job_id)
            except FileNotFoundError:
                pass
        return job

    @app.post("/api/projects")
    async def create_project(
        file: UploadFile = File(...),
        name: str = Form(""),
        is_isolated_stem: bool = Form(False),
        mode: Literal["dettato", "classic"] = Form("dettato"),
        playlist_id: str = Form(""),
    ):
        audio_bytes = await file.read()
        if not audio_bytes:
            raise HTTPException(status_code=400, detail="Arquivo de áudio vazio.")
        filename = file.filename or "audio.wav"
        job = manager.create_job(
            original_filename=filename, is_isolated_stem=is_isolated_stem, audio_bytes=audio_bytes
        )
        return _finalize_new_job(
            job, name=name, mode=mode, is_isolated_stem=is_isolated_stem, playlist_id=playlist_id
        )

    @app.post("/api/projects/from-path")
    def create_project_from_path(req: ProjectFromPath):
        """Desktop fast-path: import a local audio file on disk without copying bytes over HTTP."""
        src = Path(req.path).expanduser()
        if not src.is_file():
            raise HTTPException(status_code=404, detail="Arquivo de áudio não encontrado no disco.")
        if src.suffix.lower() not in AUDIO_EXTS:
            raise HTTPException(status_code=400, detail=f"Formato de arquivo não suportado ({src.suffix}).")
        if src.stat().st_size == 0:
            raise HTTPException(status_code=400, detail="Arquivo de áudio vazio.")
        job = manager.create_job_from_file(source_path=src, is_isolated_stem=req.is_isolated_stem)
        return _finalize_new_job(
            job, name=req.name, mode=req.mode, is_isolated_stem=req.is_isolated_stem, playlist_id=req.playlist_id
        )

    # ---------- playlists ----------

    @app.get("/api/playlists")
    def list_playlists():
        valid_ids = {j.job_id for j in manager.list_jobs()}
        return playlist_store.list_playlists(valid_job_ids=valid_ids)

    @app.post("/api/playlists")
    def create_playlist(req: PlaylistCreate):
        valid_ids = {j.job_id for j in manager.list_jobs()}
        filtered_ids = [jid for jid in req.job_ids if jid in valid_ids]
        try:
            return playlist_store.create_playlist(name=req.name, job_ids=filtered_ids)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/playlists/{playlist_id}")
    def update_playlist(playlist_id: str, req: PlaylistUpdate):
        filtered_ids: list[str] | None = None
        if req.job_ids is not None:
            valid_ids = {j.job_id for j in manager.list_jobs()}
            filtered_ids = [jid for jid in req.job_ids if jid in valid_ids]
        try:
            return playlist_store.update_playlist(playlist_id, name=req.name, job_ids=filtered_ids)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Playlist não encontrada.") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/playlists/{playlist_id}/items")
    def add_playlist_item(playlist_id: str, req: PlaylistItemRequest):
        load(req.job_id)  # ensure project exists
        try:
            return playlist_store.add_job(playlist_id, req.job_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Playlist não encontrada.") from exc

    @app.delete("/api/playlists/{playlist_id}/items/{job_id}")
    def remove_playlist_item(playlist_id: str, job_id: str):
        try:
            return playlist_store.remove_job(playlist_id, job_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Playlist não encontrada.") from exc

    @app.delete("/api/playlists/{playlist_id}")
    def delete_playlist(playlist_id: str):
        try:
            playlist_store.delete_playlist(playlist_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Playlist não encontrada.") from exc
        return {"deleted": playlist_id}

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str):
        job, job_dir = load(project_id)
        if projects.ensure_project(job, job_dir):
            manager.save_job(job)
        return job

    @app.patch("/api/projects/{project_id}")
    def update_project(project_id: str, req: ProjectUpdate):
        job, _ = load(project_id)
        if req.name is not None:
            job.name = req.name.strip()
        if req.detected_bpm is not None:
            job.detected_bpm = round(req.detected_bpm, 1)
        manager.save_job(job)
        return job

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: str):
        _, job_dir = load(project_id)
        shutil.rmtree(job_dir, ignore_errors=True)
        playlist_store.remove_job_everywhere(project_id)
        return {"deleted": project_id}

    @app.get("/api/projects/{project_id}/peaks")
    def get_peaks(project_id: str):
        job, job_dir = load(project_id)
        if not (job_dir / projects.PEAKS_FILE).exists():
            projects.analyze_audio(job, job_dir)
            manager.save_job(job)
        return FileResponse(path=str(job_dir / projects.PEAKS_FILE), media_type="application/json")

    @app.get("/api/projects/{project_id}/mix")
    def get_stems_mix(project_id: str, stems: str = ""):
        """The chosen stems played together (stems=bass,guitar), for the player."""
        job, job_dir = load(project_id)
        try:
            path = projects.stems_mix(job, job_dir, [s for s in stems.split(",") if s])
        except PartError as exc:
            raise part_error(exc) from exc
        return FileResponse(path, media_type="audio/wav")

    @app.get("/api/projects/{project_id}/export.qtab")
    def export_qtab(project_id: str, stems: str = "", rate: float = 1.0,
                    start: float | None = None, end: float | None = None, label: str = ""):
        """Backing track + timed chords (and lyrics) for VstCam: [start, end) of the song, the chosen stems
        (empty = original mix), slowed down to `rate` with every time already on that timeline."""
        job, job_dir = load(project_id)
        try:
            data = qtab.build_qtab(job, job_dir, [s for s in stems.split(",") if s], rate, start, end)
        except PartError as exc:
            raise part_error(exc) from exc
        name = qtab.qtab_filename(job, rate, label.strip()[:60])
        ascii_name = name.encode("ascii", "ignore").decode() or "export.qtab"
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"},
        )

    @app.get("/api/projects/{project_id}/files/{filename}")
    def get_project_file(project_id: str, filename: str):
        _, job_dir = load(project_id)
        return safe_file(job_dir, filename)

    # ---------- analysis (once per project) ----------

    @app.post("/api/projects/{project_id}/separate")
    def separate_project_stems(project_id: str, req: SeparateRequest = SeparateRequest()):
        job, job_dir = load(project_id)
        try:
            stems_map, device = separate_stems(
                input_audio_path=job_dir / job.input_path,
                job_dir=job_dir,
                is_isolated_stem=job.is_isolated_stem,
                model_name=req.model,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Falha ao separar stems: {exc}") from exc
        job, _ = load(project_id)
        job.stems = stems_map
        job.separation_device = device
        for cache in job_dir.glob("stem_notes_*.json"):  # new stems: old stem transcriptions are stale
            cache.unlink()
        manager.save_job(job)
        return {"job": job, "device": device}

    @app.post("/api/projects/{project_id}/multitrack")
    def transcribe_full_song(project_id: str, req: MultitrackRequest = MultitrackRequest()):
        """Full-song, multi-instrument MIDI (one track per instrument + drums) with Dettato.

        Runs on the original upload so the drum model gets the full sample rate."""
        job, job_dir = load(project_id)
        if not dettato_transcriber.is_available():
            raise HTTPException(
                status_code=503, detail="Dettato não está instalado. Rode: pip install -r requirements.txt"
            )
        full_midi = job_dir / "full_song.mid"
        try:
            tracks, info = dettato_transcriber.transcribe_multitrack(
                job_dir / job.input_path,
                full_midi,
                split_guitar_roles=req.split_guitar_roles,
                bpm=job.detected_bpm,
                beats=job.beats or None,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Falha na transcrição multi-instrumento: {exc}") from exc
        job, _ = load(project_id)
        job.multitrack = tracks
        job.artifacts["multitrack_midi"] = full_midi.name
        job.artifacts["multitrack_json"] = full_midi.with_suffix(".json").name
        manager.save_job(job)
        return {
            "job": job,
            "default_tab_tracks": dettato_transcriber.default_tab_tracks(tracks),
            "info": info,
        }

    @app.get("/api/projects/{project_id}/multitrack/notes")
    def get_multitrack_notes(project_id: str):
        """Per-track note list of the full-song MIDI for the browser Piano Roll."""
        job, job_dir = load(project_id)
        midi_name = job.artifacts.get("multitrack_midi", "full_song.mid")
        full_midi = job_dir / midi_name
        if not job.multitrack or not full_midi.is_file():
            raise HTTPException(status_code=404, detail="MIDI completo ainda não foi gerado.")
        return dettato_transcriber.multitrack_notes_payload(full_midi, job.multitrack, duration=job.duration)

    @app.get("/api/projects/{project_id}/multitrack/tab/{track_index}")
    def get_multitrack_tab(project_id: str, track_index: int, tuning: str = "standard_e", max_frets: int = 24):
        """MusicXML tab of one track of the full-song MIDI (the MIDI view renders it with AlphaTab)."""
        job, job_dir = load(project_id)
        try:
            path = projects.multitrack_track_tab(job, job_dir, track_index, tuning, max_frets)
        except PartError as exc:
            raise part_error(exc)
        return FileResponse(path, media_type="application/vnd.recordare.musicxml+xml")

    @app.get("/api/projects/{project_id}/harmony")
    def get_harmony(project_id: str):
        """The cached harmony analysis, or null when it has not been run yet."""
        _, job_dir = load(project_id)
        return {"harmony": projects.load_harmony(job_dir)}

    @app.post("/api/projects/{project_id}/harmony")
    def analyze_harmony(project_id: str):
        job, job_dir = load(project_id)
        if projects.ensure_project(job, job_dir):
            manager.save_job(job)
        try:
            result = projects.compute_harmony(job, job_dir)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Falha na análise harmônica: {exc}") from exc
        return {"harmony": result}

    @app.get("/api/lyrics/search")
    def search_lyrics(q: str = "", limit: int = 10):
        """Songs on Genius matching the query (title / artist), for the user to pick one."""
        try:
            return {"results": genius.search(q, limit=min(max(limit, 1), 20))}
        except genius.GeniusError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/lyrics/genius/{song_id}")
    def genius_lyrics(song_id: int):
        """Plain-text lyrics of one Genius song (to fill the lyrics box; nothing is saved)."""
        try:
            return genius.fetch_lyrics(song_id)
        except genius.GeniusError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/lyrics")
    def get_lyrics(project_id: str):
        """Saved lyrics (timed lines) and the chord sheet; nulls when no lyrics were loaded."""
        job, job_dir = load(project_id)
        return projects.lyrics_payload(job, job_dir)

    @app.patch("/api/projects/{project_id}/lyrics/sections")
    def retag_lyrics(project_id: str, req: LyricsTags):
        """New [Verso]/[Refrão] tags on the aligned lyrics: the timing stays, no Whisper run."""
        job, job_dir = load(project_id)
        try:
            projects.retag_project_lyrics(job_dir, req.text)
        except PartError as exc:
            raise part_error(exc) from exc
        return projects.lyrics_payload(job, job_dir)

    @app.put("/api/projects/{project_id}/lyrics/draft")
    def save_lyrics_draft(project_id: str, req: LyricsDraft):
        """Keeps the lyrics text (from Genius, typed, tagged) until it is aligned with the voice."""
        _, job_dir = load(project_id)
        return {"draft": projects.save_lyrics_draft(job_dir, req.text, req.language, req.source)}

    @app.post("/api/projects/{project_id}/lyrics")
    def align_lyrics(project_id: str, req: LyricsRequest):
        job, job_dir = load(project_id)
        if projects.ensure_project(job, job_dir):
            manager.save_job(job)
        try:
            projects.align_project_lyrics(job, job_dir, req.text, req.language, req.model)
        except PartError as exc:
            raise part_error(exc) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Falha ao alinhar a letra: {exc}") from exc
        return projects.lyrics_payload(job, job_dir)

    # ---------- parts ----------

    @app.post("/api/projects/{project_id}/parts")
    def create_part(project_id: str, req: PartCreate):
        job, job_dir = load(project_id)
        changes: list[str] = []
        try:
            if req.fit:
                part, changes = projects.insert_part_fitted(job, job_dir, req.name, req.start, req.end)
            else:
                part = projects.new_part(job, req.name, req.start, req.end)
        except PartError as exc:
            raise part_error(exc) from exc
        manager.save_job(job)
        lyrics_changes = projects.fit_lyrics_to_parts(job, job_dir) if req.fit else []
        return {"job": job, "part": part, "changes": changes + lyrics_changes,
                "lyrics_changed": bool(lyrics_changes)}

    @app.post("/api/projects/{project_id}/parts/from-lyrics")
    def create_parts_from_lyrics(project_id: str, only_intro: bool = False):
        """One part per section of the aligned lyrics ([Verse], [Chorus]... or inferred);
        only_intro=true creates just the intro (start of the song up to the first stanza)."""
        job, job_dir = load(project_id)
        try:
            updated: list = []
            created = projects.parts_from_lyrics(job, job_dir, only_intro=only_intro, updated=updated)
        except PartError as exc:
            raise part_error(exc) from exc
        manager.save_job(job)
        return {"job": job, "created": len(created), "updated": len(updated)}

    @app.patch("/api/projects/{project_id}/parts/{part_id}")
    def update_part(project_id: str, part_id: str, req: PartUpdate):
        job, job_dir = load(project_id)
        lyrics_changes: list[str] = []
        try:
            part = projects.find_part(job, part_id)
            if req.name is not None:
                part.name = req.name.strip()
            if req.start is not None or req.end is not None:
                start, end = projects.check_range(
                    job,
                    part.start if req.start is None else req.start,
                    part.end if req.end is None else req.end,
                )
                if (start, end) != (part.start, part.end):
                    part.start, part.end = start, end
                    projects.clear_outputs(job_dir, part)  # the old tab no longer matches the excerpt
                    job.parts.sort(key=lambda p: (p.start, p.created_at))
                    lyrics_changes = projects.fit_lyrics_to_parts(job, job_dir)
        except PartError as exc:
            raise part_error(exc) from exc
        manager.save_job(job)
        return {"job": job, "part": part, "changes": lyrics_changes, "lyrics_changed": bool(lyrics_changes)}

    @app.delete("/api/projects/{project_id}/parts/{part_id}")
    def delete_part(project_id: str, part_id: str):
        job, job_dir = load(project_id)
        try:
            part = projects.find_part(job, part_id)
        except PartError as exc:
            raise part_error(exc) from exc
        projects.clear_outputs(job_dir, part)
        job.parts.remove(part)
        manager.save_job(job)
        return {"job": job}

    @app.post("/api/projects/{project_id}/parts/{part_id}/generate")
    def generate_part(project_id: str, part_id: str, req: PartGenerate):
        """Transcribe the excerpt (slicing the project's analysis) and build its tab."""
        job, job_dir = load(project_id)
        try:
            part = projects.find_part(job, part_id)
            ascii_tab = projects.generate_part(job, job_dir, part, req.transcription, req.tab)
        except PartError as exc:
            manager.save_job(job)  # outputs may have been cleared
            raise part_error(exc) from exc
        manager.save_job(job)
        return {"job": job, "part": part, "ascii_preview": ascii_tab}

    @app.get("/api/projects/{project_id}/parts/{part_id}/scales")
    def get_part_scales(project_id: str, part_id: str, stem: str | None = None):
        """Scales the excerpt is probably built on (best first), to help figuring a solo out by ear."""
        job, job_dir = load(project_id)
        try:
            part = projects.find_part(job, part_id)
            return projects.part_scales(job, job_dir, part, stem)
        except PartError as exc:
            raise part_error(exc) from exc

    @app.get("/api/projects/{project_id}/parts/{part_id}/files/{filename}")
    def get_part_file(project_id: str, part_id: str, filename: str):
        _, job_dir = load(project_id)
        return safe_file(projects.part_dir(job_dir, part_id), filename)

    @app.get("/", response_class=HTMLResponse)
    def index_page():
        index_file = static_dir / "index.html"
        if not index_file.exists():
            return "<h1>EscriTab Backend Active</h1>"
        html = index_file.read_text(encoding="utf-8")

        # Cache-bust local assets with their mtime, so the browser never pairs a new
        # index.html with a stale app.js/styles.css (missing element -> null errors).
        def versioned(match: re.Match) -> str:
            asset = static_dir / match.group(2)
            if not asset.is_file():
                return match.group(0)
            return f'{match.group(1)}/static/{match.group(2)}?v={int(asset.stat().st_mtime)}"'

        html = re.sub(r'((?:src|href)=")/static/([\w./-]+\.(?:js|css))"', versioned, html)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    return app


app = create_app()
