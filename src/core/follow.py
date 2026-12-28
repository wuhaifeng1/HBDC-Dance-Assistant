"""Read-only word timing experiment for the dance assistant.

Only operate on existing timed lyrics, using the edited recording as the clock.
No track-specific rules. Call process with one shared Clock across a playlist.
"""
import re
import replica
from ctc_clock import cues
from clock_scan import scan

def candidate(row, evidence, guide):
    w=row['words']
    a,b=evidence.get('a'),evidence.get('b')
    if not a or not b or len(w)!=len(a) or len(a)!=len(b):return
    old=[v['start'] for v in w]
    starts=[round((p[0]+q[0])/2,3) for p,q in zip(a,b)]
    ok=[];strong=0;review=False
    for j,(p,q) in enumerate(zip(a,b)):
        stable=abs(p[0]-q[0])<=.145
        sure=stable and max(p[2],q[2])<=20 and min(p[2],q[2])<=6 and min(p[1],q[1])>=-6.25
        if sure and min(p[1],q[1])>=-2.6:strong+=1
        # A contraction may be written as just the stem in the independent
        # full-song transcript. Check two succeeding words before accepting.
        text=w[j]['text'].lower().strip().replace('’',"'")
        if abs(starts[j]-old[j])>.2 and re.search('[a-z]',text):
            # Require either a very clear prediction in both windows or
            # support from the continuous transcript.
            confirmed=any(tk==text and abs(ts-starts[j])<=.16 for tk,ts in guide)
            clear=max(p[2],q[2])==0 and min(p[1],q[1])>-.5
            if "'" in text or min(p[1],q[1]) < -3.5 or not (confirmed or clear):
                review=True
        if not sure and stable and "'" in text and j+2<len(w):
            seq=[text.split("'")[0]]+[v['text'].lower().strip() for v in w[j+1:j+3]]
            sure=any(all(word==ref and abs(t-pos)<=.12 for (word,t),ref,pos in
                     zip(guide[k:k+3],seq,starts[j:j+3])) for k in range(len(guide)-2))
        ok.append(sure)
    if sum(ok)<.8*len(ok) or strong<1:return
    # Never redistribute the unused time amongst weak words.
    if any(not good and abs(u-v)>.2 for good,u,v in zip(ok,old,starts)):return
    result=[v if good and abs(u-v)>.10 else u for good,u,v in zip(ok,old,starts)]
    if max(abs(u-v) for u,v in zip(result,old))<.24:return
    if any(y-x<.075 for x,y in zip(result,result[1:])):return
    return result,'review' if review or strong<len(w)*.55 else 'align'

def refine(raw,guide,path,duration,evidence,allow_review=False,clock=None):
    before=cues(raw)
    if not before:return [],[],{}
    repaired,_=replica.repair(raw,guide,path)
    rows=cues(repaired)
    timeline=[(w['text'].strip().lower(),w['start']) for r in cues(guide) for w in r['words']]
    protected={i for i,(a,b) in enumerate(zip(before,rows)) if a!=b}
    if evidence is None:
        evidence=scan(clock,path,before,protected)
    diag={i:'repeat' for i in protected}
    for i,original in enumerate(before):
        if i in protected:continue
        trial=candidate(original,evidence.get(str(i),{}),timeline)
        if not trial:continue
        starts,mode=trial
        if mode=='review' and not allow_review:continue
        row=rows[i]
        stop=rows[i+1]['start'] if i+1<len(rows) else duration
        if starts[0]<0 or starts[-1]+.145>stop:continue
        if i and rows[i-1]['end']>starts[0]:
            prev=rows[i-1]
            if i-1 in protected or starts[0]<prev['words'][-1]['start']+.18:continue
            prev['end']=starts[0]
        row['start']=starts[0]
        row['end']=min(stop,max(row['end'],starts[-1]+.42))
        for item,t in zip(row['words'],starts):item['start']=t
        diag[i]=mode
    return before,rows,diag

def process(song,path,clock,allow_review=False):
    """Return time data only. A low-confidence trial must be explicitly requested."""
    raw=song.get('lrc','')
    if not raw:return [],[],{}
    return refine(raw,song.get('guide',''),path,song['duration'],None,allow_review,clock)

def apply(song,path,evidence,allow_review=False):
    return refine(song['lrc'],song.get('guide',''),path,song['duration'],evidence,allow_review)
