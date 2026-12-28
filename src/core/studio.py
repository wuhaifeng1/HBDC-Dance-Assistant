"""Private transport for the embedded Codex skill. Reading and publishing are separate."""
import csv
import json
import io
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
import dance_store as store
import display_update as player
import refine_beats
import refine_report
import single

FIELDS='t,position,meter,link,confidence,level,accent,kick'
CONTROL='修订.json'

def current(task):
    path=store.location()
    if not path or not path.is_file():return None
    if single.indirect(path):raise ValueError('请选择实际的舞曲库。')
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as c:
            c.row_factory=sqlite3.Row
            return store.latest(c,task['digest'],task['dance'])
    except sqlite3.Error as e:
        raise ValueError('舞曲库暂时不能读取。'+str(e)) from e

def signature(archive,idx):
    js=archive.read(player.BASE+player.JS).decode('utf8')
    mark='\nwindow.yhSignatures='
    if mark not in js:raise ValueError('播放器没有可用识曲索引。')
    signatures,_=json.JSONDecoder().raw_decode(js.split(mark,1)[1])
    return signatures[idx]

def book(song,task):
    return dict(sha256=task['digest'],dance=song['dance'],track=song['id'],duration=song['duration'],
                source=hashlib.sha256(store.dumps(song).encode()).hexdigest())

def encode_beats(song):
    out=io.StringIO()
    out.write(FIELDS+'\n')
    writer=csv.writer(out,lineterminator='\n')
    for beat in refine_beats._beats(song):
        writer.writerow(beat._replace(link=int(beat.link)))
    return out.getvalue()

def _source_files(song,clues):
    """Expose the selected reference, never infer it from ASR or projection text."""
    import review
    data=song.get('reviewData') or {}
    meta=data.get('meta') or {}
    evidence=song.get('lyricEvidence') or {}
    pending=(song.get('sourceComparison') or {}).get('pending')
    empty=song.get('instrumental') or meta.get('manualEmpty') or (not pending and
          (meta.get('mode')=='beats' or evidence.get('status')=='beats'))
    source={} if empty else song.get('sourceLyrics') or {}
    comparison={} if empty else song.get('sourceComparison') or {}
    record={} if empty else meta.get('record') or meta.get('sourceRecord') or {}
    record=review._selected_record(comparison,record)
    files={}
    for key,name in [('syncedLyrics','原词.lrc'),('plainLyrics','原词.txt')]:
        raw=source.get(key)
        if isinstance(raw,str) and raw.strip():files[name]=raw
    if files:state='已附多站核对的原词，待定位唱段' if pending else '已附所选原词'
    elif song.get('instrumental'):state='已确认器乐曲'
    elif empty:state='未选定原词'
    elif record or comparison or evidence.get('source'):state='有来源记录，未附原词正文'
    else:state='未附独立原词'
    # The original events carry the text. Keep a compact, typed time index
    # into reviewData.lyrics, so a clock warning cannot look like lost text.
    gaps,timing=[],[]
    for i,item in enumerate(data.get('lyrics') or []):
        if 'start' not in item:continue
        if item.get('kind')==review._SOURCE_GAP:bucket=gaps
        elif review._pending(item) in review._TIMING:bucket=timing
        else:continue
        bucket.append(dict(index=i,start=item['start'],end=item.get('end',item['start'])))
    clues.update(sourceLyrics=source,sourceComparison=comparison,
                 sourceReview=dict(state=state,record=record,files=list(files),
                                   displayGaps=gaps,timingChecks=timing))
    return files

