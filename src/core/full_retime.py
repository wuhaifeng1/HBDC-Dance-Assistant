"""Whole-set, per-token corrections. Never relocate a word based on a single vote."""
from statistics import median
import copy
def normalized(w):return ''.join(c for c in w.strip().lower() if c.isalnum())
def group(ps):
    if not ps:return (0,0,0,0,0)
    def quality(g):
        return (sum(1.3 if p[2]<2 and p[1]>-5 else .9 if p[2]<=6 else .48 for p in g),-abs(g[0][0]-g[-1][0]))
    ps=sorted(tuple(v) for v in ps)
    g=max(([v for v in ps if 0<=v[0]-p[0]<=.154] for p in ps),key=quality)
    strong=sum(p[2]<=2 and p[1]>=-5.6 for p in g)
    fair=sum(p[2]<=8 and p[1]>=-8 for p in g)
    return (round(median(v[0] for v in g),3),len(g),strong,fair,round(g[-1][0]-g[0][0],3))

def estimates(line,a,more,extended):
    words=line['words'];n=len(words)
    old=[w['start'] for w in words]
    allv=[v for v in [a,*more,*extended] if v and len(v)==n]
    broad=[g for g in extended if len(g)==n]
    rows=[]
    for k,s in enumerate(old):
        pts=[v[k] for v in allv if v[k]]
        t,m,h,f,spread=group(pts)
        if len(broad)>=2 and k>=n-2:
            moretime=group([v[k] for v in broad if v[k]])
            if moretime[1]>=2 and moretime[2]>=1 and moretime[3]>=2 and moretime[0]>line['end']-.16:
                t,m,h,f,spread=moretime
        if not pts:t=s
        rows.append((t,m,h,f,spread))
    return rows

