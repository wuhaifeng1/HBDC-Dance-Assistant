"""Versioned, independent caches. Only completed reviews can be reused."""
import hashlib,os,json,tempfile,copy
from pathlib import Path
from functools import lru_cache
from second_pass import validate

def _key(obj):
    return hashlib.sha256(json.dumps(obj,ensure_ascii=False,separators=(',',':'),sort_keys=True,allow_nan=False).encode()).hexdigest()

@lru_cache(maxsize=1)
def engine():
    # Include the rules, independent of the packaged executable's file name.
    base=Path(__file__).resolve().parent
    files=sorted(base.glob('*.py'))+sorted((base/'投屏').glob('*.js'))+[base/'join.js']
    files.extend(base/f for f in ('recordings.json','library.json') if (base/f).is_file())
    h=hashlib.sha256()
    for f in files:
        if f.name=='review.py':continue  # Report presentation cannot alter the song.
        data=f.read_bytes()
        if f.name=='full_review.py':
            # Exclude the compatibility table itself from its own digest.
            data=b''.join(row for row in data.splitlines(True) if not row.startswith(b'_COMPATIBLE='))
        h.update(f.name.encode());h.update(data)
    digest=h.hexdigest()
    return _COMPATIBLE.get(digest,digest)

# Only the exact, tested scheduling-only revision can share earlier proofs.
# Any future edits fall back to a new engine signature.
_COMPATIBLE={'2ae3e1299565c9deb5cf8c7d58e0d41ad8fbfb57c0d22ebcd2e86eabd3bbdf18': 'a982c9ed886d4ceee5b5413fa1995b5dedda96058c0d2c40b1b813e4de4b5fbc', 'b4fe2018d6a1f27076945d609af6262ea0116113ada89e9019d80d70e945c23a': 'e847c1b8333052a9d4619d17a9ca23aa303bf6a92bf1385814cdd62a1f6c5481', '6d9856ab62686989e251691779ee936502099a8242daa886725702057e03e7a1': '7ca29f33aa2f6405082003eaa2192accddfefca97be28cfd352ef923790e57a7', '1512f79776fe39221e21be42caa71b8a29fdd461c8f07c64af00574a8a7fd994': '4081225d7f22d9a1bc5af0f8c0e8437e9076acb60c5dc4a3519b43d1693e276a', '82a161fd84a0af30ea3a65a3eb4ccb8faf9517214a3d5433f7064ace8f8bb5d2': '4081225d7f22d9a1bc5af0f8c0e8437e9076acb60c5dc4a3519b43d1693e276a', '45b1bea1ead99c9f9581fb76ff9c28842153c19e906c82f1435d9800f4af39a6': '4081225d7f22d9a1bc5af0f8c0e8437e9076acb60c5dc4a3519b43d1693e276a', '09481db6f799d483e3252ea1854777826d19583d32076b0fb4789790228ca19d': '4081225d7f22d9a1bc5af0f8c0e8437e9076acb60c5dc4a3519b43d1693e276a'}

def _read(file,key):
    try:
        if not file.is_file() or file.stat().st_size>4000000:return
        item=json.loads(file.read_text('utf8'))
        if item.get('key')==key and item['checksum']==_key(item['data']):return item['data']
    except (OSError,KeyError,TypeError,AttributeError,ValueError):return

def _save(file,key,data):
    temp=None
    try:
        data=json.loads(json.dumps(data,ensure_ascii=False,allow_nan=False))
        file.parent.mkdir(parents=True,exist_ok=True)
        home=Path(__file__).parent
        folder=home if os.getenv('DANCE_WORK_DIR') and home.drive.lower()==file.drive.lower() else file.parent
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf8',dir=folder,delete=False) as f:
            temp=Path(f.name)
            json.dump(dict(key=key,data=data,checksum=_key(data)),f,ensure_ascii=False,separators=(',',':'),allow_nan=False)
        os.replace(temp,file)
    except (OSError,ValueError,TypeError):pass
    finally:
        if temp:
            try:temp.unlink(missing_ok=True)
            except OSError:pass