def prepare_work(dest,folder,song,task,path):
    import studio_preview
    if not dest.is_dir() or single.indirect(dest) or any(dest.iterdir()):
        raise ValueError('精核需要独立的空工作目录，现有文件未修改。')
    row=current(task)
    if (row['saved_at'] if row else '') != (song.get('databaseStamp') or ''):
        raise ValueError('播放器与本地曲库版本不一致，请先完整处理以载入最新版本。')
    meta=dict(identity=book(song,task),databaseStamp=row['saved_at'] if row else '',
              event=str(folder.resolve()),title=song['title'],singer=song['singer'],audio=str(path.resolve()),
              instrumental=bool(song.get('instrumental')),bpm=song['bpm'],meter=song['meter'],
              review=dict(lyrics='',vocals='',beats=''),note='',
              **{k:song.get(k,[]) for k in ('backing','noteOverlap','fillStops')})
    clues={k:song.get(k) for k in ('lyricEvidence','reviewData','guide','fullReview','info','label')}
    clues.update(album=task['album'],remarks=task['remarks'])
    if row:
        clues['libraryReview']=json.loads(row['review_json'])
        if not song['lrc'] and not store.unpack(row)['lrc']:meta['instrumental']=True
    if not clues.get('guide'):
        from flow import CACHE
        cached=CACHE/(task['digest']+'.lrc')
        if cached.is_file() and not single.indirect(cached) and cached.stat().st_size<1000000:
            clues['guide']=cached.read_text('utf-8-sig',errors='replace')
    files=_source_files(song,clues)
    files.update({'主唱.lrc':song['lrc'],'节拍.csv':encode_beats(song),
           '线索.json':json.dumps(clues,ensure_ascii=False,indent=2),
           '试听.html':studio_preview.render(song,path),CONTROL:json.dumps(meta,ensure_ascii=False,indent=2)})
    for name,body in files.items():
        with (dest/name).open('x',encoding='utf-8-sig' if name.endswith('.csv') else 'utf8',newline='') as stream:
            stream.write(body)

def apply_package(song,task,control,folder):
    control=Path(control)
    if not control.is_absolute() or control.name!=CONTROL:raise ValueError('请选择精核资料内的修订.json。')
    def read(name):
        f=control.parent/name
        if not f.is_file() or single.indirect(f) or f.stat().st_size>8_000_000:
            raise ValueError('精核资料文件缺失或大小有误。'+name)
        return f.read_text('utf-8-sig')
    try:
        meta=json.loads(read(CONTROL))
        if meta['identity']!=book(song,task) or Path(meta['event'])!=folder.resolve():
            raise ValueError('精核资料与本曲、录音或当前内容不符，未写入。')
        raw=read('主唱.lrc').strip()
        if not isinstance(meta['instrumental'],bool) or bool(raw)==meta['instrumental']:
            raise ValueError('请补入可靠主唱，或在无歌词且确认纯器乐时设置 instrumental 为 true。')
        review=meta['review']
        if not all(isinstance(review.get(k),str) and review[k].strip() for k in ('lyrics','vocals','beats')):
            raise ValueError('请先按实际通听结果记录歌词版本、主唱和节拍三项结论。')
        note=meta.get('note','')
        if not isinstance(note,str) or len(note)>4000:raise ValueError('请填写不超过 4000 字的说明。')
        if any(not isinstance(meta[k],list) for k in ('backing','fillStops','noteOverlap')):
            raise ValueError('副行、停顿和叠唱应为列表。')
        updated=dict(song,lrc=raw,**{k:meta[k] for k in ('instrumental','bpm','meter','backing','noteOverlap','fillStops')})
        values=csv.reader(io.StringIO(read('节拍.csv')))
        if next(values)!=FIELDS.split(','):raise ValueError('节拍.csv 的列名或顺序有误。')
        beats=[]
        for i,entry in enumerate(values,2):
            if len(entry)!=8 or entry[3] not in ('0','1'):raise ValueError(f'节拍.csv 第 {i} 行格式有误。')
            t,p,m,link,c,level,accent,kick=entry
            beats.append(refine_beats.Beat(float(t),int(p),int(m),link=='1',float(c),level,float(accent),float(kick)))
        if not beats:raise ValueError('节拍.csv 不能为空。')
        if beats!=refine_beats._beats(song) or updated['meter']!=song['meter']:
            updated=refine_beats._finish(updated,beats,[],[],'逐曲精修')
            updated.pop('_rhythmIssues',None)
            updated.pop('beatRepair',None)
        store.verify_song(updated)
        if not isinstance(meta['databaseStamp'],str):raise ValueError('精核资料缺少舞曲库信息。')
        return updated,review,note,meta['databaseStamp']
    except (KeyError,IndexError,TypeError,AttributeError,StopIteration,UnicodeError,csv.Error,OverflowError) as e:
        raise ValueError('精核文件内容不完整，请核对歌词、节拍和修订.json。') from e

