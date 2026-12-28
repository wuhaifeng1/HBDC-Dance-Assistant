"""Offline alignment experiment. No model download or network, no playback writes.

Algorithm references:
  https://github.com/xycld/lyric-align (short per-line segments)
  https://github.com/k2-fsa/sherpa-onnx/blob/master/scripts/sense-voice/test.py
  https://docs.pytorch.org/audio/stable/tutorials/forced_alignment_tutorial.html
All paths and signal processing are local. The caller supplies the runtime root.
"""
import re,sys,math,os
from pathlib import Path
import numpy as np
import miniaudio

def samples(path,rate=16000,stereo=False):
    snd=miniaudio.decode(Path(path).read_bytes(),output_format=miniaudio.SampleFormat.FLOAT32,nchannels=2 if stereo else 1,sample_rate=rate)
    x=np.frombuffer(snd.samples,dtype=np.float32)
    return x.reshape(-1,2) if stereo else x

def cues(lrc):
    out=[]
    for line in lrc.splitlines():
        tokens=[(int(m)*60+float(s),w) for m,s,w in re.findall(r'<(\d+):([\d.]+)>([^<>]*)',line)]
        if len(tokens)>=2 and not tokens[-1][1]:
            out.append(dict(start=tokens[0][0],end=tokens[-1][0],words=[dict(text=w,start=t) for t,w in tokens[:-1]]))
    return out

def _banks():
    scale=lambda x:1127*np.log1p(x/700)
    bins=scale(np.arange(257)*16000/512)
    pivots=np.linspace(scale(20.),scale(8000.),82)
    height=1-np.abs((bins[:,None]-pivots[None,1:-1])/(pivots[1]-pivots[0]))
    return np.maximum(0,height).astype('f')

class Clock:
    def __init__(self,root,threads=2):
        root=Path(root)
        sys.path.insert(0,str(root/'节拍模型'))
        try:import onnxruntime as ort
        finally:sys.path.pop(0)
        cfg=ort.SessionOptions()
        cfg.intra_op_num_threads=threads
        cfg.inter_op_num_threads=1
        cfg.enable_cpu_mem_arena=os.environ.get('DANCE_CTC_ARENA')=='1'
        cfg.add_session_config_entry('session.intra_op.allow_spinning','0')
        folder=root/'离线听写'
        self.net=ort.InferenceSession(str(folder/'model.int8.onnx'),cfg,providers=['CPUExecutionProvider'])
        self.vocab={int(ix):v for v,ix in (line.rsplit(' ',1) for line in (folder/'tokens.txt').read_text('utf8').splitlines())}
        self.ids={v:k for k,v in self.vocab.items()}
        self.meta=self.net.get_modelmeta().custom_metadata_map
        assert self.meta.get('model_type')=='sense_voice_ctc'
        self.center=np.fromstring(self.meta['neg_mean'],dtype='f',sep=',')
        self.scale=np.fromstring(self.meta['inv_stddev'],dtype='f',sep=',')
        self.width=int(self.meta['lfr_window_size'])
        self.stride=int(self.meta['lfr_window_shift'])
        self.banks=_banks()
        self.taper=np.hamming(400).astype('f')

    def features(self,x):
        # 25 ms windows with 10 ms hop and symmetric boundaries, 16 kHz.
        length=(len(x)+80)//160
        if length<self.width:raise ValueError('short clip')
        frame=np.lib.stride_tricks.sliding_window_view(np.pad(x,(120,200),mode='symmetric'),400)[::160][:length]
        z=(frame-frame.mean(axis=1,keepdims=True))*32768
        z[:,1:]=z[:,1:]-.97*z[:,:-1]
        z[:,0]*=.03
        power=np.abs(np.fft.rfft(z*self.taper,n=512))**2
        mel=np.log(np.maximum(power.astype('f')@self.banks,np.finfo('f').eps))
        frames=np.lib.stride_tricks.sliding_window_view(mel,(self.width,80))[::self.stride]
        return (frames.reshape(len(frames),-1)+self.center)*self.scale

    def infer(self,x,lang):
        f=self.features(x)
        args=[f[None],np.array([len(f)],'i'),np.array([int(self.meta['lang_'+lang])],'i'),np.array([int(self.meta['without_itn'])],'i')]
        raw=self.net.run(None,{p.name:v for p,v in zip(self.net.get_inputs(),args)})[0][0]
        return raw[len(raw)-len(f):]

    def split(self,word):
        word=word.strip().replace('’',"'")
        txt=re.sub(r"[^a-zA-Z'\u3400-\u9fff]",'',word).strip("'")
        if not txt:return []
        if all('\u3400'<=c<='\u9fff' for c in txt):
            return [self.ids.get(c,0) for c in txt]
        target='▁'+txt.lower()
        if target in ('▁i',"▁i'm","▁i'll","▁i've","▁i'd"):target='▁I'+target[2:]
        chunks=[]
        while target:
            for k in range(len(target),0,-1):
                if target[:k] in self.ids:
                    chunks.append(self.ids[target[:k]])
                    target=target[k:]
                    break
            else:return []
        return chunks

    def align(self,raw,first,row,factor=1.,alternate=False):
        labels=[]; owners=[]
        for j,w in enumerate(row['words']):
            ids=self.split(w['text'])
            if not ids or 0 in ids:return []
            if j==0 and alternate and len(ids)>1:
                stem=self.vocab[ids[0]].lstrip('▁').lower()
                if stem in self.ids:ids[0]=self.ids[stem]
            owners.extend([j]*len(ids));labels.extend(ids)
        if not labels or len(labels)>100:return []
        # Free prefix/suffix. Internal CTC transitions may stay, advance once,
        # or skip a blank between different labels. A repeated token requires a blank.
        times=first+np.arange(len(raw))*self.stride*.01*factor
        left=(times>=row['start']-.84)&(times<=row['end']+.34)
        times=times[left];raw=raw[left]
        T,L=len(raw),len(labels)*2+1
        if T<len(labels)+sum(a==b for a,b in zip(labels,labels[1:])):return []
        state=np.zeros(L,int);state[1::2]=labels
        peak=raw.max(1)
        norm=np.log(np.exp(raw-peak[:,None]).sum(1))+peak
        logp=raw[:,state]-norm[:,None]
        score=np.full(L,-np.inf);score[0]=0
        jump=np.zeros(L,bool);jump[3::2]=np.diff(labels)!=0
        back=np.zeros((T,L),np.int8)
        best=(-np.inf,-1)
        for ti in range(T):
            moves=np.stack([score,np.r_[-np.inf,score[:-1]],np.where(jump,np.roll(score,2),-np.inf)])
            back[ti]=moves.argmax(0)
            score=moves.max(0)+logp[ti]
            score[0]=0
            if score[-2]>best[0]:best=(score[-2],ti)
        if not np.isfinite(best[0]):return []
        points=[[] for _ in labels]
        q=L-2
        for t in range(best[1],-1,-1):
            if q%2:points[q//2].append(t)
            q-=back[t,q]
            if q==0:break
        hits=[]
        for j,idxs in enumerate(points):
            if not idxs:return []
            k=max(idxs,key=lambda t:logp[t,j*2+1])
            lp=round(float(logp[k,j*2+1]),3)
            rank=int(np.sum(raw[k]>raw[k,labels[j]]))
            if j and owners[j]==owners[j-1]:
                # Time belongs to the first piece, confidence to the weakest.
                onset,previous_lp,previous_rank=hits[-1]
                hits[-1]=(onset,min(lp,previous_lp),max(rank,previous_rank))
            else:
                hits.append((round(float(times[min(idxs)]),3),lp,rank))
        return hits
