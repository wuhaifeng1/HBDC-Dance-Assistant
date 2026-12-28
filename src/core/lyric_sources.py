"""Supplement an accepted release with alternate line boundaries and voice roles.

No source can pick the song, replace a local lyric or change the projection
here. All returned times are on the *source* recording, not the dance edit.
"""
from collections import Counter, OrderedDict
from xml.etree import ElementTree as ET
import http.client
import json
import re
import ssl
import time
import urllib.error
import urllib.request

import online as lr
from identity import artist_score, version

_LIMIT = 512 * 1024
_BASE = 'https://raw.githubusercontent.com/amll-dev/amll-ttml-db/refs/heads/main/ncm-lyrics/'
_ID = re.compile(r'[1-9][0-9]{0,15}')
_STAMP = re.compile(r'\[(\d{1,3}):(\d\d)(?:[.,:](\d{1,3}))?\]')
_BAD = re.compile(r'[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]')
_NCM = '网易云音乐'


class Supplement:
    """Per-import, single worker. Only a public numeric catalogue ID leaves."""
    def __init__(self, enabled, timeout=3.5):
        self.enabled = enabled
        self.opener = None
        self.timeout = timeout
        self.cache = OrderedDict()
        self.next = 0.
        self.failures = 0
        self.stats = dict(requests=0, hits=0, found=0, reason='')

    def _read(self, key):
        if self.opener is None:
            self.opener = urllib.request.build_opener(
                lr._TLS(context=ssl.create_default_context()), lr._NoRedirect())
        request = urllib.request.Request(_BASE+key+'.ttml',headers={
            'User-Agent':lr._HEADERS['User-Agent'], 'Accept-Encoding':'identity'})
        with self.opener.open(request,timeout=self.timeout) as stream:
            if stream.status!=200 or stream.headers.get_content_type() not in (
                    'application/octet-stream','application/xml','text/xml','text/plain'):
                raise ValueError('Unexpected TTML response')
            raw = stream.read(_LIMIT+1)
            if len(raw)>_LIMIT:
                raise ValueError('Oversized TTML response')
            return raw.decode('utf-8-sig')

    def lookup(self, ident):
        key = str(ident)
        if not self.enabled or not _ID.fullmatch(key):
            return ''
        if key in self.cache:
            self.stats['hits'] += 1
            self.cache.move_to_end(key)
            return self.cache[key]
        if self.stats['reason']:
            return ''
        delay = self.next-time.monotonic()
        if delay>0:
            time.sleep(delay)
        self.next = time.monotonic()+.75
        self.stats['requests'] += 1
        value = ''
        try:
            value = self._read(key)
            self.failures = 0
        except urllib.error.HTTPError as e:
            e.close()
            if e.code==404:
                self.failures = 0
            elif e.code in (401,403,407,429,503):
                self.stats['reason'] = 'AMLL 补充查询受限，已暂停本次查询'
            else:
                self.failures += 1
        except (OSError,ValueError,http.client.HTTPException):
            self.failures += 1
        if self.failures>=2:
            self.stats['reason'] = 'AMLL 补充查询连续失败，保留原有参考'
        self.cache[key] = value
        if len(self.cache)>32:
            self.cache.popitem(last=False)
        return value


def _require(test):
    if not test:
        raise ValueError('Unsupported lyric source')


def _scalar(raw):
    # Deliberately not a general YAML loader. No custom tags, anchors or aliases.
    if raw.startswith("'"):
        _require(re.fullmatch(r"'(?:[^']|'')*'",raw))
        value=raw[1:-1].replace("''","'")
    elif raw.startswith('"'):
        value=json.loads(raw)
    else:
        _require(raw and raw[0] not in '&*!|>[]{}\x60#%@' and ' #' not in raw and ': ' not in raw)
        value=raw
    _require(len(value)<=1000 and not _BAD.search(value) and '\n' not in value)
    return value