def edit(folder,archive,songs,old,row,task,path,plan,raw,summary,notify):
    action=plan['action']
    index=old['id']-1
    work=Path(plan['work'])
    summary.update(action=action,track=index+1,lyrics_changed=False,beats_changed=False)
    if action=='review-prepare':
        prepare_work(work,folder,old,task,path)
        summary.update(summary='已读取逐曲精核资料。',work=str(work))
        return songs,raw
    if action!='review-publish':raise ValueError('无效的逐曲精核操作。')
    new,review,note,expected=apply_package(old,task,work/CONTROL,folder)
    label='逐曲精核'
    data=store.payload(new,task,signature(archive,index),action,note)
    data['review_json']=store.dumps(dict(json.loads(data['review_json']),**review))
    summary['_database']=(data,expected)
    new['databaseStamp']=data['saved_at']
    ly,ry=store.summaries(new)
    new.update(fullReview=dict(lyrics=ly,rhythm=ry),label='舞曲库 · '+label,info='',
               lyricEvidence=dict(status='local' if new['lrc'] else 'beats',recovered={'reviewed':True}),
               reviewData=dict(lyrics=[],rhythm=[],changes=[],flags={},meta=dict(
                   mode='local' if new['lrc'] else 'beats',instrumental=not new['lrc'],fromDatabase=True)))
    if new['lrc']:
        previous=(old.get('reviewData') or {}).get('meta') or {}
        source=previous.get('record') or previous.get('sourceRecord')
        if source:new['reviewData']['meta']['sourceRecord']=source
    else:
        from assembly import attach_source
        attach_source(new,{})
    new['refinement']=dict(digest=task['digest'],source='manual',label=label,
                            lyrics=True,lyricEdits={'all':True},beats=[[0.,new['duration']]])
    summary.update(lyrics_changed=(bool(new.get('instrumental'))!=bool(old.get('instrumental')) or
                   any(new.get(k,[])!=old.get(k,[]) for k in ('lrc','backing','noteOverlap','fillStops'))),
                   beats_changed=any(new.get(k)!=old.get(k) for k in store.BEAT_KEYS),_force=True,
                   summary='《'+new['title']+'》已同步播放器与舞曲库。',database_stamp=data['saved_at'])
    out=list(songs)
    out[index]=new
    report=refine_report.update(raw,row,new,task,'version',label,[],[],[],True,True)
    return out,report

def verify_published(target,songs,plan,data):
    """Read the installed player while the library transaction can still be rolled back."""
    from zipfile import ZipFile
    import review,rhythm_report
    player.check_player(target)
    index=plan['track']-1
    with ZipFile(target) as archive:
        actual,_=player.changes(archive,lambda:None)
        body=archive.read('歌词核对.html').decode('utf8')
        matches=[m for m in rhythm_report._TRACK.finditer(body) if int(m[3])==index+1]
        if actual!=songs or len(matches)!=1 or matches[0][2]!=data['sha256']:
            raise ValueError('播放器、曲号或录音回读不一致。')
        song=actual[index]
        timeline=refine_report._TIMELINE.search(matches[0][0])
        if (not timeline or json.loads(timeline[0].split('>',1)[1].split('</script>',1)[0])!=review._timeline(song)
                or store.pack_lyrics(song)!=json.loads(data['lyrics_json'])
                or any(song.get(k)!=v for k,v in json.loads(data['rhythm_json']).items())):
            raise ValueError('核对页、投屏与入库内容不一致。')
