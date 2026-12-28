# Stage each event as a separate directory; inputs are never modified or run.
from pathlib import Path
import os,sys,time,tempfile,traceback,hashlib,json,re,zipfile,shutil,argparse,concurrent.futures,threading,copy
HOME=Path(__file__).resolve().parent
sys.path[:0]=[str(HOME),str(HOME/'离线听写')]
os.environ['OPENBLAS_NUM_THREADS']='1'
os.environ['OMP_NUM_THREADS']='1'
os.environ['MKL_NUM_THREADS']='1'
from resource_policy import memory,headroom,tune_threads,reader_budget,Monitor
from assembly import build,ASSETS,text
CACHE=Path(os.environ.get('LOCALAPPDATA',tempfile.gettempdir()))/'DanceAssistant'/'音频分析-v1'
class Cancelled(Exception):pass
def notify(message,progress=None,**kw):
    obj=dict(message=message,**kw)
    if progress is not None:obj['progress']=max(0,min(100,int(progress)))
    print(json.dumps(obj,ensure_ascii=False),flush=True)
def analysis(job):
    from rhythm import VERSION
    from audio_engine import analyze
    from full_rhythm import VERSION as EVIDENCE_VERSION,MODEL_FPS
    import base64
    digest=job['digest']
    from audio_engine import _prior
    tag='-'.join(map(str,_prior(job['dance'])))
    dest=CACHE/(digest+'-'+tag+'.json')
    if dest.is_file():
        try:
            item=json.loads(text(dest))
            scores=item.get('pulseEvidence') or {}
            if item.get('beatEngine')=='beat-this':
                frames=scores.get('frames',0)
                if (not isinstance(frames,int) or frames<=0 or abs(frames/MODEL_FPS-item['duration'])>.10
                    or len(base64.b64decode(scores.get('scores',''),validate=True))!=4*frames):
                    raise ValueError('节拍原始数据不完整')
            if (item.get('digest')==digest and item.get('beatVersion')==VERSION
                and scores.get('version')==EVIDENCE_VERSION
                and not item.get('beatWarning') and item.get('fp') and item.get('duration',0)>0
                and all(len(item[k])==len(item['beats']) for k in
                        ('accents','beatPositions','beatConfidence','beatLevels','kickStrength'))):
                return item,True
        except (ValueError,KeyError,OSError,TypeError,AttributeError):pass
    seed=CACHE/(digest+'.lrc')
    cached=seed.read_text('utf-8-sig') if seed.is_file() else ''
    if not cached:
        for f in CACHE.glob(digest+'-*.json'):
            try:
                other=json.loads(text(f))
                if other.get('digest')==digest and other.get('source')=='asr' and other.get('lrc'):
                    cached=other['lrc'];break
            except (OSError,ValueError):pass
    a=analyze(job['path'],job['title'],job['singer'],job['dance'],transcribe=not bool(cached))
    if cached:a['lrc']=cached;a['source']='asr'
    a['digest']=digest
    save_analysis(a,dest)
    return a,False
def save_analysis(a,dest):
    if not a.get('warning') and not a.get('beatWarning'):
        try:
            CACHE.mkdir(exist_ok=True,parents=True)
            where=HOME if os.getenv('DANCE_WORK_DIR') and HOME.drive.lower()==dest.drive.lower() else dest.parent
            temp=where/(dest.stem+'.'+str(os.getpid())+'.tmp')
            temp.write_text(json.dumps(a,ensure_ascii=False,separators=(',',':')),'utf-8')
            os.replace(temp,dest)
        except OSError:pass
def free_mb():
    return memory()[0]

