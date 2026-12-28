"""Recover short holes from a synced edition whose clock agrees with this edit.

Only the selected record is used. Reconstructed cues are not ASR observations
and must not become anchors for a later pass or inflate the match score.
"""
import json
import re
import unicodedata
from difflib import SequenceMatcher
from statistics import median


_CREDITS = re.compile(
    r'[:：<>【】]|制作人|演唱者|编曲|作词|作曲|录音|混音|母带|版权|发行|未经授权|'
    r'请勿|禁止翻唱|歌词制作|音乐人|出品人|伴奏|间奏|前奏|尾奏|'
    r'\b(?:producer|written by|mixed by|mastered by|arranged by|copyright|'
    r'composer|lyricist|instrumental|credits|outro|intro)\b', re.I)


def _parse(matcher, raw, seconds):
    if not isinstance(raw, str) or not raw or len(raw) > 100000:
        return []
    # Use the same LRC parser, token boundaries, and offsets as the player.
    js = 'JSON.stringify(parseLyrics(%s,%s,[]))' % (json.dumps(raw), float(seconds))
    parsed = json.loads(matcher.ctx.eval(js))
    lines = parsed['lines']
    if parsed['kind'] == 'plain' or len(lines) > 320:
        return []
    return lines


def _clock(t):
    mins, ms = divmod(round(t * 1000), 60000)
    return f'{mins:02d}:{ms//1000:02d}.{ms%1000:03d}'


def _serialize(lines):
    out = []
    for row in lines:
        words = ''.join('<' + _clock(w['start']) + '>' + w['text'] for w in row['words'])
        out.append('[' + _clock(row['start']) + ']' + words + '<' + _clock(row['end']) + '>')
    return '\n'.join(out)


def _anchors(src, live):
    """Ordered, whole-phrase correspondences, allowing different display wraps."""
    left = ''.join(r['key'] for r in src)
    right = ''.join(r['key'] for r in live)
    if max(len(left), len(right)) > 5400:
        return []
    at = {}
    cursor = 0
    for j, row in enumerate(live):
        at[cursor] = j
        cursor += len(row['key'])
    pairs = {}
    for x, y, n in SequenceMatcher(None, left, right, autojunk=False).get_matching_blocks():
        for d in range(n):
            pairs[x+d] = y+d
    anchors = []
    cursor = 0
    for i, row in enumerate(src):
        key = row['key']
        start = pairs.get(cursor)
        cursor += len(key)
        if len(key) < 3 or start not in at:
            continue
        j = at[start]
        s = ''
        for end in range(j, min(j+4, len(live))):
            s += live[end]['key']
            if s == key or (len(key) >= 5 and len(s) >= .75 * len(key)
                    and SequenceMatcher(None, key, s, autojunk=False).ratio() >= .83):
                if not anchors or anchors[-1][2] < j:
                    anchors.append((i, j, end, row['start'], live[j]['start']))
                break
            if len(s) >= len(key):
                break
    return anchors


def _rate(anchors):
    # Median long-baseline slopes tolerate line jitter. Exclude jumps across
    # excised sections, then check each interval independently below.
    speeds = []
    for k, (_, _, _, x, y) in enumerate(anchors):
        for _, _, _, u, v in anchors[k+1:]:
            if 16 <= u-x <= 95 and .78 <= (v-y)/(u-x) <= 1.26:
                speeds.append((v-y)/(u-x))
    if len(speeds) < 6:
        return None
    speed = median(speeds)
    return 1.0 if abs(speed-1) < .009 else speed


def _cue(row, start, end):
    words = row['words']
    times = [start + (w['start'] - row['start']) / (row['end'] - row['start'])
             * (end-start) for w in words]
    if not times or min(b-a for a, b in zip(times, times[1:] + [end])) < .045:
        return None
    return dict(start=start, end=end,
                words=[dict(text=w['text'], start=t) for w, t in zip(words, times)])


def _sung(row, record):
    """A duet label can occupy the first timed token of a reference line."""
    label = re.match(r'^\s*([\w]{1,10})\s*[:：]\s*', row['text'])
    if not label or label[1].casefold() not in (record.get('artistName') or '').casefold():
        return row
    count = len(label[0])
    words = []
    for w in row['words']:
        word = w['text'][count:]
        count = max(0, count-len(w['text']))
        if word:
            words.append(dict(w, text=word))
    if not words:
        return row
    return dict(row, text=row['text'][label.end():], words=words, start=words[0]['start'])


def _reprise(src, live, i, j, first, stop, times):
    """A long hole needs both an intact repeated passage and internal cues.

    Every existing fragment must occur in order in the proposed passage.
    At least two separated phrases must also match their expected time.
    """
    keys = [s['key'] for s in src]
    passage = keys[i:j]
    if len(passage) < 4 or not any(keys[k:k+j-i] == passage for k in range(i-(j-i)+1)):
        return False
    cursor = i
    hits = []
    for row in live[first:stop]:
        key = row['key']
        if len(key) < 4:
            return False
        k = next((n for n in range(cursor, j) if key in keys[n]), None)
        if k is None:
            return False
        at = times[k] + keys[k].index(key)/len(keys[k]) * (times[k+1]-times[k])
        if abs(at-row['start']) <= .65:
            hits.append(k)
        cursor = k+1
    return len(hits) >= 2 and hits[-1] - hits[0] >= 2


