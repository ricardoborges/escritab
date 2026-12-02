import json
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from app.models import FrettedNote, TabParams, TabSlice
from app.pipeline.exporters import export_musicxml
from app.pipeline import rhythm


def _musicxml_to_mock_alphatab(xml_path: Path) -> dict:
    """Parse real MusicXML output from `export_musicxml` into AlphaTab's score + boundsLookup shape."""
    root = ET.parse(xml_path).getroot()
    part = root.find("part")
    assert part is not None

    master_bars = []
    stave_bars = []
    system_bars = []
    cur_num, cur_den = 4, 4
    divisions = 24

    for m_idx, m_el in enumerate(part.findall("measure")):
        attrs = m_el.find("attributes")
        if attrs is not None:
            div_el = attrs.find("divisions")
            if div_el is not None and div_el.text:
                divisions = int(div_el.text)
            time_el = attrs.find("time")
            if time_el is not None:
                cur_num = int(time_el.findtext("beats", "4"))
                cur_den = int(time_el.findtext("beat-type", "4"))
        is_anacrusis = m_el.get("implicit") == "yes"
        master_bars.append({
            "index": m_idx,
            "timeSignatureNumerator": cur_num,
            "timeSignatureDenominator": cur_den,
            "isAnacrusis": is_anacrusis,
        })

        sys_idx = m_idx // 4
        col_idx = m_idx % 4
        bar_x = 40 + col_idx * 200
        bar_y = 20 + sys_idx * 140
        bar_w = 200
        bar_h = 80

        beats_model = []
        beats_bounds = []
        tick_cursor = 0
        note_els = m_el.findall("note")
        for n_idx, n_el in enumerate(note_els):
            is_chord_tone = n_el.find("chord") is not None
            dur_units = int(n_el.findtext("duration", "24"))
            dur_ticks = round(dur_units * 960 / divisions)
            is_rest = n_el.find("rest") is not None
            if is_chord_tone and beats_model:
                beats_model[-1]["notes"].append({})
                continue
            bt_obj = {
                "playbackStart": tick_cursor,
                "playbackDuration": dur_ticks,
                "isRest": is_rest,
                "notes": [] if is_rest else [{}],
            }
            beats_model.append(bt_obj)
            bx = bar_x + 20 + int((tick_cursor / max(1, cur_num * 960)) * (bar_w - 30))
            if is_rest and len(note_els) == 1:
                bx = bar_x + bar_w // 2  # whole-bar rest glyph centered in measure
            beats_bounds.append({
                "beat": bt_obj,
                "onNotesX": bx + 4,
                "visualBounds": {"x": bx, "y": bar_y, "w": 14, "h": bar_h},
                "realBounds": {"x": bx - 4, "y": bar_y, "w": 36, "h": bar_h},
            })
            tick_cursor += dur_ticks

        stave_bars.append({"index": m_idx, "voices": [{"beats": beats_model}]})
        while len(system_bars) <= sys_idx:
            sy = 20 + len(system_bars) * 140
            system_bars.append({
                "visualBounds": {"x": 40, "y": sy, "w": 800, "h": 90},
                "bars": [],
            })
        system_bars[sys_idx]["bars"].append({
            "index": m_idx,
            "isFirstOfLine": col_idx == 0,
            "visualBounds": {"x": bar_x, "y": bar_y, "w": bar_w, "h": bar_h},
            "bars": [{
                "visualBounds": {"x": bar_x, "y": bar_y, "w": bar_w, "h": bar_h},
                "beats": beats_bounds,
            }],
        })

    return {
        "score": {
            "tempo": 120,
            "masterBars": master_bars,
            "tracks": [{"staves": [{"bars": stave_bars}]}],
        },
        "boundsLookup": {
            "staffSystems": system_bars,
        },
    }


