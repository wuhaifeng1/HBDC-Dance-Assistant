"""SQLite library beside the launcher. Only explicit review publication writes it."""
import base64
import json
import math
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from third_pass import BEAT_KEYS
from ctc_clock import cues
from second_pass import validate

DB_NAME='舞曲数据库.db'
TABLE="""CREATE TABLE track_versions(
 sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^a-f0-9]*'),
 dance TEXT NOT NULL, title TEXT NOT NULL,singer TEXT NOT NULL,
 duration_s REAL NOT NULL CHECK(duration_s>0), fingerprint BLOB NOT NULL,
 lyrics_json TEXT NOT NULL CHECK(json_valid(lyrics_json)),rhythm_json TEXT NOT NULL CHECK(json_valid(rhythm_json)),
 status TEXT NOT NULL DEFAULT '可用' CHECK(status IN ('可用','已撤回')),
 saved_at TEXT NOT NULL,review_json TEXT NOT NULL CHECK(json_valid(review_json)),
 PRIMARY KEY(sha256,dance)) WITHOUT ROWID"""
VIEWS=["CREATE INDEX by_title ON track_versions(title,singer)",
       "CREATE VIEW approved_tracks AS SELECT *,1 as revision FROM track_versions WHERE status='可用'",
       """CREATE VIEW 曲目清单 AS SELECT title AS 曲名,singer AS 歌手,dance AS 舞种,status AS 状态,
        json_array_length(lyrics_json,'$.lines_ms') AS 主行数,json_extract(rhythm_json,'$.bpm') AS BPM,
        json_array_length(rhythm_json,'$.beats') AS 拍点数,sha256 AS 文件标识 FROM track_versions"""]

def location():
    root=os.environ.get('DANCE_ASSISTANT_FOLDER')
    return Path(root)/DB_NAME if root else None

def schema(c):
    version=c.execute("pragma user_version").fetchone()[0]
    if version==2:
        c.execute("select sha256,saved_at from track_versions limit 0")
        return
    if version==1:
        ddl=c.execute("select sql from sqlite_master where name='track_versions'").fetchone()
        if not ddl or '待人工终审' not in ddl[0]:
            raise ValueError('舞曲库结构不匹配。')
        c.execute("drop view if exists 曲目清单")
        c.execute("drop view if exists approved_tracks")
        c.execute("alter table track_versions rename to prior_versions")
        c.execute(TABLE)
        c.execute("""insert into track_versions select sha256,dance,title,singer,
          duration_s,fingerprint,lyrics_json,rhythm_json,
          case when status='已撤回' then status else '可用' end,saved_at,
          replace(review_json,'待人工终审','可按需复听') from prior_versions as p
          where p.status!='已撤回' and p.revision=(select max(x.revision) from prior_versions x
          where x.sha256=p.sha256 and x.dance=p.dance and x.status!='已撤回')""")
        c.execute('drop table prior_versions')
    elif version==0 and not c.execute("select 1 from sqlite_master where type='table'").fetchone():
        c.execute(TABLE)
    else:
        raise ValueError('舞曲数据库版本不兼容。')
    for stmt in VIEWS:c.execute(stmt)
    c.execute('pragma user_version=2')

def dumps(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':'))

def latest(c,digest,dance):
    return c.execute("""SELECT * FROM track_versions WHERE sha256=? AND dance=? AND status!='已撤回'
                        ORDER BY saved_at DESC LIMIT 1""",(digest,dance)).fetchone()

def clock(ms):
    if type(ms)!=int or ms<0:raise ValueError('歌词时间格式有误。')
    return f'{ms//60000:02}:{ms//1000%60:02}.{ms%1000:03}'

def render(lines):
    return '\n'.join('['+clock(t)+']'+''.join('<'+clock(u)+'>'+w for u,w in words)
                     +'<'+clock(end)+'>' for t,end,words in lines)

def pack_lyrics(song):
    lines=[[round(q['start']*1000),round(q['end']*1000),
            [[round(w['start']*1000),w['text']] for w in q['words']]] for q in cues(song['lrc'])]
    return dict(lines_ms=lines,**{k:song.get(k,[]) for k in ('backing','fillStops','noteOverlap')})

def verify_song(s):
    from refine_beats import _beats
    duration=s['duration']
    if not 0<duration<86400 or s['meter'] not in (3,4) or not 0<s['bpm']<1000:
        raise ValueError('时长、拍号或速度有误。')
    raw=s['lrc']
    if raw:
        validate(raw,duration)
        lines=cues(raw)
        if len(lines)!=len(raw.splitlines()) or any(not r['words'] for r in lines):
            raise ValueError('主唱文件需使用带起止时间的逐字 LRC。')
        for k in ('fillStops','noteOverlap'):
            for e in s.get(k,[]):
                if not 0<=e['line']<len(lines):
                    raise ValueError('行号已变化，请同步调整叠唱、停顿标记。')
                if k=='noteOverlap' and len(e['times'])!=len(lines[e['line']]['words']):
                    raise ValueError('叠唱词数与主行不一致。')
        for e in s.get('backing',[]):
            if not (0<=e['start']<e['end']<=duration+.01 and isinstance(e['text'],str)):
                raise ValueError('副行时间或格式有误。')
    elif not s.get('instrumental') or any(s.get(k) for k in ('backing','noteOverlap','fillStops')):
        raise ValueError('未匹配歌词，请人工判断。确认是器乐曲后才可仅保存节拍。')
    rows=_beats(s)
    if not rows or len(rows)>100000:raise ValueError('无法保存空白或过长的节拍记录。')
    last=-1
    for b in rows:
        if not (0<=b.time<duration and last<b.time and type(b.position)==int and 0<=b.position<=b.meter
                and b.meter in (3,4) and type(b.link)==bool and b.level in ('strong','normal','light')
                and 0<=b.confidence<=1 and math.isfinite(b.accent) and math.isfinite(b.kick)):
            raise ValueError('节拍时间、拍位或力度有误。')
        last=b.time

