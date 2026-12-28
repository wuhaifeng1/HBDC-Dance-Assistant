"""Read one player's catalogue, prepare a private track workspace, or publish one reviewed track."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile


def catalogue(event):
    with ZipFile(event/'舞会投屏.exe') as z:
        js=z.read('播放文件/player-resources/web_ui/display.js').decode('utf8')
        start=re.search(r'(?m)^[ \t]*const db=(?=\[null,)', js)
        if not start:
            raise ValueError('播放器没有投屏歌单。')
        data,_=json.JSONDecoder().raw_decode(js,start.end())
        if not data or data[0] is not None:
            raise ValueError('投屏歌单不兼容。')
        return data[1:]


def call(app,event,action,track,work):
    if not app.is_file() or not event.is_dir():
        raise ValueError('请检查舞会助手.exe 和已生成播放器的舞会目录。')
    with tempfile.TemporaryDirectory(prefix='dance-call-') as temp:
        plan=Path(temp)/'job.json'
        log=Path(temp)/'log.jsonl'
        plan.write_text(json.dumps(dict(action=action,track=track,work=str(work))),'utf8')
        proc=subprocess.run([str(app),'--batch',str(event),'--offline','--refine-only',
                             '--plan',str(plan),'--log',str(log)],creationflags=subprocess.CREATE_NO_WINDOW)
        lines=log.read_text('utf-8-sig').splitlines() if log.exists() else []
        status=json.loads(lines[-1]) if lines else {}
        if proc.returncode or status.get('action')!=action or status.get('track')!=track:
            raise ValueError(status.get('message') or '助手未返回结果，请使用随本 Skill 提供的助手。')
        return status


def verify(app,event,meta,result):
    # Reopen both files after the EXE exits. The EXE checks the full projection, review page,
    # and each library field inside its publish transaction before reporting success.
    key=meta['identity']
    song=catalogue(event)[key['track']-1]
    db=(app.parent/'舞曲数据库.db').as_uri()+'?mode=ro'
    with closing(sqlite3.connect(db,uri=True)) as conn:
        row=conn.execute("""SELECT saved_at,lyrics_json,rhythm_json,review_json FROM track_versions
                         WHERE sha256=? AND dance=? AND status='可用'""",(key['sha256'],key['dance'])).fetchone()
    stamp=result.get('database_stamp')
    if (not result.get('database_saved') or not stamp or not row or row[0]!=stamp
            or song.get('databaseStamp')!=stamp or song['key']!=key['sha256'][:20]
            or song['dance']!=key['dance'] or song['id']!=key['track']):
        raise ValueError('提交后重新读取的播放器或数据库不匹配，请先检查最新结果。')
    lyric,rhythm,review=(json.loads(v) for v in row[1:])
    if (len(lyric['lines_ms'])!=len(song['lrc'].splitlines())
            or any(song.get(k,[])!=lyric[k] for k in ('backing','noteOverlap','fillStops'))
            or any(song.get(k)!=v for k,v in rhythm.items())
            or any(review.get(k)!=v for k,v in meta['review'].items())):
        raise ValueError('提交后回读内容不一致，请检查本曲。')
    return dict(track=song['id'],title=song['title'],lines=len(lyric['lines_ms']),
                beats=len(rhythm['beats']),verified=True,lyrics_changed=result['lyrics_changed'],
                beats_changed=result['beats_changed'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    cmds=parser.add_subparsers(dest='action',required=True)
    for name in ('list','prepare','publish'):
        sub=cmds.add_parser(name)
        if name!='list':
            sub.add_argument('assistant',type=Path)
        sub.add_argument('event',type=Path)
        if name=='prepare':
            sub.add_argument('track',type=int)
            sub.add_argument('--root',type=Path,help='可选的临时工作区父目录')
        if name=='publish':
            sub.add_argument('control',type=Path,help='本曲的修订.json')
    args=parser.parse_args()
    event=args.event.resolve(strict=True)
    if args.action=='list':
        return [{k:s[k] for k in ('id','title','singer','dance','duration')}
                | dict(lines=len(s['lrc'].splitlines()),beats=len(s['beats'])) for s in catalogue(event)]
    app=args.assistant.resolve(strict=True)
    if args.action=='prepare':
        work=Path(tempfile.mkdtemp(prefix='dance-%03d-'%args.track,dir=args.root)).resolve()
        try:
            call(app,event,'review-prepare',args.track,work)
        except Exception:
            if not any(work.iterdir()):
                work.rmdir()
            raise
        control=work/'修订.json'
        meta=json.loads(control.read_text('utf8'))
        return dict(track=args.track,title=meta['title'],control=str(control),work=str(work),
                    database=str(app.parent/'舞曲数据库.db'))
    control=args.control.resolve(strict=True)
    if control.name!='修订.json':
        raise ValueError('请传入本曲的修订.json。')
    meta=json.loads(control.read_text('utf-8-sig'))
    if Path(meta['event'])!=event:
        raise ValueError('工作目录对应另一场舞会。')
    result=call(app,event,'review-publish',meta['identity']['track'],control.parent)
    return verify(app,event,meta,result)


if __name__=='__main__':
    try:
        print(json.dumps(main(),ensure_ascii=False))
    except (ValueError,KeyError,TypeError,IndexError,BadZipFile,OSError,sqlite3.Error) as e:
        sys.exit('逐曲精核未完成。'+str(e))