def resources(size,cpus,available):
    from review_workers import review_ceiling
    # One loaded copy of both acoustic models per process, one shared
    # lyric model for the review threads. Leave headroom for the desktop.
    cores=max(1,cpus or 2)
    budget=reader_budget(5,available)
    readers=min(size,max(1,cores//4),budget,5)
    # Size the executor once. Live memory controls admission, so a slow
    # start cannot pin the whole event to a single reviewer.
    reviewers=review_ceiling(size,cores)
    lookup=min(size,3 if cores>=8 and budget>1 else 2)
    return readers,lookup,reviewers

def process_tracks(jobs,resolver,cancel,limits,refresh=None):
    from full_review import check
    from review_workers import ReviewWorkers,review_ceiling,reader_limit
    from collections import deque
    from concurrent.futures import ProcessPoolExecutor,ThreadPoolExecutor,wait,FIRST_COMPLETED
    readers,lookup,reviewers=limits
    total=len(jobs)
    cpus=os.cpu_count()
    reviewers=review_ceiling(min(reviewers,total),cpus)
    # Analyse identical audio only once for the same dance. Playlist rows
    # retain their own titles, sidecars, metadata and independent results.
    groups={}
    for i,t in enumerate(jobs):groups.setdefault((t['digest'],t['dance']),[]).append(i)
    unread=deque(groups.values())
    ready=deque()
    awaiting=deque()
    active={}
    results=[None]*total
    read=matched=finished=used=0
    producers_done=False
    reported=None
    limit=1
    def progress():
        return 5+(30*read+9*matched+44*finished)/total
    def stage():
        return f'第一轮 读曲 {read}/{total}　匹配 {matched}/{total}　第二轮 核查 {finished}/{total}'
    def resolve(t,a):
        cancel()
        if t.get('localEdit'):
            from second_pass import validate
            try:validate(t['sidecar'],a['duration'])
            except ValueError:
                t['sidecar']=''
                t.pop('localEdit',None)
        prior=a.get('lrc')
        pick=resolver.resolve(t,a)
        if pick.get('mode')=='beats':
            from local_editions import fallback
            pick=fallback(CACHE,t,a,pick,resolver.matcher)
            if t.get('borrowed'):
                notify('《'+t['title']+'》使用此前同一录音的逐字歌词，原曲与原词文件均已核验。')
        cancel()
        return a,pick,bool(a.get('additionalVocals') and prior!=a.get('lrc'))
    from gpu_dispatch import reader_init
    ceiling=min(len(groups),5,max(1,(cpus or 2)//4))
    monitor=Monitor()
    with (ProcessPoolExecutor(max_workers=ceiling,**reader_init()) as pool,
          ThreadPoolExecutor(max_workers=lookup) as search,
          ReviewWorkers(cancel,free_mb()) as windows,
          ThreadPoolExecutor(max_workers=reviewers) as review):
        try:
            while unread or ready or awaiting or active:
                cancel()
                reading=sum(kind=='read' for kind,_ in active.values())
                # Apply backpressure to both matching and reading. Never
                # queue a whole event in the executor behind running checks.
                working=len(active)-reading+len(awaiting)
                capacity=2*(lookup+limit)
                while ready and working<capacity:
                    i,source=ready.popleft()
                    a=copy.deepcopy(source)
                    active[search.submit(resolve,jobs[i],a)]=('match',i)
                    working+=1
                if not unread and not reading and not producers_done:
                    # Release the resident acoustic models while the remaining
                    # full-song reviews are still in progress.
                    pool.shutdown(wait=False)
                    producers_done=True
                running=sum(kind=='review' for kind,_ in active.values())
                available=free_mb()
                commit=memory()[1]
                if refresh:refresh(available,commit,running)
                budget=headroom(available,commit)
                readers=reader_budget(ceiling,budget,readers)
                room=reader_limit(readers,cpus,running)
                while unread and reading<room and not ready and working<capacity:
                    indices=unread.popleft()
                    task=jobs[indices[0]]
                    active[pool.submit(analysis,task)]=('read',indices)
                    reading+=1
                    notify('开始读曲　《'+task['title']+'》',progress(),stage=stage(),reading=reading)
                if awaiting or running:
                    # Return unused song slots to parallel windows as the queue drains.
                    remaining=min(reviewers,total-finished)
                    limit,extra=windows.adjust(remaining,cpus,budget,reading,running,producers_done)
                    # Waiting items stay in the dispatcher on a downshift.
                    # No worker waits on a permit or cancels a running song.
                    if reported!=(limit,extra):
                        reported=(limit,extra)
                        note='，已开始的歌曲继续核查' if running>limit else ''
                        detail=f'，每次可额外核查 {extra} 个片段' if extra else ''
                        notify(f'全曲核查并行上限 {limit} 首'+detail+note,
                               progress(),stage=stage(),review_limit=limit,review_running=running,
                               extra_inferences=extra,available_mb=available)
                    while awaiting and running<limit:
                        i,a,pick=awaiting.popleft()
                        t=jobs[i]
                        active[review.submit(windows.run,check,t,a,pick,HOME,CACHE,cancel)]=('review',i)
                        running+=1
                        notify('《'+t['title']+'》　第二轮 · 进入全曲核查',progress(),stage=stage(),
                               matched=matched,review_running=running)
                monitor.report(notify,progress(),available,reading,running)
                done,_=wait(active,timeout=.2,return_when=FIRST_COMPLETED)
                for f in done:
                    cancel()
                    kind,index=active.pop(f)
                    if kind=='read':
                        t=jobs[index[0]]
                        try:a,cached=f.result()
                        except Exception as e:
                            raise ValueError('无法读取《'+t['title']+'》，请检查音频是否完整。'+str(e)[:160]) from e
                        if cached:used+=len(index)
                        read+=len(index)
                        if a.get('beatWarning'):notify('《'+t['title']+'》'+a['beatWarning'])
                        ready.extend((i,a) for i in index)
                        notify('《'+t['title']+'》'+('　复用音频分析' if cached else '　读曲完成')+'，进入第一轮匹配',
                               progress(),stage=stage(),read=read)
                        continue
                    t=jobs[index]
                    if kind=='match':
                        a,pick,updated=f.result()
                        resolver.pending.pop(t['id'],None)
                        if updated:
                            from audio_engine import _prior
                            tag='-'.join(map(str,_prior(t['dance'])))
                            save_analysis(a,CACHE/(t['digest']+'-'+tag+'.json'))
                            notify('《'+t['title']+'》已补听人声稀疏处，重新核对词句。')
                        recovered=pick.get('recovery') or {}
                        if recovered.get('added') or recovered.get('adjusted'):
                            notify('《'+t['title']+'》核对时间轴后保留 '+str(pick['lines'])+' 行，含重复乐段复核 '+str(recovered.get('repeats',0))+' 行。')
                        matched+=1
                        awaiting.append((index,a,pick))
                        continue
                    t,a,pick=f.result()
                    results[index]=(t,a,pick)
                    finished+=1
                    r=a['fullRhythm'];v=pick['fullLyrics']
                    if pick.get('reviewWarnings'):
                        notify('《'+t['title']+'》'+' '.join(pick['reviewWarnings']),review=pick['reviewWarnings'])
                    w='' if v.get('skipped') else (str(v['lines'])+' 行、'+str(v['words'])+' 个字词' if v.get('complete') else '核词未完成')
                    pulse=str(r['beats'])+' 拍' if r.get('complete') else '节拍依据不完整'
                    reuse=[label for label,item in [('节拍',r),('歌词',v)] if item.get('cached')]
                    saved='　·　复用已核查的'+'和'.join(reuse) if reuse else ''
                    notify('《'+t['title']+'》　'+pulse+('　·　'+w if w else '')+saved,progress(),stage=stage(),finished=finished,
                           audit=dict(beatComplete=r.get('complete'),beats=r.get('beats'),bars=r.get('barsAfter',r.get('bars')),
                                editionAnchors=v.get('editionAnchors',0),addedWords=v.get('editionChanges',0),
                                exactLocal=bool(t.get('borrowed')),source=pick.get('mode'),
                                phase=r.get('changed'),lyricComplete=v.get('complete'),skipped=v.get('skipped',False),
                                status=v.get('status'),initial=v.get('initialCoverage'),final=v.get('coverage'),
                                rejected=v.get('rejected',0),revised=v.get('changedDraft',False),
                                words=v.get('words'),changed=v.get('changed',0),beatHit=r.get('cached'),wordHit=v.get('cached')))
        except BaseException:
            for future in active:future.cancel()
            raise
    cancel()
    return results,used

def workspace(parent,cancel):
    work=os.environ.get('DANCE_WORK_DIR')
    if not work:return tempfile.TemporaryDirectory(prefix='舞会整理-',dir=parent)
    from contextlib import nullcontext
    folder=Path(work)
    if not folder.is_absolute() or folder.parent.resolve()!=parent or not folder.is_dir():
        raise ValueError('临时工作目录不可用。')
    for _ in range(500):
        cancel()
        if (folder/'ready').is_file():return nullcontext(folder)
        time.sleep(.02)
    raise ValueError('助手未能初始化本次任务。')

def local_edits(folder,jobs):
    # resolve_music has checked the SHA-256 of each audio file. An explicit
    # word-timed LRC alongside that exact copy survives a second ZIP import.
    # Prefer the user's file within the ZIP. Never traverse external links.
    from ingest import linked,readtext
    from second_pass import validate
    from ctc_clock import cues
    count=0
    for job in jobs:
        if job.get('sidecar') or not job.get('relative'):continue
        path=(folder/job['relative']).with_suffix('.lrc')
        try:
            if (not path.is_file() or linked(path) or not path.resolve().is_relative_to(folder.resolve())
                    or not 0<path.stat().st_size<=500000):continue
            body=readtext(path.read_bytes())
            rows=cues(body)
            if (len(body)>130000 or not 1<=len(rows)<=1200 or len(rows)!=len(body.splitlines())
                    or sum(len(r['words']) for r in rows)>5000):continue
            validate(body,rows[-1]['end'])
        except (OSError,ValueError,IndexError,KeyError,TypeError,RuntimeError,OverflowError):continue
        job['sidecar']=body
        job['localEdit']=True
        count+=1
    return count

def assemble(input_path,offline,marker):
    from ingest import Library,project_of
    from resolver import Resolver
    def cancel():
        if marker and marker.exists():raise Cancelled()
    cancel()
    if not input_path.exists():raise ValueError('路径不存在，请重新选择舞会 ZIP 或文件夹。')
    if input_path.parent==input_path:raise ValueError('请选择具体的舞会素材文件夹。')
    import single
    target_dir=input_path if input_path.is_dir() else input_path.with_suffix('')
    parent=input_path.parent
    target=target_dir/'舞会投屏.exe'
    single.ensure_target(target)
    notify('正在核对歌单和音频。只更新播放器，音乐保持原样。',1)
    start=time.monotonic()
    with workspace(parent,cancel) as scratch:
        root=Path(scratch)/'成品'
        inner=root/'播放文件';inner.mkdir(parents=True)
        with Library(input_path) as src:
            manifest,jobs,styles=project_of(src,inner,notify,cancel)
        single.resolve_music(input_path,target_dir,jobs)
        if input_path.is_file() and target_dir.is_dir():
            edited=local_edits(target_dir,jobs)
            if edited:notify('沿用 '+str(edited)+' 首已核对原曲的同名逐字歌词。')
        from dance_store import lookup_jobs
        size=len(jobs)
        ready=lookup_jobs(jobs,notify,cancel)
        todo=[t for t in jobs if t['id'] not in ready]
        notify(f'舞曲库命中 {len(ready)}/{size} 首，直接沿用词与拍。另有 {len(todo)} 首需要处理。',4,stage='匹配舞曲库')
        unique=len({(j['digest'],j['dance']) for j in todo})
        available=free_mb()
        cores=os.cpu_count() or 2
        budget=headroom(available,memory()[1])
        readers,lookup,_=resources(max(1,len(todo)),cores,budget)
        if todo:tune_threads(cores,min(readers,unique))
        from review_workers import review_ceiling
        reviewers=review_ceiling(max(1,len(todo)),cores)
        # Reuse intermediate tensors across short windows when RAM permits.
        os.environ['DANCE_CTC_ARENA']='1' if budget and budget>=3700 else '0'
        limits=min(readers,unique),lookup,reviewers
        notice='已选择离线模式。' if offline else '联网核对曲名、演唱者、专辑和舞种。音频与实唱听写留在本机。'
        resolver=None
        processed,used=[],0
        if todo:
            notify(f'待处理 {len(todo)} 首　·　初始并行读曲 {limits[0]} 首、匹配 {lookup} 首，全曲核查最多 {reviewers} 首。'+notice,
                   5,stage='正在并行处理',workers=limits,available_mb=available,
                   asr_threads=os.environ['DANCE_ASR_THREADS'],review_threads=os.environ['DANCE_REVIEW_THREADS'])
            from gpu_dispatch import running
            with running(HOME,available,notify) as refresh, Resolver(offline,CACHE.parent,cancel) as resolver:
                processed,used=process_tracks(todo,resolver,cancel,limits,refresh)
        results=sorted([*ready.values(),*processed],key=lambda v:v[0]['id'])
        cancel()
        notify('',88,stage='第二轮结束，正在筛选需要单独处理的曲目' if todo else '已从舞曲库载入整场',resource_status='')
        net=resolver.status() if resolver else {}
        if not offline:
            for label,v in net.items():
                msg=v.get('message') or v.get('reason') or ''
                notify(label+' · '+str(v.get('requests',0))+' 次请求'+(' · '+msg if msg else ''))
        from third_pass import finish_event
        selected,adjusted=finish_event(results,target,HOME,CACHE,cancel,notify,offline=offline)
        requests=sum(t.get('_thirdNet',0) for t,_,_ in results)
        if requests:net['单曲版本复核']=dict(requests=requests)
        for task,a,pick in processed:
            if a['fullRhythm'].get('complete') and pick['fullLyrics'].get('complete'):
                resolver.store(task,a,pick)
        notify('正在写入同步歌词和节拍，逐项验证音频与播放器。',94,stage='正在生成播放器')
        counts=build(root,manifest,styles,results,not offline,cancel)
        from review import report,needs_listen,rhythm_pending
        report(root,results,net,offline)
        cancel()
        notify('正在打包歌词、网页和节拍，并校验原曲路径。',95,stage='正在校验原曲路径')
        single.finish(root,Path(scratch),target,jobs,cancel)
        from local_editions import remember
        remember(CACHE,target_dir,processed)
        from cut_lyrics import remember as remember_clocks
        remember_clocks(CACHE,processed)
        saved=resolver.commit() if resolver else 0
        if saved:notify('已保存 '+str(saved)+' 首歌曲的指纹提示，供后续检索时参考。')
        missing=[t['id'] for t,_,p in results if p['mode']=='beats' and not p.get('instrumental')]
        for t,_,p in results:
            if t['id'] in missing:
                note=('已取得多站核对的原词，待定位唱段。' if (p.get('sourceComparison') or {}).get('pending')
                      else '未匹配歌词，保留节拍。请人工判断是否为器乐曲。')
                notify(f"{t['id']:02}《{t['title']}》{note}")
        done='共 {} 首　·　联网校准 {}　·　本地歌词 {}　·　仅重拍 {}'.format(size,counts['online'],counts['local'],counts['beats'])
        incomplete=sum(not a['fullRhythm']['complete'] or not (p['fullLyrics']['complete'] or p['fullLyrics'].get('skipped')) for _,a,p in results)
        pending=sum(needs_listen(p) or rhythm_pending(a) for t,a,p in results)
        if selected:done+=f'　·　第三轮复核 {selected} 首，调整 {adjusted} 首'
        if pending:done+=f'　·　剩余 {pending} 首待回听，见核对页'
        if incomplete:done+=f'　·　{incomplete} 首核查未完成'
        summary=f"共 {size} 首　库命中 {len(ready)}　有词 {size-counts['beats']}　缺词待判断 {len(missing)}"
        if pending:summary+=f'　待回听 {pending}'
        if incomplete:summary+=f'　核查未完成 {incomplete}'
        notify(done,100,output=str(target),launch=str(target),cache_hits=used,seconds=round(time.monotonic()-start,1),
               network_requests=sum(v.get('requests',0) for v in net.values()),library_saved=saved,
               third_checked=selected,third_changed=adjusted,result_summary=summary,
               database_hits=len(ready),unmatched_tracks=missing)
    return 0
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('source')
    parser.add_argument('--offline',action='store_true')
    modes=parser.add_mutually_exclusive_group()
    for mode in ('display-only','strength-only','rhythm-only','refine-only'):
        modes.add_argument('--'+mode,dest='mode',action='store_const',const=mode)
    parser.add_argument('--plan')
    parser.add_argument('--cancel-file')
    args=parser.parse_args()
    try:
        marker=Path(args.cancel_file) if args.cancel_file else None
        source=Path(args.source).expanduser()
        if bool(args.plan)!=(args.mode=='refine-only'):
            raise ValueError('单曲优化需要指定一份处理计划。')
        if args.mode:
            from display_update import update
            if args.mode=='rhythm-only':
                os.environ.setdefault('DANCE_GPU','beat')
            def cancel():
                if marker and marker.exists():raise Cancelled()
            if source.is_file() and source.suffix.lower()=='.zip':
                source=source.with_suffix('')
            if args.mode=='refine-only':
                from third_pass import read_plan
                plan=read_plan(Path(args.plan))
                return update(source.absolute(),workspace,notify,cancel,args.mode,plan=plan,offline=args.offline)
            return update(source.absolute(),workspace,notify,cancel,args.mode)
        return assemble(source.resolve(),args.offline,marker)
    except Cancelled:
        notify('已取消。原始素材未修改。');return 130
    except Exception as err:
        if os.environ.get('DANCE_DEBUG'):traceback.print_exc()
        if isinstance(err,zipfile.BadZipFile):
            msg='播放器文件损坏，未覆盖原文件。' if args.mode else '无法读取 ZIP，请确认文件完整且未加密。'
        else:msg=str(err)[:500]
        notify('未完成。'+msg);return 1
if __name__=='__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    raise SystemExit(main())

