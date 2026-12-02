// Synchronizes full-song AlphaTab tablatures (MusicXML) with the MIDI player clock and BeatMap.
// Exposes window.TabSync (and CommonJS module.exports in Node.js for unit tests).
(function (root) {
  "use strict";

  const TICKS_PER_QUARTER = 960;
  const BEAT_EDGE_TOL_S = 0.08;
  const MIN_BEAT_DT_S = 0.15;
  const MAX_BEAT_DT_S = 2.50;

  function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function sanitizeBeats(beats, minTime = -BEAT_EDGE_TOL_S) {
    if (!Array.isArray(beats) || !beats.length) return [];
    const arr = beats
      .map(Number)
      .filter((t) => Number.isFinite(t) && t >= minTime)
      .sort((a, b) => a - b);
    if (!arr.length) return [];
    const kept = [arr[0]];
    for (let i = 1; i < arr.length; i++) {
      if (arr[i] - kept[kept.length - 1] >= MIN_BEAT_DT_S) kept.push(arr[i]);
    }
    if (kept.length < 2) return kept;
    const runs = [[kept[0]]];
    for (let i = 1; i < kept.length; i++) {
      const lastRun = runs[runs.length - 1];
      if (kept[i] - lastRun[lastRun.length - 1] <= MAX_BEAT_DT_S) lastRun.push(kept[i]);
      else runs.push([kept[i]]);
    }
    let best = runs[0];
    for (let i = 1; i < runs.length; i++) {
      if (runs[i].length > best.length) best = runs[i];
    }
    return best;
  }

  function medianDiff(arr) {
    const diffs = [];
    for (let i = 1; i < arr.length; i++) diffs.push(arr[i] - arr[i - 1]);
    diffs.sort((a, b) => a - b);
    const mid = diffs.length >> 1;
    return diffs.length % 2 === 1 ? diffs[mid] : 0.5 * (diffs[mid - 1] + diffs[mid]);
  }

  /**
   * Mirrors Python `rhythm.BeatMap.for_excerpt(beats, bpm, start=0.0, end=duration)`
   * so song seconds map to the exact beat coordinates written into MusicXML by `export_musicxml`.
   */
  function createBeatMap(beats, bpm = 120, duration = 0) {
    const safeBpm = Number.isFinite(Number(bpm)) && Number(bpm) > 20 && Number(bpm) < 360 ? Number(bpm) : 120;
    const dur = Math.max(0, Number(duration) || 0);
    const stepHint = 60 / safeBpm;
    const shifted = Array.isArray(beats)
      ? beats.map(Number).filter((b) => Number.isFinite(b) && b >= -BEAT_EDGE_TOL_S && (dur <= 0 || b <= dur + stepHint * 2))
      : [];
    const clean = sanitizeBeats(shifted, -BEAT_EDGE_TOL_S);

    let pts, stepS, effBpm;
    if (clean.length >= 2 && (dur <= 0 || clean[0] <= dur)) {
      pts = clean;
      stepS = medianDiff(clean);
      effBpm = Math.round((60 / stepS) * 10) / 10;
    } else if (clean.length === 1 && (dur <= 0 || clean[0] <= dur)) {
      pts = [clean[0], clean[0] + stepHint];
      stepS = stepHint;
      effBpm = Math.round(safeBpm * 10) / 10;
    } else {
      pts = [0, stepHint];
      stepS = stepHint;
      effBpm = Math.round(safeBpm * 10) / 10;
    }

    return {
      beats: pts,
      stepS,
      bpm: effBpm,
      timeToBeat(sec) {
        const t = Number(sec) || 0;
        const n = pts.length;
        if (t < pts[0]) return (t - pts[0]) / stepS;
        if (t > pts[n - 1]) return (n - 1) + (t - pts[n - 1]) / stepS;
        let lo = 0, hi = n - 2;
        while (lo < hi) {
          const mid = (lo + hi + 1) >> 1;
          if (pts[mid] <= t) lo = mid;
          else hi = mid - 1;
        }
        const span = pts[lo + 1] - pts[lo];
        return span > 0 ? lo + (t - pts[lo]) / span : lo;
      },
      beatToTime(beat) {
        const b = Number(beat) || 0;
        const n = pts.length;
        if (b < 0) return pts[0] + b * stepS;
        if (b >= n - 1) return pts[n - 1] + (b - (n - 1)) * stepS;
        const idx = Math.max(0, Math.floor(b));
        const frac = b - idx;
        return pts[idx] + frac * (pts[idx + 1] - pts[idx]);
      },
    };
  }

  /** Bar/beat (1-based) on a 4/4 song beat grid when a track's score hasn't been rendered yet. */
  function barBeatAt(beatMap, sec, beatsPerBar = 4) {
    if (!beatMap) return { bar: 1, beat: 1, beforeStart: false };
    const b = beatMap.timeToBeat(sec);
    if (b < 0) {
      const preBeat = ((Math.floor(b) % beatsPerBar) + beatsPerBar) % beatsPerBar + 1;
      return { bar: 0, beat: preBeat, beforeStart: true };
    }
    const whole = Math.floor(b + 1e-9);
    return {
      bar: Math.floor(whole / beatsPerBar) + 1,
      beat: (whole % beatsPerBar) + 1,
      beforeStart: false,
    };
  }

  function findFirstSoundingScoreBeat(score, measures) {
    const track = score && Array.isArray(score.tracks) ? score.tracks[0] : null;
    const stave = track && Array.isArray(track.staves) ? track.staves[0] : null;
    const bars = (stave && stave.bars) || [];
    for (let mIdx = 0; mIdx < bars.length && mIdx < measures.length; mIdx++) {
      const voices = bars[mIdx] && bars[mIdx].voices;
      const beats = (voices && voices[0] && voices[0].beats) || [];
      for (const bt of beats) {
        if (!bt) continue;
        const isRest = bt.isRest !== undefined ? Boolean(bt.isRest) : (Array.isArray(bt.notes) && bt.notes.length === 0);
        if (!isRest) {
          return measures[mIdx].startBeat + (Number(bt.playbackStart) || 0) / TICKS_PER_QUARTER;
        }
      }
    }
    return null;
  }

  /**
   * Builds a fast lookup index combining AlphaTab's `score` timing and `boundsLookup` pixel geometry.
   * Handles anacrusis (pickup) bars and beat-warped timelines cleanly.
   */
  function buildScoreIndex(score, boundsLookup, beatMap, trackNotes) {
    const masterBars = (score && score.masterBars) || [];
    if (!masterBars.length) return null;

    const mb0 = masterBars[0];
    const num0 = Number(mb0.timeSignatureNumerator) || 4;
    const num1 = masterBars.length > 1 ? (Number(masterBars[1].timeSignatureNumerator) || 4) : 4;
    const hasPickup = Boolean(mb0.isAnacrusis) || (masterBars.length > 1 && num0 !== num1);

    const measures = [];
    let curBeat = 0;
    for (let mIdx = 0; mIdx < masterBars.length; mIdx++) {
      const mb = masterBars[mIdx];
      const num = Number(mb.timeSignatureNumerator) || 4;
      const den = Number(mb.timeSignatureDenominator) || 4;
      const beats = num * (4 / den);
      measures.push({
        mIdx,
        beats,
        ticks: Math.round(beats * TICKS_PER_QUARTER),
        startBeat: curBeat,
        endBeat: curBeat + beats,
        displayBar: hasPickup ? mIdx : mIdx + 1,
        isPickup: mIdx === 0 && hasPickup,
      });
      curBeat += beats;
    }

    let shiftBeats = 0;
    if (hasPickup) {
      const pickupBeats = Math.max(1, Math.round(measures[0].beats));
      shiftBeats = pickupBeats;
      const firstScoreBeat = findFirstSoundingScoreBeat(score, measures);
      if (firstScoreBeat !== null && beatMap && Array.isArray(trackNotes) && trackNotes.length) {
        let earliestSec = null;
        for (const n of trackNotes) {
          if (Array.isArray(n) && (Number(n[1]) - Number(n[0])) >= 0.035) {
            const s = Number(n[0]);
            if (Number.isFinite(s) && (earliestSec === null || s < earliestSec)) earliestSec = s;
          }
        }
        if (earliestSec !== null) {
          const rawShift = firstScoreBeat - beatMap.timeToBeat(earliestSec);
          const k = Math.max(0, Math.round((rawShift - pickupBeats) / 4));
          const cand = pickupBeats + 4 * k;
          if (Math.abs(rawShift - cand) < 0.35) shiftBeats = cand;
        }
      }
    }

    const barLayouts = new Array(measures.length).fill(null);
    const systems = (boundsLookup && boundsLookup.staffSystems) || [];
    for (let sysIdx = 0; sysIdx < systems.length; sysIdx++) {
      const sys = systems[sysIdx];
      const sysVb = (sys && (sys.visualBounds || sys.realBounds)) || { x: 0, y: 0, w: 0, h: 0 };
      const mbList = (sys && sys.bars) || [];
      for (const mbb of mbList) {
        if (!mbb || typeof mbb.index !== "number") continue;
        const mIdx = mbb.index;
        if (mIdx < 0 || mIdx >= measures.length) continue;
        const barB = (Array.isArray(mbb.bars) && mbb.bars[0]) || mbb;
        const mbVb = mbb.visualBounds || mbb.realBounds;
        const barVb = (barB && (barB.visualBounds || barB.realBounds)) || mbVb;
        if (!mbVb || !barVb) continue;

        const rawBeats = (barB && Array.isArray(barB.beats) ? barB.beats : []);
        const beats = [];
        for (const bb of rawBeats) {
          const vb = bb && (bb.visualBounds || bb.realBounds);
          if (!vb) continue;
          const rb = bb.realBounds || vb;
          const bt = bb.beat;
          const startTick = bt ? (Number(bt.playbackStart) || 0) : 0;
          const durTick = bt ? Math.max(1, Number(bt.playbackDuration) || 0) : TICKS_PER_QUARTER;
          const isRest = bt
            ? (bt.isRest !== undefined ? Boolean(bt.isRest) : (Array.isArray(bt.notes) && bt.notes.length === 0))
            : true;
          const noteX = typeof bb.onNotesX === "number" && Number.isFinite(bb.onNotesX)
            ? bb.onNotesX
            : vb.x + Math.min(7, vb.w * 0.4);
          beats.push({
            startTick,
            durTick,
            isRest,
            noteX,
            x: vb.x,
            y: vb.y,
            w: vb.w,
            h: vb.h,
            rx: rb.x,
            rw: rb.w,
          });
        }
        beats.sort((a, b) => a.startTick - b.startTick);

        barLayouts[mIdx] = {
          mIdx,
          sysIdx,
          sysY: sysVb.y,
          sysH: sysVb.h,
          isFirstOfLine: Boolean(mbb.isFirstOfLine),
          barRect: { x: mbVb.x, y: barVb.y, w: mbVb.w, h: barVb.h },
          innerX: barVb.x,
          beats,
        };
      }
    }

    return {
      beatMap: beatMap || createBeatMap([], (score && score.tempo) || 120, 0),
      measures,
      barLayouts,
      hasPickup,
      shiftBeats,
      totalBeats: curBeat,
    };
  }

  function findMeasureIndex(measures, beat) {
    let lo = 0, hi = measures.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (measures[mid].startBeat <= beat) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  }

  /**
   * Computes exact bar highlight, active note/beat highlight, and smooth playhead needle X
   * for any song position `sec` (seconds).
   */
  function locateAtTime(index, sec) {
    if (!index || !index.measures.length) return null;
    const songBeat = index.beatMap.timeToBeat(sec);
    const scoreBeat = songBeat + index.shiftBeats;
    const beforeStart = scoreBeat < 0;
    const afterEnd = scoreBeat >= index.totalBeats;
    const clampedBeat = clamp(scoreBeat, 0, Math.max(0, index.totalBeats - 1e-6));

    const mIdx = afterEnd ? index.measures.length - 1 : findMeasureIndex(index.measures, clampedBeat);
    const m = index.measures[mIdx];
    const beatInBar = afterEnd ? m.beats : clamp(clampedBeat - m.startBeat, 0, m.beats);
    const displayBar = m.displayBar;
    const displayBeat = afterEnd ? Math.round(m.beats) : Math.min(Math.max(1, Math.round(m.beats)), Math.floor(beatInBar + 1e-6) + 1);

    const lay = index.barLayouts[mIdx];
    if (!lay) {
      return {
        mIdx,
        sysIdx: -1,
        displayBar,
        displayBeat,
        beforeStart,
        afterEnd,
        activeRest: true,
        barBox: null,
        noteBox: null,
        needleX: 0,
      };
    }

    const barBox = lay.barRect;
    const padLeft = lay.isFirstOfLine ? Math.min(34, barBox.w * 0.25) : Math.min(10, barBox.w * 0.1);
    let needleX = barBox.x + padLeft;
    let noteBox = null;
    let activeRest = true;
    let activeBeatIdx = -1;

    if (afterEnd) {
      needleX = barBox.x + barBox.w;
    } else if (beforeStart) {
      const b0 = lay.beats[0];
      needleX = b0 && !(lay.beats.length === 1 && b0.isRest)
        ? b0.noteX
        : barBox.x + padLeft;
    } else if (!lay.beats.length || (lay.beats.length === 1 && lay.beats[0].isRest)) {
      const startX = lay.beats[0] ? Math.min(lay.beats[0].noteX, barBox.x + padLeft) : barBox.x + padLeft;
      const endX = barBox.x + barBox.w;
      const frac = clamp(beatInBar / Math.max(1, m.beats), 0, 1);
      needleX = startX + (endX - startX) * frac;
    } else {
      const relTick = beatInBar * TICKS_PER_QUARTER;
      const b0 = lay.beats[0];
      if (relTick < b0.startTick) {
        const startX = barBox.x + padLeft;
        const frac = clamp(relTick / Math.max(1, b0.startTick), 0, 1);
        needleX = startX + (b0.noteX - startX) * frac;
      } else {
        let k = 0;
        for (let i = 1; i < lay.beats.length; i++) {
          if (lay.beats[i].startTick <= relTick) k = i;
          else break;
        }
        activeBeatIdx = k;
        const cur = lay.beats[k];
        const nxt = lay.beats[k + 1];
        const startX = cur.noteX;
        const endX = nxt ? Math.max(startX, nxt.noteX) : Math.max(startX, barBox.x + barBox.w - 3);
        const frac = clamp((relTick - cur.startTick) / Math.max(1, cur.durTick), 0, 1);
        needleX = startX + (endX - startX) * frac;
        activeRest = cur.isRest;
        if (!cur.isRest) {
          noteBox = {
            x: cur.x - 3,
            y: barBox.y,
            w: Math.max(10, cur.w + 6),
            h: barBox.h,
          };
        }
      }
    }

    return {
      mIdx,
      activeBeatIdx,
      sysIdx: lay.sysIdx,
      displayBar,
      displayBeat,
      beforeStart,
      afterEnd,
      activeRest,
      barBox,
      noteBox,
      needleX,
    };
  }

  /**
   * Inverse of `locateAtTime`: converts a click coordinate `(x, y)` on the rendered tab surface
   * into song seconds (`sec`) so clicking any measure/note seeks the MIDI player.
   */
  function timeAtPosition(index, boundsLookup, x, y) {
    if (!index || !index.measures.length) return null;
    let scoreBeat = null;

    if (boundsLookup && typeof boundsLookup.getBeatAtPos === "function") {
      const beat = boundsLookup.getBeatAtPos(x, y);
      if (beat && beat.voice && beat.voice.bar && typeof beat.voice.bar.index === "number") {
        const mIdx = beat.voice.bar.index;
        const m = index.measures[mIdx];
        const lay = index.barLayouts[mIdx];
        if (m) {
          const isWholeRest = Boolean(beat.isRest) && (Number(beat.playbackDuration) || 0) >= m.ticks * 0.95;
          if (isWholeRest && lay && lay.barRect.w > 0) {
            const frac = clamp((x - lay.barRect.x) / lay.barRect.w, 0, 0.999);
            scoreBeat = m.startBeat + Math.floor(frac * m.beats);
          } else {
            scoreBeat = m.startBeat + (Number(beat.playbackStart) || 0) / TICKS_PER_QUARTER;
          }
        }
      }
    }

    if (scoreBeat === null) {
      let matched = null;
      for (const lay of index.barLayouts) {
        if (!lay) continue;
        const r = lay.barRect;
        if (x >= r.x && x <= r.x + r.w && y >= r.y - 16 && y <= r.y + r.h + 16) {
          matched = lay;
          break;
        }
      }
      if (!matched) return null;
      const m = index.measures[matched.mIdx];
      if (!matched.beats.length || (matched.beats.length === 1 && matched.beats[0].isRest)) {
        const frac = clamp((x - matched.barRect.x) / Math.max(1, matched.barRect.w), 0, 0.999);
        scoreBeat = m.startBeat + Math.floor(frac * m.beats);
      } else {
        let best = matched.beats[0];
        let bestDist = Math.abs(x - best.noteX);
        for (let i = 1; i < matched.beats.length; i++) {
          const b = matched.beats[i];
          if (x >= b.rx && x <= b.rx + b.rw) {
            best = b;
            break;
          }
          const d = Math.abs(x - b.noteX);
          if (d < bestDist) {
            bestDist = d;
            best = b;
          }
        }
        scoreBeat = m.startBeat + best.startTick / TICKS_PER_QUARTER;
      }
    }

    const songBeat = scoreBeat - index.shiftBeats;
    return Math.max(0, index.beatMap.beatToTime(songBeat));
  }

  /**
   * Computes a new `scrollTop` for `.alphatab-viewport` when the active staff system leaves
   * the comfortable reading zone, or `null` if no scroll is needed.
   */
  function computeScrollTarget(scrollTop, clientHeight, barTopInViewport, barHeight) {
    if (!(clientHeight > 0)) return null;
    const cur = Math.max(0, Number(scrollTop) || 0);
    const top = Number(barTopInViewport) || 0;
    const bottom = top + Math.max(24, Number(barHeight) || 60);
    const marginTop = cur > 4 ? Math.min(44, clientHeight * 0.14) : 0;
    const marginBottom = Math.min(96, clientHeight * 0.26);
    if (top >= cur + marginTop && bottom <= cur + clientHeight - marginBottom) {
      return null;
    }
    const target = Math.max(0, Math.round(top - clientHeight * 0.22));
    return Math.abs(target - cur) < 2 ? null : target;
  }

  const TabSync = {
    TICKS_PER_QUARTER,
    sanitizeBeats,
    createBeatMap,
    barBeatAt,
    buildScoreIndex,
    locateAtTime,
    timeAtPosition,
    computeScrollTarget,
  };

  if (root && typeof root === "object") root.TabSync = TabSync;
  if (typeof module !== "undefined" && module.exports) module.exports = TabSync;
})(typeof window !== "undefined" ? window : globalThis);
