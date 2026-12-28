"""Optional NetEase Cloud Music and KuGou lookups for dance edits.

Only public song metadata is sent. No signup, private credentials or audio.
Responses and KuGou's per-result download parameters are memory-only.
An exact duration is not required. The caller verifies lyrics against the edit.
"""
from __future__ import annotations

import base64
import collections
import http.client
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from online import (_TLS, _NoRedirect, _norm, _safe, _variants, _clean, _duration,
                    _spellings, title_matches, title_forms, title_form_match,
                    _META, script_score)

_NAMES = {'ne': '网易云音乐', 'kg': '酷狗音乐', 'ap':'iTunes 曲名索引'}
_ROUTES = {
    'ap_titles': 'https://itunes.apple.com/search',
    'ne_search': 'https://music.163.com/api/search/get',
    'ne_lyrics': 'https://music.163.com/api/song/lyric',
    'kg_search': 'https://songsearch.kugou.com/song_search_v2',
    'kg_find': 'https://lyrics.kugou.com/search',
    'kg_lyrics': 'https://lyrics.kugou.com/download',
}
_LOCK = threading.RLock()
_SERVICE_LOCKS = {p:threading.Lock() for p in _NAMES}
_CACHE = collections.OrderedDict()
_LAST_CALL = collections.defaultdict(float)
_FAILURES = collections.Counter()
_BLOCKED = set()
_STATE = {'requests':0, 'hits':0, 'message':'', 'ne':0, 'kg':0, 'ap':0}
_ENABLED = True
_TIMEOUT = 4.0
_OPENERS = {}
_MAX = 1500000
_TAG = re.compile(r'\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\]')

def configure(enabled=True,timeout=4):
    global _ENABLED, _TIMEOUT
    with _SERVICE_LOCKS['ne'],_SERVICE_LOCKS['kg'],_SERVICE_LOCKS['ap'],_LOCK:
        _ENABLED = bool(enabled)
        _TIMEOUT = max(.5, min(8.,float(timeout)))
        _CACHE.clear()
        _STATE.update(requests=0,hits=0,message='',ne=0,kg=0,ap=0)
        _FAILURES.clear()
        _BLOCKED.clear()

def status():
    with _LOCK:
        return dict(_STATE, blocked=sorted(_BLOCKED))

def _read(route, params):
    p=route[:2]
    # Serialize traffic for a single service, including rate-limit waits.
    # A slow request should not hold up another service or the status UI.
    with _SERVICE_LOCKS[p]:
        if not _ENABLED or p in _BLOCKED:
            return {}
        url=_ROUTES[route]+'?'+urllib.parse.urlencode(params)
        with _LOCK:
            if url in _CACHE:
                _STATE['hits']+=1
                _CACHE.move_to_end(url)
                return _CACHE[url]
        wait=_LAST_CALL[p]+.66-time.monotonic()
        if wait>0:time.sleep(wait)
        _LAST_CALL[p]=time.monotonic()
        with _LOCK:
            _STATE['requests']+=1
            _STATE[p]+=1
        try:
            if p not in _OPENERS:
                _OPENERS[p]=urllib.request.build_opener(_TLS(context=ssl.create_default_context()),_NoRedirect())
            req=urllib.request.Request(url,headers={'User-Agent':'YunhuoDance/2.0 (http://127.0.0.1/)','Accept':'application/json','Accept-Encoding':'identity'})
            with _OPENERS[p].open(req,timeout=_TIMEOUT) as r:
                if r.status!=200:raise ValueError()
                b=r.read(_MAX+1)
            if len(b)>_MAX:raise ValueError()
            data=json.loads(b)
            if not isinstance(data,dict):raise ValueError()
            if p=='ap' and isinstance(data.get('results'),list):
                data={'code':200,'results':data['results'][:5]}
            code=str(data.get('code',data.get('status','')))
            if code in {'401','403','407','429','-460','503'}:
                with _LOCK:
                    _BLOCKED.add(p)
                    _STATE['message']=_NAMES[p]+'暂不可用，已停止查询'
                return {}
            if code not in {'200','1'}:
                return {}
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (401,403,407,429,503) or 300<=e.code<400:
                with _LOCK:_BLOCKED.add(p)
            elif e.code==404:return {}
            else:_FAILURES[p]+=1
        except (OSError,http.client.HTTPException,ValueError,RecursionError):
            _FAILURES[p]+=1
        else:
            _FAILURES[p]=0
            # Never cache transient lyric access parameters.
            if route not in ('kg_find','kg_lyrics'):
                with _LOCK:
                    _CACHE[url]=data
                    if len(_CACHE)>56:_CACHE.popitem(last=False)
            return data
        with _LOCK:
            if _FAILURES[p]>=2:_BLOCKED.add(p)
            _STATE['message']=_NAMES[p]+('暂不可用，已停止查询' if p in _BLOCKED else '查询失败')
        return {}