def _document(body):
    """Read Lyricsfile 1.0 data in either LRCLIB's indentless sequence
    layout or the nested two-space form shown in the specification."""
    _require(0<len(body)<=_LIMIT and not _BAD.search(body))
    section = ''
    fields = set()
    metadata, lines = {}, []
    base = wordbase = None
    words = None
    for s in body.lstrip('\ufeff').splitlines():
        if not s.strip() or s.lstrip().startswith('#') or s in ('---','...'):
            continue
        indent = len(s)-len(s.lstrip(' '))
        if section=='plain' and indent:
            continue
        _require(indent<=8 and '\t' not in s and len(s)<4096)
        s=s.strip()
        dash=s.startswith('- ')
        if dash:s=s[2:].lstrip()
        key,sep,value=s.partition(':')
        value=value.strip()
        _require(sep and re.fullmatch('[a-z_]+',key))
        if not dash and not indent:
            _require(key not in fields and key in ('version','metadata','lines','plain'))
            section = key
            fields.add(key)
            if key=='version':
                _require(_scalar(value)=='1.0')
            elif key!='plain':
                _require(not value)
            continue
        if section=='metadata':
            _require(not dash and indent==2 and key not in metadata)
            metadata[key]=_scalar(value)
            continue
        _require(section=='lines')
        if base is None:
            _require(dash and indent in (0,2))
            base=indent
        if dash and indent==base:
            _require(len(lines)<1200)
            lines.append({})
            words=wordbase=None
        if dash and indent>base:
            _require(words is not None and indent-base in (2,4) and len(words)<256)
            if wordbase is None:wordbase=indent
            _require(indent==wordbase)
            words.append({})
        if (dash and indent==base) or (not dash and indent==base+2):
            obj=lines[-1]
        else:
            _require(wordbase is not None and indent==wordbase+(0 if dash else 2))
            obj=words[-1]
        _require(key not in obj)
        if key=='words':
            _require(obj is lines[-1] and value in ('','[]'))
            obj[key]=[]
            words=obj[key] if not value else None
        elif key=='text':
            obj[key]=_scalar(value)
        else:
            _require(key in ('start_ms','end_ms') and re.fullmatch('[0-9]{1,8}',value))
            obj[key]=int(value)/1000.
    _require('version' in fields and lines and metadata.get('offset_ms','0')=='0')
    return metadata,lines


def _row(text,start,end,words,duration,background=False,agent=''):
    _require(0<=start<end<=duration+2 and 0<len(text.strip())<=800 and not _BAD.search(text))
    _require(len(words)<=256)
    prior=start
    for word in words:
        _require(prior<=word['start']<word['end']<=end+.005)
        prior=word['start']
    if words:
        _require(lr._norm(text)==lr._norm(''.join(w['text'] for w in words)))
    return dict(text=text.strip(),start=start,end=end,words=words,background=background,agent=agent)


def _lyricsfile(body,record):
    metadata,lines=_document(body)
    _require(metadata.get('instrumental','false').lower()!='true')
    duration=record['duration']
    if 'duration_ms' in metadata:
        _require(abs(int(metadata['duration_ms'])/1000-duration)<=2.)
    for k,field in [('title','trackName'),('artist','artistName')]:
        _require(lr._norm(metadata[k])==lr._norm(record[field]))
    out=[]
    for i,line in enumerate(lines):
        a=line['start_ms']
        # Empty timed separators mark instrumental gaps in line-only files.
        if not line['text'].strip() and not line.get('words'):continue
        if out:_require(a>=out[-1]['start'])
        seq=line.get('words',[])
        # Missing ends are reference estimates only. Never cut off an explicit
        # release time at the start of another overlapping line.
        nexttime=lines[i+1]['start_ms'] if i+1<len(lines) else duration
        last=seq[-1]['start_ms'] if seq else a
        default=min(nexttime,last+4) if nexttime>last else min(duration,last+.5)
        b=line.get('end_ms',max(default,seq[-1].get('end_ms',0)) if seq else default)
        words=[]
        for j,w in enumerate(seq):
            start=w['start_ms']
            end=w.get('end_ms',seq[j+1]['start_ms'] if j+1<len(seq) else b)
            words.append(dict(text=w['text'],start=start,end=end))
        out.append(_row(line['text'],a,b,words,duration))
    return out


def _clock(value):
    _require(re.fullmatch(r'(?:\d{1,3}:){0,2}\d{1,4}(?:\.\d{1,4})?s?',value))
    seconds=0.
    for part in value.rstrip('s').split(':'):
        seconds=seconds*60+float(part)
    return round(seconds,3)


