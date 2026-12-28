"""Conservative checks at the final display boundaries. No recording-specific entries."""
import re
from copy import deepcopy
from full_retime import normalized as norm


def blank_sections(rows, group):
    """The local guide only supplies listening points. No text from it is displayed."""
    common=set("my when you we he she i the his her it me this been that all go there here have is are to and not comes don't what your our from love".split())
    bands=[]
    for row in rows:
        for w in row['words']:
            t=w['start']; token=norm(w['text'])
            if not token:continue
            if not bands or t-bands[-1][-1][0]>3.2:bands.append([])
            bands[-1].append((t,token))
    events=[]
    for band in bands:
        if len(band)<6:continue
        tokens=[w for t,w in band]
        if len(set(tokens))<4:continue
        text=''.join(tokens)
        if group:
            # A single script (especially Latin) does not establish the language.
            en=len(common.intersection(tokens))>=3
            zh=len(re.findall('[的一不了是人我在有他这你都也就来要会着没有她個嗎愛你]',text))>=3
            ko=len(re.findall('[가-힣]',text))>=8 and re.search('사랑|내가|너를|나를|우리|나는|그대|하지|있어|너의',text)
            if not (zh or en or ko):continue
        events.append(dict(kind='空白唱段待辨',start=band[0][0],end=band[-1][0],
                           detail='听写有连续发声，请确认主唱和语种。集体舞只要求中、英、韩语主唱。'
                           if group else '听写有连续发声，请确认是否有主唱。'))
    return events


def inspect_rows(rows,overlap):
    protected={j for e in overlap for j in (e['line'],e['line']-1)}
    for j,r in enumerate(rows):
        if j in protected:continue
        ts=[round(1000*w['start']) for w in r['words']]+[round(1000*r['end'])]
        spans=[b-a for a,b in zip(ts,ts[1:])]
        if min(spans)<55:
            k=spans.index(min(spans))
            yield dict(kind='亮字时间过短',start=ts[k]/1000,end=ts[k+1]/1000,words=sum(v<55 for v in spans))
        elif len(spans)>=7 and max(spans)-min(spans)<=1:
            yield dict(kind='整行均分，需听辨拖音',start=ts[0]/1000,end=ts[-1]/1000,words=len(spans))


def refine(rows,transcript,guide):
    """Require the two guide passes to agree. Only change a bounded internal word/phrase."""
    heard=[(t,norm(x),q) for t,x,q in transcript if q>.18 and not x.startswith('<') and norm(x)]
    ref=[(w['start'],norm(w['text'])) for r in guide for w in r['words']]
    out=deepcopy(rows);changes=[]
    for row in out:
        words=row['words']
        if len(words)<3:continue
        def agrees(t,x):return any(abs(t-u)<=.14 and x==y for u,y in ref)
        local=[v for v in heard if row['start']-.14<=v[0]<row['end']+.14]
        if len(local)<3:continue
        for j in range(1,len(words)-1):
            a,b,c=words[j-1:j+2]
            old=norm(b['text'])
            if not (old.isascii() and old.isalpha() and len(old)>=3 and b['text'].strip().isalpha()):continue
            seg=[v for v in local if a['start']-.14<=v[0]<=c['start']+.14]
            if len(seg)!=4 or any(q<.90 or not agrees(t,x) for t,x,q in seg):continue
            if any(abs(u[0]-v['start'])>.14 or u[1]!=norm(v['text']) for u,v in ((seg[0],a),(seg[3],c))):continue
            if not all(x.isascii() and x.isalpha() and x!=old and len(x)>=2 for t,x,q in seg[1:3]):continue
            times=[a['start'],seg[1][0],seg[2][0],c['start']]
            if min(y-x for x,y in zip(times,times[1:]))<.08:continue
            if not any(abs(t-b['start'])>3 and x==old and q>.80 and
                       any(abs(w['start']-t)<.20 and norm(w['text'])==old for r in rows for w in r['words'])
                       for t,x,q in heard):continue
            words[j:j+1]=[dict(start=t,text=x+' ') for t,x,q in seg[1:3]]
            changes.append(dict(kind='复核错句',detail='两次发声检测与前后词一致，仅调整本轮复唱，请回听',
                                start=a['start'],end=c['start'],words=2))
            break
        # Move only adjacent unique syllables with a nearby stable anchor.
        selected={}
        for j,w in enumerate(words):
            key=norm(w['text'])
            hits=[(i,t,q) for i,(t,x,q) in enumerate(local) if x==key and q>=.32]
            if len(hits)==1 and sum(norm(z['text'])==key for z in words)==1:
                i,t,q=hits[0]
                if agrees(t,key):selected[j]=(i,t,q,t-w['start'])
        moves={}
        for j,(i,t,q,d) in selected.items():
            if j==0 or q<.8 or not .35<=abs(d)<=.75:continue
            if not any(abs(k-j)==1 and k-j==m-i and k and v>=.8 and .35<=abs(e)<=.75 and e*d>0
                       for k,(m,u,v,e) in selected.items()):continue
            if any(abs(k-j)<=5 and abs(e)<.14 and v>=.6 for k,(_,u,v,e) in selected.items()):moves[j]=t
        times=[moves.get(k,w['start']) for k,w in enumerate(words)]+[row['end']]
        if moves and min(b-a for a,b in zip(times,times[1:]))>=.08:
            for k,t in moves.items():words[k]['start']=t
            changes.append(dict(kind='连续字局部校时',start=row['start'],end=row['end'],words=len(moves)))
    return out,changes