def _txt(x):
    return ' '.join(x.split())[:256] if isinstance(x,str) else ''

def _rows(p,q):
    if p=='ne':
        d=_read('ne_search',dict(s=q,type=1,offset=0,limit=16))
        raw=d['result'].get('songs') if isinstance(d.get('result'),dict) else []
    else:
        d=_read('kg_search',dict(keyword=q,page=1,pagesize=16,format='json'))
        raw=d['data'].get('lists') if isinstance(d.get('data'),dict) else []
    if not isinstance(raw,list):return
    for row in raw[:16]:
        if not isinstance(row,dict):continue
        if p=='ne':
            ident=str(row.get('id',''))
            title=_txt(row.get('name'))
            credits=row.get('artists')
            if not isinstance(credits,list):continue
            artist='、'.join(_txt(a.get('name')) for a in credits if isinstance(a,dict))
            album=_txt(row['album'].get('name')) if isinstance(row.get('album'),dict) else ''
            try:seconds=_duration(float(row.get('duration') or 0)/1000)
            except (TypeError,ValueError,OverflowError):continue
            link='https://music.163.com/song?id='+ident
            file_hash=''
        else:
            ident=str(row.get('MixSongID') or row.get('ID') or '')
            title,artist,album=(_txt(row.get(k)) for k in ('SongName','SingerName','AlbumName'))
            seconds=_duration(row.get('Duration'))
            file_hash=_txt(row.get('FileHash'))
            if not re.fullmatch('[0-9a-fA-F]{32}',file_hash):continue
            link='https://www.kugou.com/song/#hash='+file_hash
            if re.fullmatch('[0-9]{1,18}',str(row.get('AlbumID'))):link+='&album_id='+str(row['AlbumID'])
        if not re.fullmatch('[1-9][0-9]{0,15}',ident) or not title:continue
        if re.search(r'伴奏|纯音乐|instrumental|off vocal|karaoke',title,re.I):continue
        yield dict(provider=_NAMES[p],id=int(ident),trackName=title,artistName=artist,albumName=album,
                   duration=seconds,url=link,_hash=file_hash,hasWordSync=False,instrumental=False)

def _lyrics(p,r,h):
    if p=='ne':
        data=_read('ne_lyrics',dict(id=r['id'],lv=1,kv=1,tv=-1))
        if data.get('nolyric') or data.get('uncollected'):return ''
        return (data.get('lrc') or {}).get('lyric') or ''
    data=_read('kg_find',dict(ver=1,keyword=r['trackName'],duration=round(r['duration']*1000),hash=h))
    for x in (data.get('candidates') or [])[:5]:
        if not isinstance(x,dict):continue
        key=x.get('accesskey')
        code=str(x.get('id',''))
        if not isinstance(key,str) or not 1<=len(key)<=256 or not re.fullmatch('[0-9]{1,16}',code):continue
        if _norm(_txt(x.get('song'))) != _norm(r['trackName']):continue
        if _norm(_txt(x.get('singer'))) != _norm(r['artistName']):continue
        data=_read('kg_lyrics',dict(ver=1,id=code,accesskey=key,fmt='lrc',charset='utf8'))
        if str(data.get('fmt')).lower()!='lrc' or str(data.get('id',code))!=code:return ''
        return base64.b64decode(data.get('content',''),validate=True).decode('utf-8-sig')
    return ''

