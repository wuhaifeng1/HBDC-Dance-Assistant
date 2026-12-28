"""Metadata search, acoustic hints, alternate titles and independent checks of sung phrases."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import os, threading,re
import online as lr
import cn_music as music
import video_lookup as video
import lyric_sources
import lookup_candidates
from original_choice import choose,for_review
from identity import metadata,rank,field,norm,similar,usable,artist_score,version
from matching import Matcher,release_id,source_digest
from library_match import Library

def _selected_source(pick,rows):
    """Find the exact input that won, never the first row with the same ID."""
    record=pick.get('record') or {}
    release=release_id(record)
    if not release:return None
    candidates=[r for r in rows if release_id(r)==release]
    binding=pick.get('_sourceBinding')
    if binding:
        if not isinstance(binding,(list,tuple)) or len(binding)!=3:return None
        if tuple(binding[:2])==release:
            candidates=[r for r in candidates if source_digest(r)==binding[2]]
    # Older matchers and indirect release substitutions may not have a
    # binding. Accept a single consistent source, not a mixture of revisions.
    if not candidates or (len(candidates)>1 and len({source_digest(r) for r in candidates})!=1):return None
    source=candidates[0]
    if any(record.get(k) and source.get(k) and record[k]!=source[k]
           for k in ('trackName','artistName','albumName','duration')):return None
    return source

def _review_rows(pick,rows):
    # Several repair steps look up the selected provider ID themselves.
    # Keep other releases for comparison, but never pass a stale revision
    # of the selected release to those steps as if it were the winner.
    release=release_id(pick.get('record') or {})
    if not release:return rows
    selected=_selected_source(pick,rows)
    return [r for r in rows if release_id(r)!=release or r is selected]

def _bind_references(pick,rows):
    pick.pop('fullReference',None)
    pick.pop('plainReference',None)
    pick.pop('sourceLyrics',None)
    selected=_selected_source(pick,rows) if pick.get('mode')=='online' else None
    pick.pop('_sourceBinding',None)
    if selected is None:
        pick.pop('sourceComparison',None)
        return False
    for field,target in (('syncedLyrics','fullReference'),('plainLyrics','plainReference')):
        value=selected.get(field)
        if isinstance(value,str) and value.strip():pick[target]=value
    if not (pick.get('fullReference') or pick.get('plainReference')):
        pick.pop('sourceComparison',None)
        return False
    # Preserve the publication before any trimming, re-timing or edit mapping.
    # A time-stamped release may have a *different* plain text companion.
    pick['sourceLyrics']=dict(syncedLyrics=pick.get('fullReference',''),
                              plainLyrics=pick.get('plainReference',''))
    comparison=pick.get('sourceComparison') or {}
    expected=(*release_id(selected),source_digest(selected))
    if (comparison.get('selected'),str(comparison.get('id')),comparison.get('digest'))!=expected:
        from original_choice import describe
        pick['sourceComparison']=describe(selected,rows)
    return True

def _lr(info,seconds,hint=None):
    ids=[]
    if hint and hint['provider']=='LRCLIB' and hint.get('id'):ids.append(hint['id'])
    rows=lr.lookup(info['title'],info['singer'],seconds,ids,album=info['album'],wanted=info.get('script'))
    return _lr_records(rows)
def _lr_records(rows):
    return [dict(r,provider='LRCLIB',url='https://lrclib.net/api/get/'+str(r['id'])) for r in rows]
def _cn(info,seconds,provider):
    return music.lookup(info['title'],info['singer'],info['album'],seconds,
                        providers=(provider,),limit=3,wanted=info.get('script'),tags=info.get('tags'))
def _ready(info):
    return info['title'] and field(info['title']) and not lr._META.search(info['title'])
def _try(fn,*args):
    try:return fn(*args)
    except Exception:return []
def _strong(x):
    r=x.get('record',{});s=x.get('stats') or {}
    v=x.get('fullLyrics') or {}
    if (not v.get('complete') or x.get('reviewWarnings') or not v.get('words') or
            v.get('aligned',0)<.75*v['words'] or
            sum('需核对版本' in i['kind'] for i in v.get('issues',[]))>=max(2,.2*v['lines'])):return False
    return x['mode']=='online' and not s.get('partial') and r.get('artistMatch') and r.get('titleMatch') and s.get('parts')==3 and s.get('coverage',0)>=.67 and s.get('score',0)>=.64

class Resolver:
    def __init__(self,offline,home,cancel):
        self.offline=offline
        self._worker=threading.local()
        self._catalog_lock=threading.Lock()
        self.lib=Library(Path(home)/'舞曲识别记录')
        self.clock_cache=Path(home)/'音频分析-v1'
        self.cancel=cancel
        self.pending={}
        # Each provider keeps its own rate-limited queue. Local re-listening
        # should never wait for the video service or hold up its requests.
        self.queue=[ThreadPoolExecutor(max_workers=1) for _ in range(6)]
        self.supplement=lyric_sources.Supplement(enabled=not offline)
        self.save=[]
        lr.configure(enabled=not offline,timeout=5,max_requests=4)
        music.configure(enabled=not offline,timeout=4)
    @property
    def matcher(self):
        # QuickJS contexts must be created and used on the same thread.
        if not hasattr(self._worker,'matcher'):self._worker.matcher=Matcher()
        return self._worker.matcher
    def __enter__(self):return self
    def __exit__(self,*args):
        for queue in self.queue:queue.shutdown(wait=True,cancel_futures=True)
    def wait(self,f):
        while True:
            self.cancel()
            try:return f.result(timeout=.35)
            except TimeoutError:continue
    def schedule(self,t,a):
        if t['id'] in self.pending:return
        base=metadata(t);t['identity']=base
        # This is a local ranking signal only. Neither the transcript nor its
        # script label is passed as a parameter to any external service.
        base['script']=lr.script(a.get('lrc','')) if a.get('source')=='asr' else ''
        t['clues']=[];t['library']='';t['channels']=[]
        from recordings import prepare
        prepare(t,a,base,self.clock_cache)
        jobs=[];self.pending[t['id']]=jobs
        if self.offline or t.get('sidecar') or t.get('localEdit') or a.get('embedded'):return
        self.start(t,a)
    def _search(self,info,seconds,hint=None):
        """Use the same provider set for all languages and saved catalogue ids."""
        return [self.queue[0].submit(_try,_lr,info,seconds,hint),
                self.queue[1].submit(_try,_cn,info,seconds,'ne'),
                self.queue[5].submit(_try,_cn,info,seconds,'kg')]
    def start(self,t,a):
        if self.offline or t.get('localEdit'):return
        jobs=self.pending[t['id']]
        info=t['identity']
        try:
            with self._catalog_lock:hint=self.lib.lookup(t['digest'],a['fp']) if a.get('fp') else None
        except (OSError,ValueError,TypeError):hint=None
        if hint and usable(hint.get('title')):
            t['library']='同一文件' if hint['match']=='exact' else '片段相似'
            # Keep the local title as the primary query, especially when the
            # catalog title also contains a translation. A hint is not a rename.
            if not _ready(info):
                info['title']=field(hint['title'])
            elif norm(info['title'])!=norm(hint['title']):
                info['alternates'].insert(0,field(hint['title']))
            info['singer']=info['singer'] or usable(hint.get('singer'))
            info['album']=info['album'] or usable(hint.get('album'))
        if not _ready(info):return
        jobs.extend(self._search(info,a['duration'],hint))
        t['channels'].extend(('LRCLIB','网易云音乐','酷狗音乐'))
    def recover_gaps(self,t,a,rows,pick):
        """An accepted match can still omit a verse. Recheck the local mix,
        including songs whose performer is missing or has a different alias."""
        st=pick.get('stats') or {}
        rec=pick.get('record') or {}
        if (self.offline or a.get('source')!='asr' or t.get('sidecar') or a.get('embedded')
                or pick['mode'] not in ('online','beats') or not rec.get('titleMatch')
                or not 40<=a['duration']<=600 or not rec.get('id')
                or st.get('parts',0)<2 or st.get('phrases',0)<5 or st.get('matched',0)<28
                or st.get('score',0)<.64 or st.get('coverage',0)<.56):return pick
        script=t['identity'].get('script')
        lang={'han':'zh','ko':'ko','ja':'ja','latin':'en'}.get(script)
        def record(p):
            return _selected_source(p,rows) or {}
        target=record(pick)
        if not lang or lr.script(target.get('syncedLyrics') or target.get('plainLyrics') or '')!=script:return pick
        from gap_listen import _holes,listen_gaps
        from audio_engine import combine_vocals
        holes=list(_holes(a['lrc'],a['duration']))
        clock=st.get('clock') or {}
        sparse=st.get('span',0)<.55 or pick['mode']=='beats' or rec.get('artistConflict')
        suspect=(st.get('partial') or clock.get('missing',0)>=2 or (sparse and
                 (len(holes)>=2 or any(end-start>=850 for start,end in holes))))
        final=pick
        if holes and suspect and not a.get('gapListenV1'):
            self.cancel()
            extra=self.wait(self.queue[3].submit(_try,listen_gaps,t['path'],lang,a['lrc'],a['duration']))
            if extra:
                combined=combine_vocals(a['lrc'],extra)
                new=choose(t,dict(a,lrc=combined),rows,self.matcher)
                improved=new.get('stats') or {}
                chosen=new.get('record') or {}
                # A sparse result may trigger new listening. Require independent
                # improvement and never switch a confirmed artist or release.
                if (new['mode']=='online' and chosen.get('titleMatch')
                        and (pick['mode']!='online' or
                             _selected_source(new,rows) is target)
                        and (not rec.get('artistMatch') or chosen.get('artistMatch'))
                        and lr.script(new['lrc'])==script and improved['matched']>=st['matched']+4
                        and improved['score']>=st['score']-.045 and improved['parts']>=st['parts']
                        and improved['span']>st['span']+.008 and new['lines']>=st['lines']
                        and (not clock or improved.get('clock',{}).get('anchors',0)>=clock['anchors'])):
                    final=new
                    a.update(lrc=combined,additionalVocals=lang,gapListenV1=True)
        if final['mode']!='online':return pick
        quality=final['stats'].get('clock') or {}
        fix={}
        if (quality.get('anchors',0)>=14 and quality['median']<=.22 and quality['missing']
                and not t['identity'].get('edited') and record(final).get('syncedLyrics')):
            self.cancel()
            fix=_try(self.matcher.refine_clock,t['path'],a,final,record(final)) or {}
            if fix.get('lrc'):
                final=dict(final,lrc=fix['lrc'],lines=len(fix['lrc'].splitlines()))
                final['stats']=dict(final['stats'],lines=final['lines'])
        if final is not pick or a.get('gapListenV1'):
            final['recovery']=dict(reheard=bool(a.get('gapListenV1')),added=final['lines']-st['lines'],
                 repeats=fix.get('repeats',0),adjusted=fix.get('adjusted',0))
        return final
    def retry_sparse(self,t,a,rows,pick):
        """Re-listen only with independent evidence for a particular version.
        Keep the original acceptance thresholds and never upload the recording.
        """
        st=pick.get('stats') or {}
        rec=pick.get('record') or {}
        if (self.offline or pick['mode']!='beats' or a.get('source')!='asr'
                or not rec.get('artistMatch') or not rec.get('titleMatch')
                or not rec.get('id') or (rec.get('metaScore') or 0)<.8
                or st.get('parts',0)<2 or st.get('matched',0)<18
                or st.get('coverage',0)<.58 or st.get('score',0)<.62
                or st.get('span',1)>=.29 or not 40<=a['duration']<=600):
            return pick
        target=_selected_source(pick,rows)
        if not target:return pick
        script=lr.script(target.get('syncedLyrics') or target.get('plainLyrics') or '')
        lang={'han':'zh','ko':'ko','ja':'ja','latin':'en'}.get(script)
        if not lang or script!=t['identity'].get('script'):return pick
        from audio_engine import retry_vocals,combine_vocals
        self.cancel()
        extra=self.wait(self.queue[3].submit(_try,retry_vocals,t['path'],lang))
        if not extra:return pick
        combined=combine_vocals(a['lrc'],extra)
        # Different releases can share the vocal but have different line
        # timings. Re-score every candidate against the extra local anchors.
        best=choose(t,dict(a,lrc=combined),rows,self.matcher)
        evidence=best.get('stats') or {}
        chosen=best.get('record') or {}
        if (best['mode']=='online' and chosen.get('artistMatch') and chosen.get('titleMatch')
                and (chosen.get('metaScore') or 0)>=.8 and lr.script(best['lrc'])==script
                and evidence.get('matched',0)>st['matched'] and evidence['parts']>=st['parts']):
            a.update(lrc=combined,additionalVocals=lang)
            return best
        return pick
    def retry_unmatched(self,t,a,rows,pick):
        """A final metadata lead still has to match the *current* recording."""
        info=t['identity']
        if (self.offline or pick.get('mode')!='beats' or t.get('sidecar') or t.get('localEdit')
                or a.get('embedded') or a.get('source')!='asr' or not a.get('lrc')
                or not _ready(info) or not info.get('script') or not usable(info.get('singer'))
                or '伴奏' in info.get('tags',()) or not 40<=a['duration']<=600):
            return pick
        self.cancel()
        candidates=self.wait(self.queue[0].submit(lr.recheck,info['title'],info['singer'],
                                                   a['duration'],info['script'],self.cancel))
        self.cancel()
        seen={str(r.get('id')) for r in rows if r.get('provider')=='LRCLIB'}
        extra=_lr_records([r for r in candidates if str(r['id']) not in seen
                           and artist_score(info['singer'],r['artistName'])==1
                           and version(r['trackName'])==info.get('tags',set())])
        if not extra:return pick
        test=choose(t,a,rows+extra,self.matcher)
        rec=test.get('record') or {}
        st=test.get('stats') or {}
        # A same-name recording or a single successful hook is insufficient.
        if (test.get('mode')!='online' or rec.get('provider')!='LRCLIB'
                or not any(r['id']==rec.get('id') for r in extra)
                or not rec.get('titleMatch') or not rec.get('artistMatch')
                or not st.get('pass') or st.get('partial') or st.get('parts')!=3
                or st.get('matched',0)<28 or st.get('phrases',0)<5
                or st.get('coverage',0)<.67 or st.get('score',0)<.64):
            return pick
        rows.extend(extra)
        t['channels'].append('无词补查 · 实唱核对')
        return test
    def resolve(self,t,a,*,manual=False):
        """Use the normal title/artist sources for a batch. Only an explicit
        single-track rematch expands an unsuccessful search or re-listens."""
        self.schedule(t,a)
        info=t['identity']
        jobs=self.pending[t['id']]
        if not jobs:
            pick=self.matcher.pick(t,a,[])
            if t.get('chartName') and pick['mode']=='local':
                pick['local_name']=t['chartName']
            if self.offline or t.get('localEdit') or pick['mode']=='local' or not a.get('lrc'):return pick
            if t.get('sidecar') or a.get('embedded'):self.start(t,a)
        seconds=a['duration']
        rows=[r for f in jobs for r in self.wait(f)]
        def evaluate():
            rows[:]=lookup_candidates.pool(info,rows,seconds)
            return choose(t,a,rows,self.matcher)
        pick=evaluate()
        if not _ready(info) or pick['mode']=='local':
            _bind_references(pick,rows)
            return pick
        need=pick['mode']=='beats' or pick['record'].get('artistConflict')
        # A saved LRCLIB ID identifies a past recording, never a guarantee
        # that the lyrics still correspond to a newly edited file.
        if need and t.get('library') and sum(r.get('provider')=='LRCLIB' for r in rows)==1:
            rows.extend(self.wait(self.queue[0].submit(_try,_lr,info,seconds)))
            pick=evaluate()
        if pick['mode']=='beats' and (not manual or not a.get('lrc')):
            # Retain the candidate counts for the review page, never promote
            # a rejected title or send it to the residual repair queue.
            _bind_references(pick,rows)
            return for_review(t,a,rows,pick)
        # A dance name or a short-video alias is a lead only. Never take duration or lyrics from video.
        probe=None
        if manual and (pick['mode']=='beats' or pick['record'].get('artistConflict')
                       or not info['singer'] and (pick.get('stats') or {}).get('parts')!=3):
            probe=self.queue[2].submit(_try,video.lookup,info['title'],info['singer'],info['dance'])
            t['channels'].append('公开视频索引')
        if pick['mode']=='beats' and info['singer'] and re.search('[\u3400-\u9fff]',info['title']):
            extra=self.wait(self.queue[1].submit(_try,music.bilingual,info['title'],info['singer'],seconds))
            if extra:
                t['channels'].append('中英文曲名核对')
                rows.extend(extra)
                pick=evaluate()
        if probe:
            leads=self.wait(probe) or []
            t['clues']=leads[:5]
            if pick['mode']=='beats' or pick['record'].get('artistConflict'):
                queries=[(x.get('trackName'),x.get('artistName')) for x in leads[:5]]
                queries.extend((x,info['singer']) for x in info.get('alternates',[]))
                tried={(norm(info['title']),norm(info['singer']))};n=0
                for title,singer in queries:
                    title=usable(title);singer=usable(singer)
                    pair=norm(title),norm(singer)
                    if pair in tried or not title or not norm(title) or len(title)>75:continue
                    if not singer and norm(title)==norm(info['title']):continue
                    tried.add(pair)
                    other=dict(info,title=title,singer=singer,album='')
                    n+=1
                    t['channels'].append('别名核对')
                    more=[r for f in self._search(other,seconds) for r in self.wait(f)]
                    if more:
                        rows.extend(more)
                        pick=evaluate()
                    if pick['mode']!='beats' or n>=2:break
        # Decide where this recording sits on the release before any gap
        # listening, alternate wording or repeated-chorus reconstruction.
        if (pick['mode']=='online' and not self.offline and not t.get('sidecar')
                and not a.get('embedded') and not pick['stats'].get('partial')):
            from source_priority import inherit
            bound=dict(pick)
            if _bind_references(bound,rows):
                self.cancel()
                try:
                    located=inherit(t,a,bound)
                except (KeyError,TypeError,ValueError,IndexError,ArithmeticError) as exc:
                    pick.setdefault('reviewWarnings',[]).append('原曲位置核对未完成。'+type(exc).__name__)
                else:
                    if located:
                        t['channels'].append('原曲位置核对')
                        return located
        recovered=self.recover_gaps(t,a,rows,pick)
        final=self.retry_sparse(t,a,rows,recovered)
        if (not self.offline and final['mode']=='beats' and a.get('source')=='asr'
                and not t.get('sidecar')):
            from sparse_retry import retry
            try:
                rows=_review_rows(final,rows)
                final=retry(t,a,rows,final,self.matcher,self.cancel)
                if final['mode']=='beats':
                    from offset_check import attempt
                    final=attempt(t,a,rows,final,self.matcher,self.cancel)
                if final['mode']=='beats':
                    final=self.retry_unmatched(t,a,rows,final)
            except Exception as exc:
                self.cancel()
                final.setdefault('reviewWarnings',[]).append('备选版本核查未完成。'+type(exc).__name__)
        def keep_candidates(result):
            record=result.get('record') or {}
            if (result['mode']=='beats' or (result.get('stats') or {}).get('partial')
                    or record.get('artistConflict') or record.get('titleMatch') is False):
                result['_residualCandidates']=rank(info,rows,seconds)
            return result
        if self.offline or final['mode']!='online' or t.get('sidecar') or a.get('embedded'):
            _bind_references(final,rows)
            return keep_candidates(for_review(t,a,rows,final))
        from second_pass import review
        final=review(t,a,_review_rows(final,rows),final,self.matcher,self.cancel)
        # Use the actually selected release, including a version replacement
        # in second_pass. Never import a nearby title or a rejected candidate.
        rows=_review_rows(final,rows)
        if _bind_references(final,rows):
            # Supplement only after review has resolved the release. The
            # independent worker keeps metadata search and audio checks moving.
            self.cancel()
            agreements=_try(lyric_sources.witnesses,final,rows)
            if agreements:final['extraWitness']=agreements
            extra=self.wait(self.queue[4].submit(_try,lyric_sources.collect,final,rows,self.supplement))
            if extra:
                final['editionSources']=extra
                if any(s['kind']=='amll' for s in extra):
                    t['channels'].append('AMLL 逐字与声部')
            from alternate_verse import collect
            self.cancel()
            variants=self.wait(self.queue[0].submit(_try,collect,t,a,final,rows))
            if variants:
                final['verseSources']=variants
                t['channels'].append('分段版本比对')
        return keep_candidates(final)
    def store(self,t,a,pick):
        if _strong(pick):
            r=pick['record']
            meta=dict(title=r['trackName'],singer=r['artistName'],album=r['albumName'] or '',provider=r['provider'],id=r['id'])
            self.save.append((t['digest'],a['fp'],meta))
    def commit(self):
        saved=0
        for job in self.save:
            try:saved+=int(bool(self.lib.remember(*job)))
            except Exception:pass
        return saved
    def status(self):
        return {'LRCLIB':lr.status(),'中文曲库':music.status(),'视频索引':video.status(),
                'AMLL':dict(self.supplement.stats)}