def _repair(t, a, rows, pick, matcher):
    stats = pick.get('stats') or {}
    record = pick.get('record') or {}
    if (pick.get('mode') != 'online' or a.get('source') != 'asr' or t.get('sidecar')
            or a.get('embedded') or not record.get('titleMatch') or not record.get('artistMatch')
            or record.get('artistConflict') or stats.get('parts') != 3
            or stats.get('supported',0) < 4 or stats.get('score', 0) < .72
            or stats.get('coverage', 0) < .68 or stats.get('matched', 0) < 38
            or pick.get('timelineRepair')):
        return pick
    ref = next((r for r in rows if r.get('id') == record.get('id')
                and r.get('provider') == record.get('provider') and r.get('syncedLyrics')), None)
    seconds = a['duration']
    if not ref or not 40 <= seconds <= 600 or not 35 <= (ref.get('duration') or 0) <= 900:
        return pick
    live = _parse(matcher, pick['lrc'], seconds)
    src = _parse(matcher, ref['syncedLyrics'], ref['duration'])
    if min(len(live), len(src)) < 8:
        return pick
    chars = matcher.ctx.eval('chars')
    han = str.maketrans(chars[::2], chars[1::2])
    for line in live + src:
        s = unicodedata.normalize('NFKC', line['text']).casefold().translate(han)
        line['key'] = ''.join(c for c in s if c.isalnum())
    anchors = _anchors(src, live)
    speed = _rate(anchors)
    if (not speed or len(anchors) < 8 or len({src[p[0]]['key'] for p in anchors}) < 6
            or len({int(p[4] * 3 / seconds) for p in anchors}) < 3
            or sum(p[2]-p[1]+1 for p in anchors) < .65*len(live)):
        return pick
    deltas = [y - speed*x for _, _, _, x, y in anchors]
    # A copy of a chorus may have attracted one isolated phrase to the wrong
    # occurrence. Ignore that anchor only when both neighbours agree. No text
    # is discarded here: _reprise must still account for the displaced row.
    keep = [k for k in range(len(anchors))
            if not (0 < k < len(anchors)-1 and abs(deltas[k]-deltas[k-1]) > 1.5
                    and abs(deltas[k-1]-deltas[k+1]) < .5)]
    anchors = [anchors[k] for k in keep]
    deltas = [deltas[k] for k in keep]
    results = []
    matched_duration = abs(ref['duration'] - seconds) < 2.5 and speed == 1
    for k in range(len(anchors)-1):
        old, _, last, x, y = anchors[k]
        j, stop, _, u, v = anchors[k+1]
        i, first = old+1, last+1
        if not 1 <= j-i <= 7 or v-y > 38 or abs(deltas[k]-deltas[k+1]) > .69:
            continue
        local = deltas[max(0,k-4):k+6]
        offset = (deltas[k] + deltas[k+1])/2
        cluster = [z for z in local if abs(z-offset) <= .54]
        if len(cluster) < 4 or abs(median(cluster)-offset) > .37:
            continue
        offset = median(cluster)
        times = {n:src[n]['start'] * speed + offset for n in range(i,j)}
        times[j] = v
        reprise = _reprise(src, live, i, j, first, stop, times) if first < stop else False
        # A fast verse can contain four short lines in less than ten seconds.
        compact=(j-i==4 and v-y<10 and first==stop and len(cluster)>=6
                 and abs(deltas[k]-deltas[k+1])<.35 and stats.get('matched',0)>=120)
        if not reprise and (first < stop or (j-i > 3 and not compact) or (v-y > 27 and not matched_duration)):
            continue
        sung = {n:_sung(src[n], record) for n in range(i,j)}
        if (times[i] < live[last]['end'] - .33 or times[i] < y+.45
                or any(_CREDITS.search(line['text']) or not 2 <= len(line['key']) <= 58
                       or not 1 <= len(line['words']) <= 18 for line in sung.values())):
            continue
        inserted = []
        for n in range(i, j):
            start = max(live[last]['end'], times[n])
            # A long instrumental pause is not part of the preceding line.
            count = len(sung[n]['words'])
            duration = min(times[n+1]-start, max(2.5, count*.76), 8.5)
            if duration < max(.72, count*.085):
                break
            cue = _cue(sung[n], start, start+duration)
            if cue is None:
                break
            inserted.append(cue)
        if len(inserted) == j-i and len(inserted) > stop-first:
            results.append((first, stop, inserted))
    if not results:
        return pick
    for first, stop, inserted in reversed(results):
        live[first:stop] = inserted
    if any(x['end'] > y['start']+.001 for x,y in zip(live,live[1:])) or live[-1]['end'] > seconds+.001:
        return pick
    report = dict(anchors=len(anchors), scale=round(speed,5), added=len(live)-len(pick['lrc'].splitlines()))
    return dict(pick, lrc=_serialize(live), lines=len(live), stats=dict(stats, lines=len(live)),
                timelineRepair=report)


def repair(t, a, rows, pick, matcher):
    """If an optional provider response is malformed, keep the verified result."""
    try:
        return _repair(t, a, rows, pick, matcher)
    except (ValueError, TypeError, KeyError, ArithmeticError, IndexError):
        return pick