def _rank(r,title,artists,album,sec):
    track,people=_clean(r['trackName'],r['artistName'])
    want,got=_norm(title),_norm(track)
    if not want or not got:return ()
    same=title_matches(title,track)
    people={_norm(name) for name in _variants(people)}
    def artist_ok(alias):
        name=_norm(alias)
        # An artist entry can combine Chinese and Latin names without a separator.
        return name in people or len(name)>=2 and any(re.search(r'[\u3400-\u9fff]',x)
                  and re.search('[a-z]',x) and (x.startswith(name) or x.endswith(name)) for x in people)
    match=sum(any(artist_ok(a) for a in _variants([person])) for person in artists)
    if not same and not (match and (title_form_match(title,track) or
            len(want)>1 and got.startswith(want) and len(got)-len(want)<=12)):
        return ()
    r['artistMatch']=bool(match)
    r['albumMatch']=bool(album and _norm(album)==_norm(r['albumName']))
    d=abs(r['duration']-sec) if r['duration'] and sec else 9999
    return (match,same,r['albumMatch'],d<=5,r['duration']>=sec-8,-d)

def _alternate(title,singer,seconds):
    """A catalog translation is only a search term. Never trust its timing."""
    def titles(region):
        data=_read('ap_titles',dict(country=region,term=title+' '+singer,entity='song',limit=5))
        return [x for x in data.get('results',[]) if isinstance(x,dict) and x.get('kind')=='song'
                and isinstance(x.get('artistId'),int) and x['artistId']>0
                and isinstance(x.get('trackTimeMillis'),int) and x['trackTimeMillis']>0]
    first=[x for x in titles('hk') if _norm(_txt(x.get('trackName')))==_norm(title)
           and _norm(_txt(x.get('artistName')))==_norm(singer)
           and seconds-5 <= x['trackTimeMillis']/1000 <= seconds*1.67]
    if not first:return
    other=titles('us')
    pairs={(_txt(y.get('trackName')),x['trackTimeMillis']) for x in first for y in other
           if x['artistId']==y['artistId'] and abs(x['trackTimeMillis']-y['trackTimeMillis'])<=350
           and x.get('trackNumber')==y.get('trackNumber') and x.get('discNumber')==y.get('discNumber')}
    if len(pairs)!=1:return
    alt,ms=pairs.pop()
    if len(alt)<=85 and re.search('[a-zA-Z]',alt) and not re.search(r'[\u3400-\u9fff]',alt):
        return title+' ('+alt+')',ms

def bilingual(title,singer,duration):
    """Fallback for a bilingual release omitted by ordinary title search."""
    title,artists=_clean(title,singer)
    if (not _ENABLED or 'kg' in _BLOCKED or len(artists)!=1 or not 35<=duration<=600
        or not re.search(r'[\u3400-\u9fff]',title) or len(title)>75 or not 1<=len(artists[0])<=55):return []
    singer=artists[0]
    pair=_alternate(title,singer,duration)
    if not pair:return []
    alias,ms=pair
    d=_read('kg_find',dict(ver=1,keyword=singer+' - '+alias,duration=round(duration*1000)))
    for hit in (d.get('candidates') or [])[:5]:
        if not isinstance(hit,dict):continue
        k=hit.get('accesskey');code=str(hit.get('id',''))
        if not isinstance(k,str) or not 1<=len(k)<=256 or not re.fullmatch('[1-9][0-9]{0,15}',code):continue
        if _norm(_txt(hit.get('song')))!=_norm(alias) or _norm(_txt(hit.get('singer')))!=_norm(singer):continue
        if not isinstance(hit.get('duration'),(int,float)) or abs(hit['duration']-ms)>1500:continue
        item=_read('kg_lyrics',dict(ver=1,id=code,accesskey=k,fmt='lrc',charset='utf8'))
        if str(item.get('id'))!=code or item.get('fmt')!='lrc':continue
        try:text=base64.b64decode(item.get('content',''),validate=True).decode('utf-8-sig')
        except (ValueError,TypeError):continue
        if not 5<=len(text)<=50000 or len(_TAG.findall(text))<2:continue
        return [dict(provider=_NAMES['kg'],id=int(code),trackName=alias,artistName=singer,albumName='',
            duration=hit['duration']/1000,url='https://www.kugou.com/yy/html/search.html#searchKey='+urllib.parse.quote(alias),
            hasWordSync=False,instrumental=False,syncedLyrics=text,synced=True,plainLyrics=_TAG.sub('',text))]
    return []

