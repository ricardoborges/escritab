from __future__ import annotations
import re
from typing import Literal, Optional
from pydantic import BaseModel, Field


class TuningPreset(BaseModel):
    id: str
    name: str
    pitches: list[int]  # Low string to high string (MIDI note numbers)
    string_names: list[str]  # Low string to high string labels
    is_drop: bool = False


TUNINGS: dict[str, TuningPreset] = {
    "standard_e": TuningPreset(
        id="standard_e",
        name="Standard E (6 cordas - EADGBE)",
        pitches=[40, 45, 50, 55, 59, 64],
        string_names=["E2", "A2", "D3", "G3", "B3", "E4"],
        is_drop=False,
    ),
    "drop_d": TuningPreset(
        id="drop_d",
        name="Drop D (6 cordas - DADGBE)",
        pitches=[38, 45, 50, 55, 59, 64],
        string_names=["D2", "A2", "D3", "G3", "B3", "E4"],
        is_drop=True,
    ),
    "eb_standard": TuningPreset(
        id="eb_standard",
        name="Eb Standard / Meio Tom Abaixo (6 cordas)",
        pitches=[39, 44, 49, 54, 58, 63],
        string_names=["Eb2", "Ab2", "Db3", "Gb3", "Bb3", "Eb4"],
        is_drop=False,
    ),
    "d_standard": TuningPreset(
        id="d_standard",
        name="D Standard (6 cordas - DGCFAD)",
        pitches=[38, 43, 48, 53, 57, 62],
        string_names=["D2", "G2", "C3", "F3", "A3", "D4"],
        is_drop=False,
    ),
    "drop_c": TuningPreset(
        id="drop_c",
        name="Drop C (6 cordas - CGCFAD)",
        pitches=[36, 43, 48, 53, 57, 62],
        string_names=["C2", "G2", "C3", "F3", "A3", "D4"],
        is_drop=True,
    ),
    "drop_b": TuningPreset(
        id="drop_b",
        name="Drop B (6 cordas - B F# B E G# C#)",
        pitches=[35, 42, 47, 52, 56, 61],
        string_names=["B1", "F#2", "B2", "E3", "G#3", "C#4"],
        is_drop=True,
    ),
    "seven_standard": TuningPreset(
        id="seven_standard",
        name="7 Cordas Standard (BEADGBE)",
        pitches=[35, 40, 45, 50, 55, 59, 64],
        string_names=["B1", "E2", "A2", "D3", "G3", "B3", "E4"],
        is_drop=False,
    ),
    "seven_drop_a": TuningPreset(
        id="seven_drop_a",
        name="7 Cordas Drop A (AEADGBE)",
        pitches=[33, 40, 45, 50, 55, 59, 64],
        string_names=["A1", "E2", "A2", "D3", "G3", "B3", "E4"],
        is_drop=True,
    ),
}


def _bass_preset(guitar: TuningPreset) -> TuningPreset:
    """4-string bass an octave below the guitar's 4 lowest strings (standard E -> E1 A1 D2 G2)."""
    six = guitar.pitches[-6:]
    pitches = [p - 12 for p in six[:4]]
    names = [re.sub(r"(\d+)$", lambda m: str(int(m.group(1)) - 1), n) for n in guitar.string_names[-6:][:4]]
    letters = " ".join(re.sub(r"\d", "", n) for n in names)
    return TuningPreset(
        id=f"bass_{guitar.id}", name=f"Baixo 4 cordas ({letters})",
        pitches=pitches, string_names=names, is_drop=guitar.is_drop,
    )


# Not offered in the guitar tuning picker: used for the bass tracks of the full-song MIDI.
BASS_TUNINGS: dict[str, TuningPreset] = {f"bass_{k}": _bass_preset(v) for k, v in TUNINGS.items()}


def tuning_preset(tuning_id: str) -> TuningPreset:
    """Guitar or bass preset by id (unknown ids fall back to standard E)."""
    return TUNINGS.get(tuning_id) or BASS_TUNINGS.get(tuning_id) or TUNINGS["standard_e"]