def test_tab_sync_served_and_wired_in_index_html(tmp_path: Path):
    client = TestClient(create_app(workspace_root=tmp_path))
    html = client.get("/").text
    assert "/static/tab_sync.js" in html
    assert 'id="mtTabBox"' in html
    assert 'id="mtTabFollowCheck"' in html
    js_res = client.get("/static/tab_sync.js")
    assert js_res.status_code == 200
    assert "TabSync" in js_res.text


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_static_js_syntax_valid():
    root = Path(__file__).resolve().parent.parent / "app" / "static"
    for name in ("tab_sync.js", "app.js", "piano_roll.js", "midi_player.js"):
        proc = subprocess.run(["node", "--check", str(root / name)], capture_output=True, text=True)
        assert proc.returncode == 0, f"{name} syntax error: {proc.stderr}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_beatmap_matches_python_rhythm_across_rubato_and_extrapolation():
    # Variable tempo with pre-roll before beat 0 and post-roll after last beat
    beats = [0.42, 0.89, 1.35, 1.79, 2.31, 2.88, 3.40, 3.92, 4.50]
    py_bmap = rhythm.BeatMap.for_excerpt(beats, bpm=128.0, start=0.0, end=6.0)
    sample_times = [0.0, 0.15, 0.42, 0.65, 1.35, 2.05, 3.14, 4.50, 5.40]
    expected_beats = [float(py_bmap.time_to_beat(t)) for t in sample_times]

    js_path = (Path(__file__).resolve().parent.parent / "app" / "static" / "tab_sync.js").as_posix()
    script = f"""
      const TabSync = require({json.dumps(js_path)});
      const bmap = TabSync.createBeatMap({json.dumps(beats)}, 128.0, 6.0);
      const times = {json.dumps(sample_times)};
      const gotBeats = times.map(t => bmap.timeToBeat(t));
      const roundtrip = gotBeats.map(b => bmap.beatToTime(b));
      console.log(JSON.stringify({{ gotBeats, roundtrip }}));
    """
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout.strip())
    for t, got_b, exp_b, rt_t in zip(sample_times, res["gotBeats"], expected_beats, res["roundtrip"]):
        assert abs(got_b - exp_b) < 1e-6, f"t={t}: {got_b} != {exp_b}"
        assert abs(rt_t - t) < 1e-6, f"roundtrip t={t}: {rt_t}"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_locate_at_time_and_click_seek_with_export_musicxml_and_pickup(tmp_path: Path):
    # Variable-tempo song where beat 0 is at 0.60s and guitar plays a pickup note at 0.30s
    beats = [0.60 + i * 0.50 + (0.04 if i >= 4 else 0.0) for i in range(12)]
    py_bmap = rhythm.BeatMap.for_excerpt(beats, bpm=120.0, start=0.0, end=7.0)
    params = TabParams(tuning="standard_e", max_frets=24, bpm=py_bmap.bpm)

    slices = [
        # Pickup note half a beat before beats[0] -> Measure 0 (implicit anacrusis)
        TabSlice(start=0.35, end=0.58, notes=[FrettedNote(string_idx=0, fret=0, pitch=40, start=0.35, end=0.58, velocity=100)]),
        # Measure 1 beat 1 (at beats[0] = 0.60s)
        TabSlice(start=0.60, end=1.05, notes=[FrettedNote(string_idx=0, fret=3, pitch=43, start=0.60, end=1.05, velocity=100)]),
        # Measure 1 beat 3 (at beats[2] = 1.60s)
        TabSlice(start=1.60, end=2.05, notes=[FrettedNote(string_idx=1, fret=2, pitch=47, start=1.60, end=2.05, velocity=100)]),
        # Measure 3 beat 1 after a full empty Measure 2 rest! (at beats[8] = 4.64s)
        TabSlice(start=4.64, end=5.10, notes=[FrettedNote(string_idx=2, fret=2, pitch=52, start=4.64, end=5.10, velocity=100)]),
    ]
    xml_path = tmp_path / "pickup_song.musicxml"
    export_musicxml(slices, params, xml_path, beats=list(py_bmap.beats))
    mock_at = _musicxml_to_mock_alphatab(xml_path)
    raw_notes = [[sl.start, sl.end, sl.notes[0].pitch, 100] for sl in slices]

    js_path = (Path(__file__).resolve().parent.parent / "app" / "static" / "tab_sync.js").as_posix()
    data_path = tmp_path / "mock_at.json"
    data_path.write_text(json.dumps({"at": mock_at, "beats": beats, "notes": raw_notes}), encoding="utf-8")

    script = f"""
      const fs = require('fs');
      const TabSync = require({json.dumps(js_path)});
      const payload = JSON.parse(fs.readFileSync({json.dumps(data_path.as_posix())}, 'utf8'));
      const bmap = TabSync.createBeatMap(payload.beats, 120, 7.0);
      const idx = TabSync.buildScoreIndex(payload.at.score, payload.at.boundsLookup, bmap, payload.notes);

      const atPickup = TabSync.locateAtTime(idx, 0.40);
      const atBar1Beat1 = TabSync.locateAtTime(idx, 0.62);
      const atBar1Beat3 = TabSync.locateAtTime(idx, 1.65);
      const atRestBarStart = TabSync.locateAtTime(idx, 2.66);
      const atRestBarMid = TabSync.locateAtTime(idx, 3.64);
      const atBar3Beat1 = TabSync.locateAtTime(idx, 4.66);
      const atAfterEnd = TabSync.locateAtTime(idx, 6.90);

      // Click on Measure 3 Beat 1 note X/Y -> should seek right back to ~4.64s!
      const bar3Lay = idx.barLayouts[3];
      const clickSec = TabSync.timeAtPosition(idx, null, bar3Lay.beats[0].noteX, bar3Lay.barRect.y + 10);

      // Scroll target: system 0 at y=20 is visible at scrollTop=0, system 1 at y=160 triggers scroll on small viewport
      const noScroll = TabSync.computeScrollTarget(0, 400, 36, 80);
      const needScroll = TabSync.computeScrollTarget(0, 220, 180, 80);

      console.log(JSON.stringify({{
        hasPickup: idx.hasPickup,
        shiftBeats: idx.shiftBeats,
        atPickup,
        atBar1Beat1,
        atBar1Beat3,
        atRestBarStart,
        atRestBarMid,
        atBar3Beat1,
        atAfterEnd,
        clickSec,
        noScroll,
        needScroll,
      }}));
    """
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    res = json.loads(proc.stdout.strip())

    assert res["hasPickup"] is True
    assert res["shiftBeats"] == 1
    # Pickup measure is mIdx=0, displayBar=0, sounding note highlighted
    assert res["atPickup"]["mIdx"] == 0
    assert res["atPickup"]["displayBar"] == 0
    assert res["atPickup"]["noteBox"] is not None
    # Measure 1 beat 1 -> mIdx=1, displayBar=1, displayBeat=1, noteBox active
    assert res["atBar1Beat1"]["mIdx"] == 1
    assert res["atBar1Beat1"]["displayBar"] == 1
    assert res["atBar1Beat1"]["displayBeat"] == 1
    assert res["atBar1Beat1"]["noteBox"] is not None
    # Measure 1 beat 3 -> mIdx=1, displayBar=1, displayBeat=3, needle moved right
    assert res["atBar1Beat3"]["mIdx"] == 1
    assert res["atBar1Beat3"]["displayBeat"] == 3
    assert res["atBar1Beat3"]["needleX"] > res["atBar1Beat1"]["needleX"]
    # Measure 2 is a whole-bar rest -> noteBox is None, needle glides smoothly across the bar
    assert res["atRestBarStart"]["mIdx"] == 2
    assert res["atRestBarStart"]["noteBox"] is None
    assert res["atRestBarMid"]["needleX"] > res["atRestBarStart"]["needleX"] + 40
    # Measure 3 beat 1 -> mIdx=3, displayBar=3, displayBeat=1, noteBox active
    assert res["atBar3Beat1"]["mIdx"] == 3
    assert res["atBar3Beat1"]["displayBar"] == 3
    assert res["atBar3Beat1"]["displayBeat"] == 1
    assert res["atBar3Beat1"]["noteBox"] is not None
    # After track's final measure -> afterEnd=True, parked at end barline
    assert res["atAfterEnd"]["afterEnd"] is True
    # Click-to-seek on Measure 3 Beat 1 -> lands on beats[8] == 4.64s
    assert abs(res["clickSec"] - 4.64) < 0.02
    # Scroll calculation
    assert res["noScroll"] is None
    assert isinstance(res["needScroll"], int) and res["needScroll"] > 100