@lru_cache(maxsize=1)
def rhythm_engine():
    # Independent of search, lyric and report changes. Input analysis and
    # model revision are also bound below. Never reuse a failed beat check.
    base=Path(__file__).resolve().parent
    files=('audio_engine','rhythm','beat_repair','full_rhythm','beat_model','subdivision',
           'beat_strength','pulse_path','meter_path')
    return _key(['beat-audit-v1',[(name,hashlib.sha256((base/(name+'.py')).read_bytes()).hexdigest())
                for name in files]])

def rhythm(a,t,cache,cancel):
    import full_rhythm,beat_repair
    cancel()
    source={k:a.get(k) for k in ('beatEngine','beatVersion','pulseEvidence','duration','meter','bpm','beats','beatLevels','beatPositions','kickStrength','beatConfidence','accents','downbeats','beatRepair')}
    key=_key([rhythm_engine(),t['digest'],t['dance'],source,a.get('beatWarning')])
    file=Path(cache)/'全曲核查'/('b-'+_key([t['digest'],t['dance']])+'.json')
    item=_read(file,key)
    if item and (item.get('fullRhythm') or {}).get('complete'):
        data=dict(a,**item)
        if data['fullRhythm']['beats']==len(data['beats']):return data,True
    repaired=beat_repair.repair(a,t['path'],t['dance'])
    cancel()
    checked=full_rhythm.verify(repaired,t['path'],t['dance'])
    cancel()
    if checked['fullRhythm']['complete'] and not a.get('beatWarning'):
        delta={k:v for k,v in checked.items() if k=='fullRhythm' or k not in a or a[k]!=v}
        _save(file,key,delta)
    return checked,False

def lyrics(p,a,t,home,cache,cancel):
    from full_lyrics import review
    cancel()
    if not p.get('lrc') or p.get('mode')=='beats':
        return review(p,a,t,home,cancel),False
    # A plain reference, second-choice release or explicit version rematch
    # may bypass the resolver's first inheritance pass.
    from reference_first import bind
    try:
        p=bind(p,a,t) or p
    except (ArithmeticError,ValueError,TypeError,KeyError,IndexError) as err:
        p=copy.deepcopy(p)
        p.setdefault('reviewWarnings',[]).append('原词时间映射未完成，请核对原词。'+type(err).__name__)
    # Do not reuse word timings across edits, alternate source lyrics, singer
    # changes, local overrides, different guides, or a changed matching result.
    selected={k:p.get(k) for k in ('mode','reference','record','stats','lrc','guide','fullReference','plainReference','sourceComparison','noteOverlap')}
    # The number of rows recovered on this run is diagnostic, not an input.
    # The resolved words, exact timings, full guide and provider are above.
    selected['backing']=p.get('backing')
    selected['fillStops']=p.get('fillStops')
    selected['wordTiming']=(p.get('recovery') or {}).get('wordTiming')
    selected['reheard']=(p.get('recovery') or {}).get('reheard')
    selected['offsetReferences']=p.get('offsetReferences')
    selected['editionSources']=p.get('editionSources')
    selected['editionProfile']=t.get('editionProfile')
    selected['referencePlan']=p.get('_referencePlan')
    selected['voiceClock']=p.get('voiceClock')
    for name in ('positionClock','sourceWindows','sourceDraft','sourceChanges','sourcePending'):
        selected[name]=p.get(name)
    selected['cutTag']=(t.get('identity') or {}).get('cutTag')
    selected['verseSources']=p.get('verseSources')
    selected['extraWitness']=p.get('extraWitness')
    selected['timeline']=(p.get('recovery') or {}).get('timeline')
    selected['partialOffset']=(p.get('recovery') or {}).get('partialOffset')
    selected['exactLocal']=(p.get('recovery') or {}).get('exactLocal')
    from gpu_dispatch import voice_device,voice_epoch
    epoch=voice_epoch()
    selected['scanDevice']=voice_device()
    identity=[t.get(k) for k in ('digest','dance','groupDance','singer','title','sidecar','album','original')]
    identity.extend([(t.get('identity') or {}).get(k) for k in ('album','edited')])
    identity.append(a.get('source'))
    # Lyric recovery may consult the verified local pulse interval. Include
    # exactly those inputs, never a cache-hit marker or a playback setting.
    rhythm=a.get('fullRhythm') or {}
    timing=[a.get('beats'),a.get('beatConfidence'),rhythm.get('complete'),rhythm.get('issues')]
    key=_key([engine(),identity,a['duration'],a.get('embedded'),a.get('lrc'),selected,timing])
    file=Path(cache)/'全曲核查'/('l-'+_key([t['digest'],p['mode']])+'.json')
    item=_read(file,key)
    if item and (item.get('fullLyrics') or {}).get('complete'):
        try:
            validate(item['lrc'],a['duration'])
            if len(item['lrc'].splitlines())==item.get('lines'):
                if p.get('_referencePlan'):
                    from reference_first import verify
                    verify(p,item['lrc'])
                return dict(p,**item),True
        except (ValueError,TypeError,KeyError):pass
    if p.get('_referencePlan'):
        from reference_first import calibrate
        result=calibrate(p,a,t,home,cancel)
    else:
        result=review(p,a,t,home,cancel)
    cancel()
    if (result['fullLyrics']['complete'] and not result.get('reviewWarnings')
            and epoch==voice_epoch() and selected['scanDevice']==voice_device()):
        _save(file,key,{k:result[k] for k in ('lrc','lines','noteOverlap','backing','fillStops','recovery','stats','fullLyrics') if k in result})
    return result,False

