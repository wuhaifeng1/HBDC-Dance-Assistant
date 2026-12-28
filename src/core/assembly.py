import csv,hashlib,json,os,shutil,zipfile,sys
from pathlib import Path
from datetime import datetime

HOME=Path(__file__).resolve().parent
ASSETS=HOME/'投屏'
def text(f):return f.read_text('utf-8-sig')
def compact(d):return json.dumps(d,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c').replace('\u2028','\\u2028').replace('\u2029','\\u2029')
def write(f,s):f.write_text(s,'utf8',newline='\n')
def jsonfile(f,obj):write(f,json.dumps(obj,ensure_ascii=False,indent=2)+'\n')
def sha(b):return hashlib.sha256(b).hexdigest()
def hashdict(obj):return sha(json.dumps(obj,sort_keys=True).encode('utf-8'))
def info(f):return dict(size=f.stat().st_size,sha256=sha(f.read_bytes()))
def cell(s):return "'"+s if isinstance(s,str) and s.lstrip().startswith(('=','+','-','@','\t')) else s
def stamp(sec):return f'{int(sec)//60:02}:{int(sec)%60:02}'

def attach_source(song,choice):
    """Carry only the selected original, separately from display and guide."""
    song.pop('sourceComparison',None)
    song.pop('sourceLyrics',None)
    pending=choice.get('mode')=='beats' and (choice.get('sourceComparison') or {}).get('pending')
    if (choice.get('mode')!='online' and not pending) or choice.get('instrumental') or choice.get('manualEmpty'):return
    full=choice.get('sourceLyrics') or dict(syncedLyrics=choice.get('fullReference'),
                                           plainLyrics=choice.get('plainReference'))
    payload={key:full.get(key) or '' for key in ('syncedLyrics','plainLyrics')}
    if not any(payload.values()) or not all(isinstance(v,str) for v in payload.values()):return
    song['sourceLyrics']=payload
    if choice.get('sourceComparison'):
        song['sourceComparison']=choice['sourceComparison']

def build(output,manifest,styles,items,online,check):
    import quickjs
    chinese=text(ASSETS/'中文.js')
    cn=quickjs.Context()
    cn.eval('globalThis.window=globalThis;\n'+chinese)
    simplify=cn.eval('window.yhCN.lrc')
    player=output/'播放文件'
    releaseName='player-release.json'
    contextName='player-context.json'
    js='player-resources/web_ui/display.js'
    css='player-resources/css/display_stage.css'
    meta='licenses/player-build.json'
    for name in (js,css,meta):
        (player/name).parent.mkdir(exist_ok=True,parents=True)
    data=[None];signatures=[];sources={}
    count={'local':0,'online':0,'beats':0}
    for (task,a,choice) in items:
        i=task['id'];mode=choice['mode'];count[mode]+=1
        m=choice.get('stats') or {}
        bpm=a['bpm']
        label={'online':'联网校准，已随包保存','local':choice['local_name'],'beats':''}[mode]
        ref=choice.get('reference')
        rec=choice.get('record') or {}
        identity=task.get('identity') or {}
        src=((rec.get('provider') or '')+' #'+str(ref)+' · '+choice.get('candidate','')+('（演唱者待核）' if rec.get('artistConflict') else '')) if mode=='online' else ''
        song={k:task[k] for k in ['id','title','singer','dance','name']}
        song['groupDance']=bool(task.get('groupDance'))
        song['noteOverlap']=choice.get('noteOverlap',[])
        song['backing']=choice.get('backing',[])
        song['fillStops']=choice.get('fillStops',[])
        song['fullReview']={name:{k:v for k,v in data.items() if k not in ('issues','changes','cached')}
            for name,data in [('rhythm',a.get('fullRhythm',{})),('lyrics',choice.get('fullLyrics',{}))]}
        # Keep the same events that drove the final pass. The single-track
        # editor does not have to infer their meaning from localized HTML.
        detail=choice.get('fullLyrics',{})
        song['reviewData']=dict(lyrics=detail.get('issues',[]),changes=detail.get('changes',[]),
            rhythm=a.get('fullRhythm',{}).get('issues',[]),
            meta={k:choice[k] for k in ('mode','record','reviewWarnings','instrumental','fromDatabase') if k in choice},
            flags={k:m[k] for k in ('partial','pass') if k in m})
        song.update({k:a[k] for k in ['beats','meter','downbeat','accents','duration','bpm']})
        # The projection uses beat positions and strength independently of lyric timing.
        song.update({k:a[k] for k in ('beatPositions','beatConfidence','downbeats','beatEngine',
                                      'beatLevels','kickStrength','beatVersion','beatRepair',
                                      'strengthVersion','beatMeters','beatLinks','countLayers') if k in a})
        # Only metadata and match evidence. No unconfirmed candidate text.
        song['lyricEvidence']=dict(status='partial' if mode=='online' and m.get('partial') else mode,
            source=rec.get('provider') if mode=='online' else None,
            checkArtist=bool(mode=='online' and rec.get('artistConflict')),
            recovered=choice.get('recovery',{}),
            segments=m.get('segments',[]) if mode!='beats' else [])
        song.update(label=label,info=src,key=task['digest'][:20],lrc=choice.get('lrc',''),guide=choice.get('guide',''))
        attach_source(song,choice)
        if task.get('refinement'):
            song['refinement']=task['refinement']
        if choice.get('instrumental'):song['instrumental']=True
        if task.get('databaseStamp'):song['databaseStamp']=task['databaseStamp']
        if choice.get('fromDatabase'):
            song['label']=task['library']
        elif not task.get('refinement',{}).get('lyrics') or task['refinement'].get('source')=='auto':
            song['lrc']=simplify(song['lrc'],song['title']+song['singer'])
        else:
            song['lyricEvidence']['recovered']=dict(song['lyricEvidence'].get('recovered') or {},reviewed=True)
        if choice.get('_referencePlan'):
            # Check the actual serialized text after the final timing and
            # script-conversion passes. Do not rewrite manual differences.
            from reference_first import refresh
            refresh(choice,song['lrc'])
            for field in ('sourceAudit','status'):
                if field in detail:song['fullReview']['lyrics'][field]=detail[field]
            song['reviewData']['lyrics']=detail['issues']
        data.append(song);signatures.append(a['fp'])
        if choice['choices']:sources[i]=choice['choices']
    prep=["'use strict';", 'window.yhSignatures='+compact(signatures)+';', text(ASSETS/'歌词.js')]
    projection=text(ASSETS/'projection.js')
    head,body=projection.split('__YH_CATALOG__',1)
    mid,tail=body.split('__YH_INDEX__',1)
    prep.append(head+compact(data)+mid+compact(sources)+tail)
    write(player/js,'\n;\n'.join(prep))
    write(player/css,'\n'+text(ASSETS/'projection.css'))
    hashes={name:info(player/name)['sha256'] for name in (js,css)}
    jsonfile(player/meta,dict(resources=dict(files=hashes,source=dict(worktree_sha256=hashdict(hashes)))))
    release=dict(files={name:info(player/name) for name in (js,css,meta)})
    release['version']='1.0.'+hashdict(release['files'])[:16]
    ctx=dict(release=release['version'])
    if styles:ctx['styles']=styles
    jsonfile(player/contextName,ctx);jsonfile(player/releaseName,release);jsonfile(player/'manifest.json',manifest)
    for name,record in release['files'].items():
        if record!=info(player/name):raise ValueError('成品校验未通过 '+name)
    for d in manifest['files']:
        check()
        p=player/d['path']
        if p.stat().st_size!=d['size']:raise ValueError('音乐复制不完整。')
        with p.open('rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest()!=d['sha256']:raise ValueError('文件核对失败 '+p.name)
    return count