def bass_tuning_id(guitar_tuning_id: str) -> str:
    return f"bass_{guitar_tuning_id}" if guitar_tuning_id in TUNINGS else "bass_standard_e"


class TranscriptionParams(BaseModel):
    # "dettato": multi-instrument neural transcriber (default); "basic_pitch": legacy single-stem model;
    # "lead": monophonic pitch tracker (CREPE) for solos and single-note riffs
    engine: Literal["dettato", "basic_pitch", "lead"] = "dettato"
    # "stem": transcribe the selected Demucs stem(s); "multitrack": reuse tracks of the full-song Dettato MIDI
    source: Literal["stem", "multitrack"] = "stem"
    # multitrack only: indices of the full-song MIDI tracks to put on the tab (empty = every guitar track)
    track_indices: list[int] = Field(default_factory=list)
    stem: str = "guitar"
    bandpass_enabled: bool = True
    lowcut_hz: float = 75.0
    highcut_hz: float = 5500.0
    noise_gate_db: float = -45.0
    onset_threshold: float = Field(default=0.5, ge=0.1, le=0.95)
    frame_threshold: float = Field(default=0.3, ge=0.1, le=0.9)
    minimum_note_length_ms: float = Field(default=60.0, ge=15.0, le=300.0)
    # lead engine: minimum CREPE periodicity (0-1) for a frame to count as a played note
    voicing_threshold: float = Field(default=0.45, ge=0.1, le=0.95)
    # lead engine: scale of the solo ("<root pc>:<type>", e.g. "11:minor_pentatonic"); ambiguous
    # pitches are rounded to its notes. None = no scale bias
    scale: Optional[str] = Field(default=None, max_length=40)
    # keep one note at a time (solos / single-note riffs): drops ghost notes polyphonic models add
    monophonic: bool = False
    suppress_harmonics: bool = True
    harmonic_velocity_ratio: float = Field(default=0.75, ge=0.2, le=1.0)
    quantize_grid: Optional[Literal["off", "1/16", "1/32"]] = "off"
    tuning: str = "standard_e"
    max_frets: int = 24
    bpm: float = 120.0


class TabParams(BaseModel):
    tuning: str = "standard_e"
    max_frets: int = Field(default=24, ge=12, le=27)
    fret_preference: Literal["auto", "low", "mid", "high"] = "auto"
    bpm: float = Field(default=120.0, gt=20.0, lt=320.0)


class NoteEvent(BaseModel):
    pitch: int
    start: float
    end: float
    velocity: int = 80
    bend: float = 0.0  # semitones the note is bent up to after the attack (0 = plain note)


class FrettedNote(BaseModel):
    string_idx: int  # 0 = lowest pitched string (e.g. E2), N-1 = highest string (e.g. E4)
    fret: int
    pitch: int
    start: float
    end: float
    velocity: int = 80
    bend: float = 0.0


class TabSlice(BaseModel):
    start: float
    end: float
    notes: list[FrettedNote]


class MultitrackRequest(BaseModel):
    # split each guitar track into "Base" (rhythm) and "Solo/Riff" (lead) tracks
    split_guitar_roles: bool = True


class SeparateRequest(BaseModel):
    # "roformer_htdemucs_6s": BS-RoFormer removes the vocals, then htdemucs_6s splits the instrumental
    model: Literal["roformer_htdemucs_6s", "htdemucs_6s", "htdemucs"] = "htdemucs_6s"


class MidiTrackInfo(BaseModel):
    index: int  # instrument position inside the multi-track MIDI file
    name: str
    program: Optional[int] = None  # General MIDI program 0-127 (None for drums)
    is_drum: bool = False
    is_guitar: bool = False
    # "rhythm" / "lead": halves of a guitar track split by musical role;
    # "lead_candidate": a non-guitar track that plays like a lead guitar (often a mis-named solo)
    role: Optional[Literal["rhythm", "lead", "lead_candidate"]] = None
    note_count: int = 0
    lowest_note: Optional[str] = None
    highest_note: Optional[str] = None