def fix(d,original,primary,second,extra,guide,bridges=None,korean=None):
    """Return lyrics with estimates, and an audit record for each individual timestamp."""
    rows=copy.deepcopy(original);N=len(rows)
    records=[]
    overlaps={z['line'] for z in d.get('noteOverlap',[])}
    # Protect the overlapping first voice while recalibrating its neighbors.
    guideIndex={}
    for r in guide:
        for w in r['words']:
            guideIndex.setdefault(normalized(w['text']),[]).append(w['start'])
    for j,line in enumerate(rows):
        key=str(j);w=line['words'];n=len(w)
        old=[v['start'] for v in w]
        delta=[round(v-u,4) for u,v in zip(old,old[1:])]
        flat=n>=4 and max(delta)-min(delta)<.008
        cross=[v for v in (bridges or {}).get(key,[]) if len(v)==n and all(v)]
        votes=list(second.get(key,[]))+cross
        specialist=(korean or {}).get(key,[])
        if len(specialist)==n:votes.append([p if p and p[1]>-90 else None for p in specialist])
        hits=estimates(line,primary['rows'][key],votes,extra.get(key,[]))
        confirmed=[m>=2 and (h>=2 or (h>=1 and f>=2) or f>=3) for t,m,h,f,spread in hits]
        anchor_count=sum(confirmed)
        # A run of repeated words cannot be matched to the nearest occurrence
        # independently. Require an ordered, multi-window phrase with anchors.
        keys=[normalized(v['text']) for v in w]
        order=all(hits[k+1][0]-hits[k][0]>=.061 for k in range(n-1))
        joint=bool(cross and n>=4 and order and min(x[1] for x in hits)>=4
                   and anchor_count>=max(2,.48*n) and j not in overlaps and j+1 not in overlaps)
        seq=[];rank=[];check=[]
        for k,(s,(t,m,h,f,span)) in enumerate(zip(old,hits)):
            value=normalized(w[k]['text']);supported=False;reason=''
            near=guideIndex.get(value,[])
            was=any(abs(s-u)<.085 for u in near);now=any(abs(t-u)<.09 for u in near)
            jump=abs(s-t)
            if m>=2 and jump>=.125 and j not in overlaps and j+1 not in overlaps:
                local=sum(confirmed[max(0,k-3):min(n,k+4)])
                if confirmed[k] and (anchor_count>=2 or h>=2 or now):
                    reason='多窗一致';supported=True
                elif m>=3 and (span<=.135 or m>=4) and local>=1 and (anchor_count>=max(2,n*.50) or (flat and anchor_count>=2)):
                    reason='邻词辅助';supported=True
                elif m>=2 and f>=1 and span<=.09 and local>=2 and anchor_count>=.6*n:
                    reason='邻词辅助';supported=True
                if cross and len(cross)>=2 and max(abs(z[k][0]-t) for z in cross)<.118 and m>=4 and (anchor_count>=2 or any(hh>=2 for _,_,hh,_,_ in hits)):
                    if min(z[k][2] for z in cross)<=25 or (local>=1 and span<=.125 and n>=4):
                        supported=True
                        reason=reason or '跨行复核'
                if was and not now and jump>.25 and not (h>=2 and m>=3):supported=False
                if jump>1.75 and not (flat or m>=3 and h>=2):supported=False
                if (j==N-1 and k>=n-2 and m>=4 and h>=3 and span<=.135
                    and jump<=2.1 and (k==0 or hits[k-1][0]+.08<t)
                    and (k+1==n or t+.08<hits[k+1][0])):
                    supported=True;reason='尾句复核'
                if abs(s-t)>.4 and any(abs(u['start']-t)<.16 and normalized(u['text'])==value and u is not w[k] for u in w) and not flat and not (m>=4 and cross):
                    supported=False
                if not value or t<0 or t>=d['duration']:supported=False
                if joint and .125<=jump<2.2 and value and t>=0 and t<d['duration']:
                    repeated=keys.count(value)>=3 and m>=6 and sum(y[2]>=2 for y in hits)>=2
                    together=sum(v[1]>=4 and .25<(v[0]-u)*(1 if t>s else -1)<2.2 for u,v in zip(old,hits))
                    if repeated or (together>=max(3,n*.60) and jump<=1.35 and m>=4):
                        supported=True
                        reason=reason or '整句复核'
                if jump>.7 and m<3 and not now and anchor_count<.72*n:supported=False
                if j in overlaps or j+1 in overlaps:supported=False
            seq.append(t if supported else s)
            rank.append((h,f,m,-span))
            check.append(dict(old=round(s,3),heard=t,votes=m,high=h,usable=f,action=reason if supported else ''))
        # Avoid collisions with an adjacent, unchanged word, or two lines
        # with different speakers. Keep the better-supported endpoint.
        def drop(k):
            seq[k]=old[k];check[k]['action']=''
        past=rows[j-1] if j else None
        limit=rows[j+1]['start'] if j+1<N else d['duration']
        # If one tiny adjustment makes room for a well-supported chain of
        # words, move the supporting anchor first. Preserve unconfirmed times.
        for k in range(1,n-1):
            t,m,h,f,span=hits[k]
            if (j not in overlaps and j+1 not in overlaps and seq[k]==old[k] and m>=3 and confirmed[k] and .025<=abs(t-old[k])<.125
                and min(seq[k]-seq[k-1],seq[k+1]-seq[k])<.09
                and min(t-seq[k-1],seq[k+1]-t)>.095):
                seq[k]=t;check[k]['action']='邻词辅助'
        if seq[0]!=old[0] and past and seq[0]<past['words'][-1]['start']+.133:drop(0)
        if seq[-1]!=old[-1] and seq[-1]+.145>limit:drop(n-1)
        if seq[0]>=line['end'] and seq[-1]==old[-1]:drop(0)
        for _ in range(n+2):
            conflicts=[k for k in range(n-1) if seq[k+1]-seq[k]<min(.061 if min(hits[k][1],hits[k+1][1])>=4 else .079,old[k+1]-old[k])-.0001]
            if not conflicts:break
            for k in conflicts:
                if seq[k+1]==old[k+1]:drop(k)
                elif seq[k]==old[k]:drop(k+1)
                else:drop(k if rank[k]<rank[k+1] else k+1)
        # A weak syllable must not stay behind in the instrumental tail
        # merely because the original provider equally divided the whole line.
        if flat and n>=5:
            for k in range(1,n-1):
                if seq[k]!=old[k] or seq[k-1]==old[k-1] or seq[k+1]==old[k+1]:continue
                t,m,h,f,span=hits[k]
                if m>=2 and seq[k-1]+.08<t<seq[k+1]-.08 and abs(t-old[k])>.15 and span<.125:
                    seq[k]=t;check[k]['action']='邻词辅助'
        if seq[0]!=old[0] and past and past['end']>seq[0]:past['end']=seq[0]
        if seq[-1]!=old[-1]:
            line['end']=min(limit,max(line['end'],seq[-1]+.44))
        line['start']=seq[0]
        for k,v in enumerate(w):
            v['start']=seq[k]
            e=check[k];e['new']=round(seq[k],3)
            if e['action']:continue
            if not e['votes']:e['flag']='缺少有效发声证据'
            elif abs(e['heard']-e['old'])>=.25:
                if j in overlaps or j+1 in overlaps:e['flag']='叠唱冲突'
                elif e['votes']<2:e['flag']='不同窗口结论不一致'
                else:e['flag']='弱词或相邻行冲突'
            elif flat and not e['usable'] and e['votes']<2:e['flag']='均分位置证据不足'
        records.append(check)
    # Resolve an endpoint only after both phrases have been independently
    # checked. This catches a delayed final word followed by a delayed entry.
    for j in range(len(rows)-1):
        if j in overlaps or j+1 in overlaps:continue
        r=rows[j];nextrow=rows[j+1];end=records[j][-1];t=end['heard']
        if (end.get('flag') and end['high']>=2 and end['votes']>=3 and abs(t-end['old'])<=1.75
            and len(r['words'])>1 and r['words'][-2]['start']+.09<t<nextrow['start']-.14):
            end.pop('flag',None);end.update(action='跨行复核',new=t)
            r['words'][-1]['start']=t
            r['end']=min(nextrow['start'],max(r['end'],t+.38))
    for j,line in enumerate(rows):
        t=[w['start'] for w in line['words']]+[line['end']]
        assert all(y>x for x,y in zip(t,t[1:])),(d['title'],j,t)
        if j and j not in overlaps:assert rows[j-1]['end']<=t[0]+.0001,(d['title'],j)
    return rows,records
def gaps(primary,raw,guide,duration):
    """Speech outside lines is only a review hint. Never synthesize text from it."""
    bands=[];cursor=0
    for r in [*raw,dict(start=duration,end=duration)]:
        if r['start']-cursor>1.5:
            a,b=cursor+.28,r['start']-.25
            x=[(t,s) for t,s,p in primary['transcript'] if a<=t<=b and p>.44 and normalized(s)]
            y=[(v['start'],v['text']) for row in guide for v in row['words'] if a<v['start']<b]
            match=[(t,s) for t,s in x if any(abs(t-u)<.21 and normalized(s)==normalized(v) for u,v in y)]
            if len(match)>=3 or len(x)>=6:bands.append([round(a,2),round(b,2),len(x),len(match)])
        cursor=max(cursor,r['end'])
    return bands