def check(t,a,pick,home,cache,cancel):
    cancel()
    p=copy.deepcopy(pick)
    b_hit=l_hit=False
    try:b,b_hit=rhythm(a,t,cache,cancel)
    except Exception as exc:
        cancel()
        b=dict(a,fullRhythm=dict(complete=False,beats=0,bars=0,changed=0,issues=[]))
        warnings=p.setdefault('reviewWarnings',[])
        warnings.append('节拍核查中断，保留原始拍点。'+type(exc).__name__)
        # A failed grid review must not turn its provisional timing features
        # into display grades. Try the same independent pass on the raw grid.
        try:
            from full_rhythm import decode
            from beat_strength import analyze
            b.update(analyze(decode(t['path'],a['duration']),a['beats']))
        except Exception:
            cancel()
            n=len(a['beats'])
            b.update(beatLevels=['normal']*n,accents=[.5]*n,kickStrength=[0.]*n,
                     strengthVersion='unavailable')
            warnings.append('听感分级中断，本曲统一使用中拍提示。')
    if not b['fullRhythm'].get('complete'):
        p.setdefault('reviewWarnings',[]).append('重拍依据不完整，未标记核查通过。')
    try:p,l_hit=lyrics(p,b,t,home,cache,cancel)
    except Exception as exc:
        cancel()
        p['fullLyrics']=dict(complete=False,skipped=False,words=0,lines=0,issues=[])
        p.setdefault('reviewWarnings',[]).append('歌词核查中断，保留上一次可用结果。'+type(exc).__name__)
    # Keep the exact pre-review timeline for the local A/B playback page only.
    v=p['fullLyrics']
    if v.get('complete') and v.get('coverage') and pick.get('lrc'):
        from review import needs_listen
        p['draft']={k:pick.get(k) for k in ('lrc','noteOverlap','backing','mode')}
        if pick.get('sourceDraft'):p['draft']['lrc']=pick['sourceDraft']
        v['status']='待回听' if needs_listen(p) else ('已修订并复验' if v.get('changedDraft') else '未发现明显异常')
    elif not v.get('skipped'):
        v['status']='核查未完成'
    # Keep the selected reference for the issue-specific pass. Nothing here
    # is copied to the player unless assembly explicitly selects it.
    p.pop('offsetReferences',None)
    for field in ('verseSources','extraWitness','_editionPlan','_layouts','_coverageStats','_mappedLines','_editionMatch','_repeatWitness'):
        p.pop(field,None)
    b.pop('pulseEvidence',None)
    b['fullRhythm']['cached']=b_hit
    p['fullLyrics']['cached']=l_hit
    return t,b,p