def _ttml(body,record):
    _require(0<len(body)<=_LIMIT and '<!' not in body and not _BAD.search(body))
    _require(body.count('<')<30000)
    root=ET.fromstring(body)
    _require(root.tag.rsplit('}',1)[-1]=='tt')
    meta={}
    for item in root.findall('./{*}head/{*}metadata/{*}meta'):
        meta.setdefault(item.get('key'),set()).add(item.get('value',''))
    _require(str(record['id']) in meta.get('ncmMusicId',set()))
    if meta.get('musicName'):
        _require(any(lr.title_matches(record['trackName'],s) for s in meta['musicName']))
    if meta.get('artists'):
        # Community submissions often repeat each artist in several scripts.
        aliases=lr._variants(lr._clean('',record['artistName'])[1])
        credits={lr._norm(n) for name in meta['artists'] for n in lr._spellings(name)}
        _require(any(lr._norm(artist) in credits for artist in aliases))
    node=root.find('./{*}body')
    duration=record['duration']
    _require(node is not None and (not node.get('dur') or _clock(node.get('dur'))<=duration+2))
    rows=[]
    ttm='{http://www.w3.org/ns/ttml#metadata}'

    def add(p,background,agent):
        agent=p.get(ttm+'agent',agent)
        _require(len(agent)<=64)
        words=[]
        chunks=[p.text or '']
        for span in p:
            role=span.get(ttm+'role','')
            if role=='x-bg' and not background:
                add(span,True,agent)
            elif not role and span.tag.rsplit('}',1)[-1]=='span':
                # Do not flatten descendants. Translations and romanisations
                # may be nested directly inside a timed syllable.
                value=(span.text or '')+''.join(c.tail or '' for c in span)
                chunks.append(value)
                if value.strip() and span.get('begin') and span.get('end'):
                    words.append(dict(text=value,start=_clock(span.get('begin')),end=_clock(span.get('end'))))
            chunks.append(span.tail or '')
        text=' '.join(''.join(chunks).split())
        if not text:
            return
        if lr._norm(text)!=lr._norm(''.join(w['text'] for w in words)):
            words=[]
        start=_clock(p.get('begin')) if p.get('begin') else min(w['start'] for w in words)
        end=_clock(p.get('end')) if p.get('end') else max(w['end'] for w in words)
        # A parent sometimes starts before the lead because of a pickup
        # in the backing voice. Use its own timed words when available.
        if words:
            start=words[0]['start']
            end=max(w['end'] for w in words)
        rows.append(_row(text,start,end,words,duration,background,agent))
        _require(len(rows)<=1200)

    for p in node.iter():
        if p.tag.rsplit('}',1)[-1]!='p':continue
        role=p.get(ttm+'role','')
        if role in ('','x-bg'):
            add(p,role=='x-bg','')
    return sorted(rows,key=lambda x:(x['start'],x['background']))


def _signature(text):
    return lr._norm(lr._STAMP.sub('',text))


def _similar(a,b):
    # Weighted character shingles tolerate different word/line boundaries
    # and punctuation. A tiny memorised refrain is insufficient on its own.
    if min(len(a),len(b))<32 or min(len(a),len(b))<.62*max(len(a),len(b)):
        return False
    if a==b:return True
    def grams(s):return Counter(s[i:i+4] for i in range(len(s)-3))
    common=grams(a)&grams(b)
    return len(common)>=14 and 2*sum(common.values())>=.75*(len(a)+len(b)-6)


def _same_release(base,other,*,strict_artist=False):
    if any(not (r.get('trackName') and r.get('artistName') and r.get('duration'))
           for r in (base,other)):
        return False
    if abs(base['duration']-other['duration'])>3:return False
    def tags(r):return version(r['trackName']) | version(r.get('albumName'))
    if tags(other)!=tags(base):return False
    artist=artist_score(base['artistName'],other['artistName']) or 0
    if artist<(1. if strict_artist else .72):return False
    x,y=(lr._clean(r['trackName'],r['artistName'])[0] for r in (base,other))
    return lr.title_matches(x,y) or (artist==1. and (
        lr.title_form_match(x,y) or lr.title_form_match(y,x)))


def _timeline(body):
    # Include the actual line boundaries in this key. Two publications may
    # share all the text while assigning different syllables to each line.
    out=[]
    for s in body.splitlines():
        label=_signature(s)
        if label:
            for m in _STAMP.finditer(s):
                out.append((int(m[1])*60000+int(m[2])*1000+int((m[3] or '').ljust(3,'0')),label))
    return tuple(out)