def unpack(row):
    lyric=json.loads(row['lyrics_json'])
    rhythm=json.loads(row['rhythm_json'])
    raw=render(lyric['lines_ms'])
    song={k:rhythm[k] for k in BEAT_KEYS if k in rhythm}
    song.update({k:lyric.get(k,[]) for k in ('noteOverlap','backing','fillStops')})
    song.update(lrc=raw,duration=row['duration_s'],instrumental=not raw,
                databaseStamp=row['saved_at'])
    verify_song(song)
    return song

def summaries(song):
    lines=cues(song['lrc'])
    n=len(lines)
    ly=dict(complete=bool(n),skipped=not n,locked=True,lines=n,words=sum(len(r['words']) for r in lines),
            aligned=0,changed=0,issues=[],changes=[],backingLines=len(song.get('backing',[])),
            status='沿用舞曲库' if n else '已确认器乐曲',quickReview={'locked':True})
    meter=song.get('beatMeters') or [song['meter']]*len(song['beats'])
    pos=song['beatPositions']
    links=song.get('beatLinks') or [True]*len(pos)
    bars=sum(p==1 and pos[i:i+m]==list(range(1,m+1)) and all(links[i:i+m-1])
             for i,(m,p) in enumerate(zip(meter,pos)))
    ry=dict(complete=True,beats=len(pos),bars=bars,barsAfter=bars,meter=song['meter'],
            changed=0,intervals=max(len(pos)-1,0),issues=[],countSections=len(song.get('countLayers',[])))
    return ly,ry

def as_result(t,row):
    song=unpack(row)
    fp=bytes(row['fingerprint'])
    if not fp or len(fp)%4:raise ValueError('指纹数据不完整。')
    ly,ry=summaries(song)
    raw=song['lrc']
    a={k:song[k] for k in BEAT_KEYS if k in song}
    a.update(duration=song['duration'],digest=t['digest'],fullRhythm=ry,fp=base64.b64encode(fp).decode('ascii'))
    label='直接使用舞曲库'
    p=dict(mode='local' if raw else 'beats',local_name=label,lrc=raw,guide='',fullLyrics=ly,
           lines=ly['lines'],choices=[],record={},reports=[],stats={},instrumental=not raw,
           fromDatabase=True,recovery={'reviewed':True})
    p.update({k:song[k] for k in ('noteOverlap','backing','fillStops')})
    t.update(identity={k:t.get(k,'') for k in ('title','singer','album','dance')},
             databaseStamp=row['saved_at'],library=label,clues=[],channels=[],thirdLabel=label)
    return t,a,p

def lookup_jobs(jobs,notify,cancel):
    path=location()
    found={}
    if not path or not path.is_file():return found
    import single
    try:
        if single.indirect(path):raise ValueError('舞曲库路径是链接。')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
            c.row_factory=sqlite3.Row
            c.execute('PRAGMA query_only=ON')
            c.execute('BEGIN')
            for t in jobs:
                cancel()
                row=latest(c,t['digest'],t['dance'])
                if row is None:continue
                try:found[t['id']]=as_result(t,row)
                except (KeyError,ValueError,TypeError,IndexError,OverflowError) as err:
                    notify('《'+t['title']+'》库中数据异常，转常规处理。'+str(err)[:80])
    except (OSError,sqlite3.Error,ValueError) as err:
        notify('舞曲库读取受阻，其余曲目转常规处理。'+str(err)[:100])
    return found

def payload(song,task,signature,action,note=''):
    if action!='review-publish':raise ValueError('仅逐曲精核可更新舞曲库。')
    verify_song(song)
    rhythm={k:song[k] for k in BEAT_KEYS+('groupDance',) if k in song}
    fp=base64.b64decode(signature,validate=True)
    if not fp or len(fp)%4:raise ValueError('播放器识曲指纹有误。')
    return dict(sha256=task['digest'],dance=song['dance'],title=song['title'],singer=song['singer'],
                duration_s=song['duration'],fingerprint=fp,lyrics_json=dumps(pack_lyrics(song)),
                rhythm_json=dumps(rhythm),saved_at=datetime.now().astimezone().isoformat(timespec='microseconds'),
                review_json=dumps(dict(slot=song['id'],action=action,note=note,instrumental=not song['lrc'])))

@contextmanager
def saving(spec):
    if not spec:
        yield None
        return
    import single
    path=location()
    if not path or single.indirect(path):raise ValueError('舞曲库路径不可用，未写入。')
    data,expected=spec
    try:
        with closing(sqlite3.connect(path,timeout=5,isolation_level=None)) as c:
            c.row_factory=sqlite3.Row
            c.execute('BEGIN IMMEDIATE')
            schema(c)
            prev=latest(c,data['sha256'],data['dance'])
            if expected is not None and expected!=(prev['saved_at'] if prev else ''):
                raise ValueError('库中这首歌刚有更新，请重新载入后再操作。')
            c.execute("""insert or replace into track_versions values
                (:sha256,:dance,:title,:singer,:duration_s,:fingerprint,:lyrics_json,
                 :rhythm_json,'可用',:saved_at,:review_json)""",data)
            saved=latest(c,data['sha256'],data['dance'])
            if not saved or any(saved[k]!=v for k,v in data.items()):
                raise ValueError('舞曲库回读与提交内容不一致。')
            unpack(saved)
            yield data['saved_at']
            c.commit()
    except sqlite3.Error as err:
        raise ValueError('舞曲库写入失败。'+str(err)[:110]) from err