class Part(BaseModel):
    """A named excerpt of the song ("Intro", "Riff", "Solo"...) with its own MIDI and tab."""
    part_id: str
    name: str
    start: float  # seconds in the original audio
    end: float
    created_at: str
    transcription_params: Optional[TranscriptionParams] = None
    tab_params: Optional[TabParams] = None
    artifacts: dict[str, str] = Field(default_factory=dict)  # files inside parts/<part_id>/
    stats: dict[str, int | float | str] = Field(default_factory=dict)


class PartCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    start: float = Field(ge=0.0)
    end: float = Field(gt=0.0)
    fit: bool = False  # trim / split the parts it overlaps so the timeline has no overlaps


class PartUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    start: Optional[float] = Field(default=None, ge=0.0)
    end: Optional[float] = Field(default=None, gt=0.0)


class PartGenerate(BaseModel):
    transcription: TranscriptionParams
    tab: TabParams


class LyricsDraft(BaseModel):
    """Lyrics text kept in the project before (or between) alignments; empty text deletes it."""
    text: str = Field(default="", max_length=30000)
    language: Optional[str] = Field(default=None, max_length=8)
    source: Optional[str] = Field(default=None, max_length=300)  # e.g. "Genius: Title · Artist"


class LyricsTags(BaseModel):
    """The aligned lyrics' text with new [Section] tags (the words must stay the same)."""
    text: str = Field(min_length=1, max_length=30000)


class LyricsRequest(BaseModel):
    """Pasted lyrics to align to the vocals; empty text = keep what Whisper hears (a draft)."""
    text: str = Field(default="", max_length=30000)
    language: Optional[Literal["pt", "en", "es", "fr", "it", "de", "ja"]] = None  # None = detect
    model: Literal["turbo", "medium", "small"] = "turbo"


class ProjectUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    detected_bpm: Optional[float] = Field(default=None, gt=20.0, lt=320.0)


class ProjectFromPath(BaseModel):
    """Desktop fast-path: import a local audio file on disk without multipart HTTP upload."""
    path: str = Field(min_length=1, max_length=1024)
    name: str = Field(default="", max_length=80)
    is_isolated_stem: bool = False
    mode: Literal["dettato", "classic"] = "dettato"
    playlist_id: str = Field(default="", max_length=40)


class Playlist(BaseModel):
    playlist_id: str
    name: str = Field(min_length=1, max_length=60)
    created_at: str
    job_ids: list[str] = Field(default_factory=list)


class PlaylistCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    job_ids: list[str] = Field(default_factory=list)


class PlaylistUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=60)
    job_ids: Optional[list[str]] = None


class PlaylistItemRequest(BaseModel):
    job_id: str = Field(min_length=1, max_length=40)


class SettingsUpdate(BaseModel):
    workspace_dir: Optional[str] = Field(default=None, max_length=1024)
    soundfont_dirs: Optional[list[str]] = None
    genius_token: Optional[str] = Field(default=None, max_length=512)


class JobMetadata(BaseModel):
    """A project: one song, analysed once (full-song Dettato MIDI and/or Demucs stems), split into parts."""
    job_id: str
    created_at: str
    original_filename: str
    input_path: str
    name: str = ""
    # analysis chosen when the project was created: "dettato" (whole song) or "classic" (Demucs first)
    mode: Literal["dettato", "classic"] = "classic"
    is_isolated_stem: bool = False
    detected_bpm: float = 120.0
    duration: float = 0.0
    beats: list[float] = Field(default_factory=list)  # beat times (s), used to snap part edges
    separation_device: Optional[str] = None
    stems: dict[str, str] = Field(default_factory=dict)
    artifacts: dict[str, str] = Field(default_factory=dict)  # project-level files (full-song MIDI...)
    multitrack: list[MidiTrackInfo] = Field(default_factory=list)
    parts: list[Part] = Field(default_factory=list)
    # legacy single-tab sessions (before parts existed); migrated into a "Música inteira" part
    selected_stem: Optional[str] = None
    transcription_params: Optional[TranscriptionParams] = None
    tab_params: Optional[TabParams] = None
    stats: dict[str, int | float | str] = Field(default_factory=dict)
