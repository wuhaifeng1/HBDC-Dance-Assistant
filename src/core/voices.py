"""Fast experiments on alternate views of the same audio for overlapping vocals."""
from ctc_clock import *
def layer(stereo,mode):
    mid=stereo.mean(axis=1)
    if mode=='mix':return mid
    if mode=='left':return stereo[:,0]
    if mode=='right':return stereo[:,1]
    side=(stereo[:,0]-stereo[:,1])*.5
    if mode=='side':return side
    n=1024
    z=np.pad(np.stack([mid,side]),((0,0),(n,n)))
    wind=np.hanning(n)
    v=np.lib.stride_tricks.sliding_window_view(z,n,axis=1)[:,::n//4]
    M,S=np.fft.rfft(v*wind,axis=2)
    ratio=np.abs(M)/(np.abs(S)+1e-6)
    mask=np.clip((ratio-.9)/1.6,.1,1)
    y=M*mask if mode=='center' else M*(1-mask)
    result=np.zeros(z.shape[1])
    for k,window in enumerate(np.fft.irfft(y)*wind):
        j=k*(n//4);result[j:j+n]+=window
    return (result[n:-n]/1.5).astype('f')

def infer(clock,x,st,end,scale=1.0,lang='zh',mode='mix'):
    lo=max(0,int(st*16000))
    piece=x[lo:int(end*16000)]
    buf=layer(piece,mode)
    if scale!=1:buf=np.interp(np.arange(0,len(buf),scale),np.arange(len(buf)),buf).astype('f')
    return clock.infer(buf,lang),lo/16000,scale
