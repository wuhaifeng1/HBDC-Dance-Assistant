"""Recording evidence available before matching the words of a song."""
from functools import lru_cache
import hashlib,json,re
from pathlib import Path
from statistics import median
from full_gaps import _key
from online import _han


@lru_cache(maxsize=1)
def catalogue():
    return json.loads(Path(__file__).with_suffix('.json').read_text('utf8'))


def pulse(a):
    bpm=a.get('bpm') or 0
    beats=a.get('beats') or []
    if not 45<=bpm<=230 or len(beats)<15:return
    step=60/bpm
    if sum(abs(v-u-step)<.08*step for u,v in zip(beats,beats[1:]))<.65*(len(beats)-1):return
    return bpm,a.get('meter') or 4


def inserts(t,a,rows):
    """Hand-timed short spoken lines, only if still absent and unoccupied."""
    from ctc_clock import cues
    from second_pass import validate
    digest=t.get('digest')
    if not digest or digest!=a.get('digest') or t.get('sidecar') or not a.get('embedded'):return []
    text=catalogue()['inserts'].get(digest)
    if not text:return []
    validate(text,a['duration'])
    candidates=cues(text)
    return [r for r in candidates if all(q['end']+.02<=r['start'] or r['end']+.02<=q['start']
                                          for q in rows)]


def prepare(t,a,info,cache=None):
    """Never use fuzzy song metadata to select a file-specific lyric."""
    from recording_match import identify
    from second_pass import validate
    beat=pulse(a)
    if beat:info['pulse']=beat
    digest=t.get('digest')
    entry=catalogue()['charts'].get(digest) if digest and digest==a.get('digest') else None
    if entry and not (t.get('sidecar') or a.get('embedded')) and abs(entry['seconds']-a['duration'])<.06:
        validate(entry['text'],a['duration'])
        # This is the same recording, including all cuts. Preserve its word
        # starts even if the language of the recording is unsupported by ASR.
        t.update(sidecar=entry['text'],chartName=entry['name'])
        t['editionProfile']=dict(mode=entry['mode'],reason=entry['reason'],segments=[],restored=0)
        return
    if a.get('fp'):
        match=identify(info,a)
        if match:
            t['editionProfile']=match
            info['singer']=info.get('singer') or match['singer']
            info['title']=info.get('title') or match['title']
            if match['mode']=='cut':
                info['edited']=True
                from cut_lyrics import apply
                apply(t,a,match,catalogue().get('cutClocks',{}),cache)
            return
    # Metadata-only dance releases provide an arrangement hint. They do not
    # provide word times or permission to use the singer on the lyric sheet.
    if beat:
        for rec in catalogue()['arrangements']:
            if (_key(info['title'])==_key(rec['title']) and info['dance'] in rec['dances']
                    and (not info['singer'] or _key(info['singer']) in _key(rec['singer']))
                    and beat[1]==rec['meter'] and abs(beat[0]-rec['bpm'])<=1
                    and abs(a['duration']-rec['seconds'])<=2):
                t['editionProfile']=dict(mode='variant',segments=[],restored=0,
                    reason=f"{info['dance']}、{beat[0]:.1f} BPM、{a['duration']:.1f} 秒符合 {rec['singer']} 的舞曲版特征。歌手未由音频指纹确认，歌词按本曲实唱定位。")
                return


def plain_clock(text,rec):
    """Only transfer a catalogue's line times for identical full lyrics."""
    if not text or not rec.get('artistMatch') or not rec.get('titleMatch'):return
    s=_han(_key(text))
    stamp=hashlib.sha256(s.encode()).hexdigest()
    item=catalogue()['clocks'].get(stamp)
    if not item or abs((rec.get('duration') or 0)-item['seconds'])>2:return
    offset=0;out=[]
    for ms,length in item['times']:
        out.append(f'[{ms//60000:02}:{ms//1000%60:02}.{ms%1000:03}]'+s[offset:offset+length])
        offset+=length
    if offset==len(s):return '\n'.join(out)


_PART=re.compile(r'^(\[\d+:\d+(?:\.\d+)?\]\s*)([A-Za-z0-9\u3400-\u9fff]{1,9})\s*[：:]\s*',re.M)
def role_labels(labels,singers):
    names=set(re.findall(r'[a-z0-9]+',singers.casefold()))
    for band,members in catalogue()['members'].items():
        if band in names:names.update(members)
    return {x for x in labels if x in names or (not x.isascii() and x in singers)
            or x in ('男','女','合','合唱','齐','齊')}


def voice_text(text,singers):
    # A recurring dialogue prefix that is not a credited vocalist is left alone.
    labels=[m[2].casefold() for m in _PART.finditer(text or '')]
    who=role_labels(labels,singers)
    if len(who)<2 or sum(x in who for x in labels)<4:return text
    return _PART.sub(lambda m:m[1] if m[2].casefold() in who else m[0],text)


def candidate_clocks(records,a):
    """Compare source positions with raw, unprompted observations first."""
    from edition_map import _clock,_pairs,_fit_rate
    from ctc_clock import cues
    from full_gaps import _parse
    if not records or a.get('source')!='asr' or not a.get('lrc'):return records
    voice=_clock(cues(a['lrc']))
    if not voice:return records
    out=list(records)
    beat=pulse(a)
    tolerance=max(.48,min(.8,60/beat[0]*1.25)) if beat else .72
    for j,r in enumerate(records[:12]):
        if not r.get('titleMatch') or r.get('artistConflict') or not r.get('syncedLyrics'):continue
        content=voice_text(r['syncedLyrics'],str(r.get('artistName') or ''))
        src=_parse(content,r.get('trackName') or '')
        source=_clock(src)
        if r.get('artistMatch') and r.get('versionMatch',True):
            from source_priority import direct_clock
            direct=direct_clock(source,voice,a['duration'])
            if direct:
                out[j]=dict(r,positionClock=direct)
                continue
        heads={r['start'] for r in src}
        # With line-timed lyrics only the line starts are observations.
        # Do not let guessed within-line durations drown out the actual times.
        initial={k:[x for x in starts if x in heads] for k,starts in source.items() if len(starts)==1}
        pairs=[(x,ys[0]) for x,ys,_ in _pairs(initial,voice)]
        if len(pairs)<7:
            pairs=[(x,ys[0]) for x,ys,_ in _pairs(source,voice)]
        if len(pairs)<7:continue
        rate=_fit_rate(pairs)
        if not rate:continue
        shift=median(y-rate*x for x,y in pairs)
        good=[y for x,y in pairs if abs(y-rate*x-shift)<=tolerance]
        if len(good)<max(6,.7*len(pairs)) or max(good)-min(good)<.36*a['duration']:continue
        out[j]=dict(r,voiceClock=dict(scale=round(rate,6),offset=round(shift,3),hits=len(good)))
    return out
