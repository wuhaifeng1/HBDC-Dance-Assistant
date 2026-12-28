from pathlib import Path
import base64,hashlib,json,quickjs
from online import script
root=Path(__file__).resolve().parent
assets=root/'投屏'
def read(p):return p.read_text('utf-8-sig')

def release_id(row):
    if row.get('provider') and row.get('id'):
        return row['provider'],str(row['id'])

def source_digest(row):
    # Ranking enriches a copy of a provider record. Keep only immutable
    # release data here, including independent plain and word-timed versions.
    fields=[row.get(k) or None for k in ('trackName','artistName','albumName','duration',
                                        'syncedLyrics','plainLyrics','lyricsfile')]
    return hashlib.sha256(json.dumps(fields,ensure_ascii=False,separators=(',',':'))
                          .encode('utf8','surrogatepass')).hexdigest()

class Matcher:
    def __init__(self):
        c=quickjs.Context()
        c.set_memory_limit(190*1024*1024)
        c.set_max_stack_size(2048*1024)
        c.add_callable('decode64',lambda s:base64.b64decode(s).decode('latin1'))
        c.eval('globalThis.window=globalThis;globalThis.atob=decode64;globalThis.chars='+json.dumps(read(assets/'han-map.txt')))
        for p in (assets/'歌词.js',assets/'text-align.js',root/'join.js'):c.eval(read(p))
        self.ctx=c
        self.run=c.get('runMatch')
        c.set_time_limit(12)
    def refine_clock(self,path,analysis,choice,record):
        from repeat_verify import verified_repeats
        params=dict(lrc=choice['lrc'],text=record['syncedLyrics'],seconds=analysis['duration'],
                    script=script(analysis['lrc']))
        refine=self.ctx.get('refineClock')
        result=json.loads(refine(json.dumps(params,ensure_ascii=False)))
        if result['plan']:
            params['confirmed']=verified_repeats(path,result['plan'])
            result=json.loads(refine(json.dumps(params,ensure_ascii=False)))
        return result
    def pick(self,job,analysis,records):
        local=[]
        if job['sidecar']:local.append(dict(text=job['sidecar'],local=True,sidecar=True))
        if analysis.get('embedded'):local.append(dict(text=analysis['embedded'],local=True))
        from recordings import candidate_clocks
        # A dance arrangement can share the opening of a different release.
        # A good tempo fit there must not break a tie for the entire song.
        variant=(job.get('editionProfile') or {}).get('mode')=='variant'
        inputs=local+(records if variant else candidate_clocks(records,analysis))
        raw=analysis['lrc'] if analysis['source']=='asr' else ''
        try:
            # Voice evidence must pass independently of any tempo tie-break.
            item=json.loads(self.run(json.dumps(dict(seconds=analysis['duration'],asr=raw,
                script=script(raw),records=inputs),ensure_ascii=False)))
        except (ValueError,quickjs.JSException,TypeError):
            item={'mode':'beats','which':-1,'stats':{},'metrics':[],'guide':'','warning':'歌词对齐异常，已回退为重拍。'}
        self.ctx.gc()
        idx=item['which']
        matched=inputs[idx] if 0<=idx<len(inputs) else {}
        # 'which' indexes this one ranked list (including local entries).
        # Preserve the identity even for a tentative best match: an offset
        # check may later accept it after hearing additional evidence.
        release=release_id(matched)
        if release and not matched.get('local'):
            item['_sourceBinding']=(*release,source_digest(matched))
        item['reference']=matched.get('id') or 0
        if matched.get('voiceClock'):item['voiceClock']=matched['voiceClock']
        if matched.get('positionClock'):item['positionClock']=matched['positionClock']
        item['candidate']=str(matched.get('artistName',''))[:100]
        item['record']={k:matched.get(k) for k in ('trackName','artistName','albumName','duration','id','provider','url','note','metaScore','artistConflict','artistMatch','titleMatch')}
        if (item.get('stats') or {}).get('partial') and item['mode']=='online':
            item['record']['note']='仅保留实唱和原版行时间都能核对的部分歌词'
        item['reports']=[]
        item['candidates']=len(records)
        item['local_name']='同名定时歌词' if matched.get('sidecar') else '音频内嵌歌词'
        meta=[]
        for r in item['metrics']:
            row=inputs[r['i']]
            if row.get('local') or not row.get('id'):continue
            item['reports'].append(({k:row.get(k) for k in ('provider','id','trackName','artistName','albumName','duration','url','metaScore','note')},r,r['i']==idx))
            if row.get('provider')!='LRCLIB':continue
            record={k:row.get(k) for k in ['id','trackName','artistName','duration','synced']}
            if r['pass']:record['check']={k:r[k] for k in ('matched','score','coverage')}
            meta.append(record)
        meta.sort(key=lambda r:r['id']!=item['reference'])
        item['choices']=meta[:5] if matched.get('provider')=='LRCLIB' else []
        return item

