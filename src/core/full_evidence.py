"""Continuous, overlap-padded inference in the clock of the actual recording."""
from functools import lru_cache
from pathlib import Path
import os,re,math,threading
import numpy as np
from ctc_clock import Clock
from review_workers import samples, ordered, infer as reuse_inference

RATE=16000
class WholeClock(Clock):
    def long_window(self,x,lang):
        from gpu_dispatch import voice_device,speech
        if 12*RATE<=len(x)<27*RATE and voice_device()!='cpu':
            features=self.features(x)
            result=speech(features,int(self.meta.get('lang_'+lang,self.meta['lang_auto'])),
                          int(self.meta['without_itn']))
            if result is not None:return result
        return infer(self,x,lang)

    def infer(self,x,lang):
        return reuse_inference(self,x,lang,super().infer)

    def split(self,word):
        if re.search('[가-힣ぁ-ヺ]',word):
            return [self.ids.get(c) or self.ids.get('▁'+c) or 0 for c in word if c.isalnum()]
        return super().split(word)

_init_lock=threading.Lock()
def session(home):
    # lru_cache alone admits two concurrent first loads of the same model.
    with _init_lock:return _session(Path(home))

@lru_cache(maxsize=1)
def _session(home):
    return WholeClock(Path(home),threads=max(1,min(3,int(os.environ.get('DANCE_REVIEW_THREADS','2')))))

def language(rows):
    text=''.join(w['text'] for row in rows for w in row['words'])
    return ('ko' if re.search('[가-힣]',text) else 'ja' if re.search('[ぁ-ヺ]',text)
            else 'zh' if re.search('[\u3400-\u9fff]',text) else 'en' if re.search('[A-Za-z]',text) else 'auto')

def align(cl,raw,base,r,speed=1.):
    hits=cl.align(raw,base,r,speed)
    if hits:return hits
    valid=[bool(ids) and 0 not in ids for w in r['words'] for ids in (cl.split(w['text']),)]
    if not any(valid) or all(valid):return []
    supported=[w for w,v in zip(r['words'],valid) if v]
    c=iter(cl.align(raw,base,dict(r,words=supported),speed))
    return [next(c,None) if v else None for v in valid]

def infer(cl,x,lang):
    if len(x)<1600:x=np.pad(x,(0,1600-len(x)))
    logits=cl.infer(x,lang if 'lang_'+lang in cl.meta else 'auto')
    if not len(logits) or not np.isfinite(logits).all():raise ValueError('缺失语音帧')
    return logits

def scan(cl,x,rows,cancel=lambda:None):
    """One owner per sample, including music before, between and after lyrics.
    Limit lookahead for malformed / extremely long source cues."""
    bands=[];transcript=[];result={};offset=0;total=len(x)
    if not total:raise ValueError('空音频')
    def measure(bounds):
        offset,stop=bounds
        ids=[j for j,r in enumerate(rows) if offset<=round(r['start']*RATE)<stop]
        left=max(0,offset-round(1.8*RATE))
        right=min(total,stop+14*RATE,max([stop+round(1.44*RATE)]+
                   [round((rows[j]['end']+1.32)*RATE) for j in ids]))
        lang=language([rows[j] for j in ids])
        raw=(cl.long_window(x[left:right],lang) if isinstance(cl,WholeClock)
             else infer(cl,x[left:right],lang))
        heard=[]
        labels=raw.argmax(1)
        for frame in np.flatnonzero(labels):
            point=left+frame*cl.stride*160
            if not offset<=point<stop:continue
            code=int(labels[frame]);prob=float(1./np.exp(raw[frame]-raw[frame,code]).sum())
            heard.append([round(point/RATE,3),cl.vocab.get(code,''),round(prob,3)])
        return stop,heard,{str(j):align(cl,raw,left/RATE,rows[j]) for j in ids}
    def windows():
        start=0
        while start<total:
            cancel()
            stop=min(total,start+21*RATE)
            if total-stop<2*RATE:stop=total
            yield start,stop
            start=stop
    for stop,heard,hits in ordered(measure,windows()):
        transcript.extend(heard)
        result.update(hits)
        bands.append([offset,stop])
        offset=stop
    if len(result)!=len(rows) or offset!=total:raise ValueError('歌词超出本地音频')
    return dict(samples=total,seconds=total/RATE,windows=bands,rows=result,transcript=transcript)

class Local:
    def __init__(self,cl,x,cancel):
        self.clock,self.x,self.cancel=cl,x,cancel
        self.store={}
    def __call__(self,r,speed=1.,lead=1.31):
        self.cancel()
        key=(r['start'],r['end'],tuple(v['text'] for v in r['words']),speed,lead)
        if key in self.store:return self.store[key]
        if r['end']-r['start']>31 or not r['words']:return []
        lo=max(0,round((r['start']-lead)*RATE));hi=round((r['end']+1.06)*RATE)
        y=self.x[lo:hi]
        if len(y)<800:return []
        if speed!=1:y=np.interp(np.arange(0,len(y),speed),np.arange(len(y)),y).astype('f')
        raw=infer(self.clock,y,language([r]))
        self.store[key]=align(self.clock,raw,lo/RATE,r,speed)
        return self.store[key]