def witnesses(pick,records):
    """Return publication layouts, not independent votes. A second issue
    of the same recording can clarify clipped or differently wrapped lines."""
    if (pick.get('recovery')or{}).get('partialOffset') is None:return []
    base=pick.get('record')or{}
    body=pick.get('fullReference') or ''
    if not body or not base.get('duration') or not base.get('artistMatch') or not base.get('titleMatch'):return []
    original=_signature(body);seen={_timeline(body)}
    out=[]
    for r in records:
        if r.get('provider')==base.get('provider') and str(r.get('id'))==str(base.get('id')):continue
        raw=r.get('syncedLyrics')or''
        if not raw or len(raw)>65000 or not _same_release(base,r) or not _similar(original,_signature(raw)):continue
        layout=_timeline(raw)
        if layout in seen or not 8<=len(layout)<=180:continue
        seen.add(layout);out.append(raw)
        if len(out)>=7:break
    return out


def collect(pick,records,supplement):
    """Keep independent source layouts. Do not treat copies as votes."""
    base=pick.get('record') or {}
    body=pick.get('fullReference') or pick.get('plainReference') or ''
    stats=pick.get('stats') or {}
    if (pick.get('mode')!='online' or not base.get('titleMatch') or not base.get('artistName')
            or not base.get('duration') or not body or not base.get('id')
            or not (base.get('artistMatch') or
                    (stats.get('parts',0)>=2 and stats.get('matched',0)>=24
                     and stats.get('score',0)>=.60))):
        return []
    target=_signature(body)
    layouts={_timeline(body)}
    candidates=[]
    for r in records:
        text=r.get('syncedLyrics') or ''
        if not text or not r.get('id'):continue
        selected=(str(r['id'])==str(base['id']) and r['provider']==base['provider'])
        if selected:
            if text!=body or r.get('duration')!=base['duration']:continue
        elif not _same_release(base,r):
            continue
        if not _similar(target,_signature(text)):continue
        candidates.append((selected,r))
    candidates.sort(key=lambda pair:(not pair[0],not pair[1].get('hasWordSync'),
                                      abs(pair[1]['duration']-base['duration'])))
    sources=[]
    normal={}
    seen=set()
    tried=False
    for selected,r in candidates[:12]:
        info=dict(provider=r['provider'],id=r['id'],selected=selected,sameRelease=True,
                  title=r['trackName'],artist=r['artistName'],duration=r['duration'])
        layout=_timeline(r['syncedLyrics'])
        if not selected:
            if 3<=len(layout)<=1200 and layout not in layouts:
                layouts.add(layout)
                normal[layout]=dict(info,kind='lrc',lrc=r['syncedLyrics'])
        try:
            if r['provider']=='LRCLIB' and r.get('lyricsfile'):
                kind='lrclib'
                rows=_lyricsfile(r['lyricsfile'],r)
                if not any(z['words'] for z in rows) and not any(
                        q['start']<p['end'] for p,q in zip(rows,rows[1:])):
                    continue
            elif (r['provider']==_NCM and not tried and _ID.fullmatch(str(r['id']))
                  and supplement is not None):
                tried=True
                ttml=supplement.lookup(r['id'])
                if not ttml:continue
                kind='amll'
                rows=_ttml(ttml,r)
            else:continue
            _require(3<=len(rows)<=1200 and sum(len(z['words']) for z in rows)<=6000)
            main=lr._norm(''.join(z['text'] for z in rows if not z['background']))
            alltext=lr._norm(''.join(z['text'] for z in rows))
            if not (_similar(target,main) or _similar(target,alltext)):continue
            if kind=='lrclib':
                # A second representation of the same source and same
                # line breaks supplies timing evidence, not an extra vote.
                if layout==tuple((round(z['start']*1000),_signature(z['text'])) for z in rows):
                    normal.pop(layout,None)
            sig=tuple((z['start'],z['end'],z['background'],lr._norm(z['text']),
                       tuple((w['start'],w['end']) for w in z['words'])) for z in rows)
            if sig in seen:continue
            seen.add(sig)
            if kind=='amll':supplement.stats['found']+=1
            sources.append(dict(info,kind=kind,rows=rows))
        except (ValueError,KeyError,TypeError,IndexError,ET.ParseError,OverflowError):
            # A malformed supplement must not discard the accepted release.
            continue
    sources.sort(key=lambda x:(not x['selected'],x['kind']!='amll',
                               -sum(len(r['words']) for r in x['rows'])))
    return (sources[:4]+list(normal.values()))[:5]

