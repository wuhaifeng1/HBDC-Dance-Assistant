"""Recompute one linked recording, without reading lyrics or analysis caches."""
from math import isfinite
from pathlib import Path

import beat_strength
import full_rhythm


STRENGTH_FIELDS = ('beatLevels', 'accents', 'kickStrength', 'strengthVersion')
TIMELINE_FIELDS = ('beatMeters', 'beatLinks', 'countLayers')
RHYTHM_FIELDS = STRENGTH_FIELDS + (
    'beats', 'meter', 'downbeat', 'bpm', 'beatPositions', 'beatConfidence',
    'downbeats', 'beatEngine', 'beatVersion', 'beatRepair',
)


def compute(path, song, strength_only, cancel):
    """Return replacement fields and, only for a fresh grid, its complete audit.

    The caller verifies recording identity first. It replaces the selected
    fields, including clearing any obsolete optional beatRepair record.
    """
    cancel()
    path = Path(path)
    duration = float(song['duration'])
    if not isfinite(duration) or duration <= 0:
        raise ValueError('原曲时长无效，请选择完整处理。')
    if strength_only:
        # Deliberately ignore every previous grade, bar label and model logit.
        audio = full_rhythm.decode(path, duration)
        cancel()
        data = beat_strength.analyze(audio, song['beats'])
        cancel()
        return {k: data[k] for k in STRENGTH_FIELDS}, None

    import audio_engine
    import beat_repair

    # Share the real first pass but drop its audio buffers immediately. Do
    # not reuse a cache hit or import the caller's earlier beat measurements.
    raw = audio_engine._analyze_rhythm(path, song['dance'])[0]
    cancel()
    if raw['duration'] != duration:
        raise ValueError('原曲时长与播放器记录不一致，请选择完整处理。')
    if raw.get('beatWarning') or (song.get('beatEngine') == 'beat-this'
                                  and raw['beatEngine'] != 'beat-this'):
        raise ValueError('Beat This! 未能可靠检测节拍，已保留原播放器。')
    if not raw['beats'] and song['beats']:
        raise ValueError('未能重新找到拍点，已保留原播放器。')
    repaired = beat_repair.repair(raw, path, song['dance'])
    cancel()
    checked = full_rhythm.verify(repaired, path, song['dance'])
    cancel()
    review = checked['fullRhythm']
    if not review['complete'] or review['beats'] != len(checked['beats']):
        raise ValueError('节拍核查未完成，已保留原播放器。')
    fields = {k: checked[k] for k in RHYTHM_FIELDS if k != 'beatRepair' or k in checked}
    fields.update({k:checked[k] for k in TIMELINE_FIELDS if k in checked})
    return fields, review
