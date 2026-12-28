"""Beat timing, metrical position and drum strength are separate observations.
The confidence values are relative evidence scores, not calibrated probabilities.
"""
import numpy as np

VERSION = 'jku-final0-v2.1'


def _peaks(x,threshold=0,radius=6):
    idx = np.flatnonzero((x>threshold)&(x>=np.r_[x[1:],-np.inf])&(x>np.r_[-np.inf,x[:-1]]))
    return idx[(x[idx,None]>=x[(idx[:,None]+np.arange(-radius,radius+1)).clip(0,len(x)-1)]).all(axis=1)]


def _at(x,times,r=3):
    ix = np.rint(times*50).astype(int)[:,None]+np.arange(-r,r+1)
    return x[ix.clip(0,len(x)-1)].max(axis=1)


def _period(t,expected):
    dt=np.diff(t)
    valid=dt[(dt>.23)&(dt<1.36)]
    if len(valid)<3:return expected
    median=np.median(valid)
    close=valid[abs(valid/median-1)<.12]
    return float(np.mean(close)) if len(close) else expected


def _isolated(mono):
    # A metronome, very sparse drum track or practice recording can lack the
    # sustained musical context the neural model expects. Detect actual attacks.
    x=mono[:len(mono)//40*40].reshape(-1,40)
    if len(x)<300:return None
    levels=np.sqrt((x*x).mean(axis=1))
    top=np.percentile(levels,97)
    if top<1e-6 or np.mean(levels<.012*top)<.37:return None
    audible=np.flatnonzero(levels>.045*top)
    ticks=audible[np.r_[True,np.diff(audible)>10]]/200
    if len(ticks)<5:return None
    d=np.diff(ticks);p=np.median(d)
    if .23<p<1.31 and np.mean(abs(d/p-1)<.11)>.73:return ticks
    return None


def _choose_meter(initial,dance,scores,period):
    if scores is None:return initial
    # A dance hint breaks ties. Repeated downbeats every 3 or 4 pulses can
    # override an unsuitable label. Double bars count as weaker evidence.
    db=_peaks(scores[1],0)/50
    if len(db)<6:return initial
    bars=np.diff(db)/period
    def votes(m):
        return np.mean((abs(bars-m)<.32)*1.+(abs(bars-2*m)<.45)*.6)
    v3,v4=votes(3),votes(4)
    bias=.19 if dance and dance!='舞曲' else .06
    if v3>.35 and v3>v4+(bias if initial==4 else 0):return 3
    if v4>.35 and v4>v3+(bias if initial==3 else 0):return 4
    return initial


def _fill(t,period,flux,triples):
    # Interpolate only short holes that are close to an integer number of
    # LOCAL periods. A phase jump, rubato or long breakdown is not a hole.
    d=np.diff(t)
    if len(d)<3:return t
    out=[t[0]]
    for i,step in enumerate(d):
        near=d[max(0,i-6):i+7]
        base=np.median(near)
        if triples and 2.65<step/period<3.35:
            base=period
        elif base>period*1.6 and np.sum(abs(near/period-1)<.16)>=3:
            base=period
        count=int(round(step/base))
        if 2<=count<=5 and abs(step/base-count)<.19:
            for k in range(1,count):
                middle=t[i]+step*k/count
                center=int(round(middle*100))
                left=max(0,center-4)
                y=flux[left:center+5]
                if len(y) and (y.max()>.35 or triples or count==2):
                    out.append(middle)
        out.append(t[i+1])
    return np.asarray(out)


def _subdivisions(t,period,reference):
    """Remove interleaved subdivisions only where two pulse trains agree.
    If the pulse changes after a cut, unmatched sections stay with the model.
    """
    if len(reference)<4:return t
    ix=np.searchsorted(t,reference).clip(1,len(t)-1)
    ix-=abs(t[ix-1]-reference)<abs(t[ix]-reference)
    hit=abs(t[ix]-reference)<min(.092,.145*period)
    if hit.mean()<.60:return t
    keep=np.ones(len(t),bool)
    for i in np.flatnonzero(hit[1:]&hit[:-1]&(np.diff(ix)>1)):
        a,b=ix[i],ix[i+1]
        if b-a>3 or abs((t[b]-t[a])/period-1)>.15:continue
        if np.mean(hit[max(0,i-3):i+5])<.70:continue
        keep[a+1:b]=False
    return t[keep]


def _grid(scores,mono,onsets,bpm,dance,initial,legacy,seconds):
    p=60/bpm
    sparse=_isolated(mono)
    if sparse is not None:
        return sparse,'transients',False
    if scores is None:
        return np.asarray(legacy()),'spectral',False
    # A downbeat is also a pulse. Suppress isolated extra neural peaks.
    b=np.maximum(scores[0],scores[1])
    cand=_peaks(b,-.6)
    chosen=[]
    for i in cand:
        if chosen and i-chosen[-1]<11:
            if b[i]>b[chosen[-1]]:chosen[-1]=i
        else:chosen.append(i)
    t=np.asarray(chosen)/50.
    if len(t)<max(4,seconds*.34) or (len(t)>1 and t[-1]-t[0]<seconds*.44):
        return np.asarray(legacy()),'spectral',False
    if np.any(np.diff(t)<.65*p):
        t=_subdivisions(t,p,np.asarray(legacy()))
    raw=_period(t,p)
    # A waltz in 6/8 or 12/8 is often labelled at its dotted-quarter level.
    # Confirm the faster pulse independently with the onset autocorrelation.
    triple=(initial==3 and p<.49 and np.mean(abs(np.diff(t)/p-3)<.22)>.045)
    flux=np.max(onsets,axis=0)
    t=_fill(t,p if triple else raw,flux,triple)
    return t,'beat-this',triple


def _norm(x):
    return np.clip(x/max(1e-8,np.percentile(x,94)),0,1)


def measurements(mono,onsets,times):
    # 100 ms bass measurements before/after the beat help separate a kick
    # attack from a continuing bass note. Chord changes carry independent
    # evidence of a bar boundary, even with a louder kick on the backbeat.
    ids=np.rint(times*8000).astype(int)
    ix=(times[:,None]*100).round().astype(int)+np.arange(-5,6)
    flux=onsets[:,ix.clip(0,onsets.shape[1]-1)].max(axis=2)
    blocks=[]
    for a in range(0,len(ids),192):
        starts=ids[a:a+192,None]
        def spectrum(offset,n):
            x=mono[(starts+np.arange(offset,offset+n)).clip(0,len(mono)-1)]
            return np.abs(np.fft.rfft(x*np.hanning(n)))
        before=spectrum(-880,800)
        after=spectrum(-100,800)
        chord=spectrum(140,1600)[:,32:205]
        amp=lambda x:np.sqrt(np.sum(x*x,axis=1))
        blocks.append(np.column_stack([amp(before[:,3:15]),amp(after[:,3:15]),
                                       amp(after[:,2:]),amp(after[:,150:]),chord]))
    features=np.vstack(blocks)
    before,bass,total,high=features[:,:4].T
    chroma=features[:,4:]
    chroma/=np.maximum(1e-7,np.linalg.norm(chroma,axis=1,keepdims=True))
    change=np.maximum(0,1-(chroma*np.roll(chroma,1,axis=0)).sum(axis=1))
    change[0]=np.median(change)
    strength=_norm(total)
    low_attack=np.maximum(0,bass-before)
    kick=(.65*_norm(low_attack)+.21*_norm(bass)+.14*_norm(flux[0]))*np.clip(bass/(total+.00001)*2.4,0,1)
    attack=_norm(.15*flux[1]+.35*flux[2]+.50*flux[3])
    gate=np.clip(strength*7,0,1)
    kick*=gate
    accent=(.40*kick+.21*attack+.27*strength+.12*_norm(high))*gate
    return accent,kick,change,_norm(high),strength


def _phase(meter,t,obs):
    """Viterbi with a cost for switching phase. A cut may resume at ANY beat.
    Compare best paths on both sides, then mask uncertain positions.
    """
    n=len(t)
    if n<2:return np.zeros(n,int),np.zeros(n)
    state=np.arange(meter)
    reset=np.where((state[:,None]+1)%meter==state[None,:],0.,-2.65)
    reset[:,0]=np.where(reset[:,0]==0,0.,-2.35)
    gaps=np.diff(t)
    mid=np.median(gaps)
    # Weaker continuity at tempo discontinuities. Never force 1 at a splice.
    cost=reset[None]*np.where((gaps>1.32*mid)|(gaps<.72*mid),.45,1.)[:,None,None]
    score=np.zeros((n,meter))
    score[:,0]=obs
    fwd=score.copy();back=np.zeros_like(score)
    pred=np.zeros_like(score,dtype=np.int32)
    for i in range(1,n):
        v=fwd[i-1,:,None]+cost[i-1]
        pred[i]=v.argmax(axis=0)
        fwd[i]+=v.max(axis=0)
    path=np.zeros(n,np.int32)
    path[-1]=fwd[-1].argmax()
    for i in range(n-2,-1,-1):
        path[i]=pred[i+1,path[i+1]]
        back[i]=(cost[i]+score[i+1]+back[i+1]).max(axis=1)
    best=np.sort(fwd+back,axis=1)
    diff=best[:,-1]-best[:,-2]
    confidence=1-np.exp(-np.maximum(0,diff)*.68)
    # Weak cues far from any clear accents must not perpetuate a number.
    radius=4*meter
    pad=np.pad(np.maximum(obs,0),(radius,radius))
    support=np.lib.stride_tricks.sliding_window_view(pad,2*radius+1).max(axis=1)
    confidence*=np.clip(support/.58,0,1)
    positions=path+1
    positions[confidence<.22]=0
    return positions,confidence


def _reconsider(mono,t,m,pos,conf):
    # Re-evaluate a phase change only with two independently stable sides.
    idx=np.flatnonzero((conf>.52)&(pos>0))
    phases=(pos[idx]-idx-1)%m
    runs=np.split(idx,np.flatnonzero(np.diff(phases))+1)
    runs=[x for x in runs if len(x)>=m*2]
    if len(runs)<2:return
    p=np.median(np.diff(t))
    for before,after in zip(runs,runs[1:]):
        l,r=before[-1],after[0]
        if r-l>m*4:continue
        old=(pos[l]-1-l)%m
        new=(pos[r]-1-r)%m
        if old==new:continue
        # Frame-level log energy over 6 frequency ranges and 12 subdivisions.
        # Similar rhythmic figures should match after a partial bar is removed.
        ix=np.arange(max(before[0],l-8*m),min(after[-1]+1,r+8*m))
        if np.max(abs(np.diff(t[ix])/p-1))>.23:continue
        ts=t[ix,None,None]*8000
        offsets=np.arange(12)[None,:,None]*(p*8000/12)
        frames=mono[np.rint(ts+offsets+np.arange(-160,160)).astype(int).clip(0,len(mono)-1)]
        spec=np.abs(np.fft.rfft(frames*np.hanning(320),axis=-1))
        x=np.log(.01+np.add.reduceat(spec,[1,4,8,16,32,65],axis=2))
        x=x.reshape(len(ix),-1)
        x-=x.mean(axis=0)
        x/=np.linalg.norm(x,axis=1,keepdims=True)+1e-6
        sim=x@x.T
        cuts=ix[(ix>=l-5*m)&(ix<=r+5*m)&(ix>=ix[0]+2*m)&(ix<=ix[-1]-2*m)]
        if len(cuts)<3:continue
        positions=(ix[None,:]+np.where(ix[None,:]>=cuts[:,None],new,old))%m
        mask=positions[:,:,None]==positions[:,None,:]
        fit=(sim*mask).sum(axis=(1,2))/mask.sum(axis=(1,2))
        best=cuts[fit.argmax()]
        delta=(fit.max()-np.median(fit))
        sharp=(fit.max()-np.quantile(fit,.90))
        # Retain the first pass for flat fits or a noisy transition.
        if delta<.01 or sharp<.002:continue
        mid=np.argmin(abs(cuts-(l+r)/2))
        if fit.max()-fit[mid]<.005 and not (l<=best<=r):continue
        section=np.arange(min(l,best),max(r,best)+1)
        pos[section]=(section+np.where(section>=best,new,old))%m+1
        conf[section]=np.clip(.45+delta*3,.45,.84)


def track(mono,onsets,dance,seconds,bpm,initial,legacy,scores):
    def empty():
        return dict(beatEngine='no-pulse',beats=[],beatPositions=[],beatConfidence=[],
                    kickStrength=[],accents=[],downbeat=0,downbeats=[],meter=initial,bpm=0.,
                    beatLevels=[],beatVersion=VERSION)
    if seconds<.7 or len(mono)<4000 or np.max(np.abs(mono))<1e-5 or not onsets.max()>1e-5:return empty()
    t,source,triple=_grid(scores,mono,onsets,bpm,dance,initial,legacy,seconds)
    t=t[(t>=0)&(t<seconds-.0005)]
    if len(t)<3:return empty()
    a,k,c,h,energy=measurements(mono,onsets,t)
    # Drop pulses synthesized in silence, even at the beginning and end.
    live=(energy>.009)
    if live.sum()<3:return empty()
    t,a,k,c,h,energy=[v[live] for v in (t,a,k,c,h,energy)]
    period=_period(t,60/bpm)
    m=initial if source=='transients' else _choose_meter(initial,dance,scores,period)
    # Relative accents are a weak observation, never a definition of beat 1.
    def rel(x):
        v=np.lib.stride_tricks.sliding_window_view(np.pad(x,(m,m),mode='edge'),2*m+1)
        return np.clip((x-v.mean(axis=1))/(v.std(axis=1)+.06),-1.5,1.8)
    acoustic=.17*rel(a)+.12*rel(h)+.19*rel(c)
    if source=='transients':
        # Use repeated harmonic changes and cymbal attacks for sparse stems.
        obs=.20*rel(a)+.38*rel(h)+.76*rel(c)
    elif scores is None:
        obs=1.5*acoustic
    else:
        # Soft evidence on both sides of zero; the logits aren't probabilities.
        db=_at(scores[1],t)
        beat=_at(scores[0],t)
        neural=np.tanh((db+1.25)/4.3)*np.clip((beat+8)/8,.08,1.)
        if triple:
            # Only up-weight a composite pulse in regions actually running
            # at one third of the requested pulse rate.
            anchors=(beat>0).astype(float)
            rare=np.convolve(np.pad(anchors,4,mode='edge'),np.ones(9),mode='valid')<=5
            neural=np.where(rare,np.maximum(neural,np.clip((beat-1)/8,0,1)*.83),neural)
        obs=1.52*neural+acoustic
    pos,conf=_phase(m,t,obs)
    if source=='beat-this':
        _reconsider(mono,t,m,pos,conf)
    # Provide a single phase hint only for compatibility with older readers.
    anchors=np.flatnonzero(pos==1)
    phase=int(np.bincount(anchors%m,weights=conf[anchors],minlength=m).argmax())
    levels=np.where(a>=.72,'strong',np.where(a<.43,'light','normal'))
    return dict(beatEngine=source,beatVersion=VERSION,beats=t.round(3).tolist(),
                beatPositions=pos.tolist(),beatConfidence=conf.round(3).tolist(),
                kickStrength=k.round(3).tolist(),accents=a.round(3).tolist(),
                beatLevels=levels.tolist(),downbeats=t[anchors].round(3).tolist(),
                meter=m,downbeat=phase,bpm=round(60/period,1))

