"""Portable recording hints. Never infer lyrics or playback timing from a hit."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import re
import tempfile
import unicodedata

import numpy as np


_HASH = re.compile(r'[a-f0-9]{64}')
_POPCOUNT = np.array([i.bit_count() for i in range(256)], dtype=np.uint8)
_FRAMES = 128  # 4.096 seconds, 32 bits per 32 ms frame (audio_engine)
_LIMIT = 512_000


def _decode(value):
    if not isinstance(value, str) or len(value) > _LIMIT:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        return None
    if len(raw) % 4 or not raw:
        return None
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, 4)


def _field(value):
    if not isinstance(value, str):
        return ''
    value = unicodedata.normalize('NFKC', value).strip()
    if (len(value) > 180 or re.search(r'[\x00-\x1f\\\ud800-\udfff]|://|[A-Za-z]:/|^/|^\.\.?/|^~/|'
                                    r'[\w.-]+@[\w.-]+\.\w+|\b1[3-9]\d{9}\b', value)):
        return ''
    return value


def _metadata(info):
    if not isinstance(info, dict):
        return None
    result = {key: _field(info.get(key)) for key in ('title','singer','album','provider')}
    if not result['title']:
        return None
    source = info.get('id')
    if type(source) not in (int, str):
        source = ''
    result['id'] = source if re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', str(source or '')) else ''
    return result


def _probes(track):
    """Independent excerpts. Ignore low-information silence and repeating clicks."""
    count = min(5, (len(track)-24)//_FRAMES)
    if count < 2:
        return []
    result = []
    for start in np.linspace(12, len(track)-12-_FRAMES, count, dtype=int):
        x = track[start:start+_FRAMES]
        if len(np.unique(x.view('<u4'))) < 56:
            continue
        if _POPCOUNT[x[1:] ^ x[:-1]].mean() < 1.25:
            continue
        if any(_POPCOUNT[x ^ other].mean() < 1.5 for other in result):
            continue
        result.append(x)
    return result


def _locate(reference, query):
    """Sparse scan across all offsets, then verify all 4096 bits near the winner."""
    n = len(reference)-len(query)+1
    if n < 1:
        return None
    query_bytes = query.ravel()
    ref_bytes = reference.ravel()
    cost = np.zeros(n, dtype=np.uint16)
    # 35 sparse observations covering each of the 4 bytes and both endpoints.
    offsets = range(0, len(query_bytes), 15)
    for j in offsets:
        cost += _POPCOUNT[ref_bytes[j:j+n*4:4] ^ query_bytes[j]]
    offset = int(cost.argmin())
    if cost[offset] > len(offsets)*8*.34:
        return None
    best = min((_POPCOUNT[reference[t:t+len(query)] ^ query].mean()/8, t)
               for t in range(max(0,offset-1), min(n,offset+2)))
    return best if best[0] < .288 else None


class Library:
    """Only call remember() for verified metadata. Results are for searching only."""
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self._entries = {}
        self._loaded = False

    def _read(self, path):
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > _LIMIT+4096:
                return
            data = json.loads(path.read_text('utf8'))
            meta = _metadata(data)
            track = _decode(data.get('fp')) if meta else None
            if track is not None:
                self._entries[path.stem] = (meta, track)
        except (OSError, ValueError, RecursionError):
            return

    def remember(self, digest, fp, meta):
        digest = str(digest).lower()
        meta = _metadata(meta)
        track = _decode(fp)
        if not _HASH.fullmatch(digest) or not meta or track is None:
            return False
        old = self._entries.get(digest)
        if old and old[0] == meta and np.array_equal(old[1], track):
            return True
        temp = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', dir=self.directory, delete=False,
                                             encoding='utf8', suffix='.tmp') as f:
                temp = Path(f.name)
                json.dump(dict(meta, fp=fp), f, ensure_ascii=False, separators=(',', ':'))
            temp.replace(self.directory/(digest+'.json'))
        except OSError:
            if temp:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass
            return False
        self._entries[digest] = (meta, track)
        return True

    def lookup(self, digest, fp):
        digest = str(digest).lower()
        query = _decode(fp)
        if query is None or not _HASH.fullmatch(digest):
            return None
        if not self._loaded and digest not in self._entries:
            self._read(self.directory/(digest+'.json'))
        exact = self._entries.get(digest)
        if exact and np.array_equal(exact[1], query):
            return dict(exact[0], match='exact')
        probes = _probes(query)
        if len(probes) < 2:
            return None
        if not self._loaded:
            try:
                for p in self.directory.glob('*.json'):
                    if _HASH.fullmatch(p.stem) and p.stem not in self._entries:
                        self._read(p)
            except OSError:
                return None
            self._loaded = True
        choices = {}
        for meta, reference in self._entries.values():
            hits = []
            for index, probe in enumerate(probes):
                if len(hits) + len(probes) - index < 2:
                    break
                hit = _locate(reference, probe)
                if hit and all(abs(hit[1]-t) >= _FRAMES*.8 for _,t in hits):
                    hits.append(hit)
            if len(hits) < 2:
                continue
            # Multiple encodings of a single song shouldn't dilute its vote.
            key = (meta['title'].casefold(), meta['singer'].casefold())
            score = sum(1-error for error,_ in hits)/len(probes)
            if key not in choices or score > choices[key][0]:
                choices[key] = (score, len(hits), meta)
        ranked = sorted(choices.values(), key=lambda a:a[0], reverse=True)
        if not ranked:
            return None
        score, count, meta = ranked[0]
        if count*2 <= len(probes) or score < .48:
            return None
        if len(ranked) > 1 and (score-ranked[1][0] < .18 or ranked[1][1]*3 >= len(probes)):
            return None
        return dict(meta, match='clip')