def lookup(title,singer,album='',duration=0,limit=3,providers=('ne','kg'),wanted='',tags=None):
    """Bound each service separately, then reserve space for distinct sources.

    Keep copies across providers for attribution. Within a service a second
    publication counts only if the text, voice, version or timeline differs.
    """
    if not _ENABLED or limit<=0:return []
    from identity import version
    if tags is None:tags=version(title)
    title,artists=_clean(title,singer)
    if not _norm(title) or len(title)>120 or _META.search(title):return []
    album=_safe(album)
    sec=_duration(duration)
    limit=min(int(limit),5)
    queries=list(dict.fromkeys([' '.join([title,*artists[:1]]),
        *(' '.join([x,*artists[:1]]) for x in _spellings(title)[1:]),
        *(x+' '+artists[0] for x in title_forms(title) if artists),title]))[:4]
    found=[]
    def priority(rec):
        # Prefer the requested edition over a close-duration cover or live cut.
        score=_rank(rec,title,artists,album,sec)
        if not score:return ()
        same_tags=(version(rec['trackName'])|version(rec['albumName']))==tags
        return (score[0],same_tags,*score[1:])
    for p in dict.fromkeys(providers):
        if p not in ('ne','kg') or p in _BLOCKED:continue
        try:
            ranked={};seen=set();items=[]
            for q in queries:
                for item in _rows(p,q):
                    score=priority(item)
                    if score:ranked[item['id']]=(score,item)
                if p in _BLOCKED or ranked and (not artists or any(
                        score[0] and score[1] for score,_ in ranked.values())):break
            for _,rec in sorted(ranked.values(),key=lambda x:x[0],reverse=True)[:min(limit+1,4)]:
                if p in _BLOCKED:break
                if items and items[0]['artistMatch'] and not rec['artistMatch']:break
                rec=dict(rec)
                try:text=_lyrics(p,rec,rec.pop('_hash'))
                except (ValueError,TypeError,IndexError,KeyError,AttributeError,OverflowError):continue
                if not isinstance(text,str) or not 5<=len(text)<=50000 or '纯音乐，请欣赏' in text:continue
                key=(_norm(_TAG.sub('',text)),tuple(_TAG.findall(text)),
                     _norm(rec['artistName']),_norm(rec['trackName']),rec['duration'])
                if not key[0] or key in seen:continue
                seen.add(key)
                synced=len(_TAG.findall(text))>=2
                plain='\n'.join(_TAG.sub('',line).strip() for line in text.splitlines()).strip()
                rec.update(syncedLyrics=text if synced else None,plainLyrics=plain,synced=synced)
                items.append(rec)
                if len(items)>=limit:break
                # Most exact releases have multiple identical album reissues.
                # Save the extra downloads for uncertain or incomplete results.
                if (rec['artistMatch'] and priority(rec)[1] and synced and
                        len(key[1])>=8 and script_score(rec,wanted)>=0 and
                        abs(rec['duration']-sec)<=4):break
            found.extend(items)
        except (ValueError,KeyError,IndexError,TypeError,AttributeError,OverflowError):
            _STATE['message']=_NAMES[p]+'返回了无法识别的记录'
    ranked=sorted(found,key=lambda r:(r['artistMatch'],script_score(r,wanted),
                                      priority(r)),reverse=True)
    heads={};rest=[]
    for r in ranked:
        if r['provider'] in heads:rest.append(r)
        else:heads[r['provider']]=r
    return (list(heads.values())+rest)[:limit]
