"""Beat This! (JKU, ISMIR 2024) final0, with a local NumPy front end.
https://github.com/CPJKU/beat_this. See 节拍模型/LICENSE.txt for attribution.
Only decoded audio is used. One model instance per analysis worker.
"""
from functools import lru_cache
from pathlib import Path
import os
import sys
import miniaudio
import numpy as np

MODEL = Path(__file__).resolve().parent / '节拍模型'
RATE = 22050
FPS = 50


@lru_cache(maxsize=1)
def _session():
    if not (MODEL / 'final0.onnx').is_file():
        raise FileNotFoundError('节拍模型未安装')
    sys.path.insert(0, str(MODEL))
    try:
        import onnxruntime as ort
    finally:
        sys.path.pop(0)
    opt = ort.SessionOptions()
    opt.enable_cpu_mem_arena = False
    opt.enable_mem_pattern = False
    opt.intra_op_num_threads = min(4,max(1,int(os.environ.get('DANCE_BEAT_THREADS','2'))))
    opt.inter_op_num_threads = 1
    opt.add_session_config_entry('session.intra_op.allow_spinning','0')
    opt.add_session_config_entry('session.inter_op.allow_spinning','0')
    return ort.InferenceSession(str(MODEL / 'final0.onnx'), sess_options=opt,
                                providers=['CPUExecutionProvider'])


@lru_cache(maxsize=1)
def filters():
    # Match torchaudio's Slaney scale without area normalization.
    edges = np.linspace(30*3/200, 15+27*np.log(11)/np.log(6.4), 130)
    hz = np.where(edges<=15, edges*200/3, 1000*np.exp((edges-15)*np.log(6.4)/27))
    f = np.fft.rfftfreq(1024,1/RATE)[:,None]
    return np.maximum(0,np.minimum((f-hz[:-2])/(hz[1:-1]-hz[:-2]),
                            (hz[2:]-f)/(hz[2:]-hz[1:-1]))).astype(np.float32)


def features(path):
    snd = miniaudio.decode(Path(path).read_bytes(),output_format=miniaudio.SampleFormat.FLOAT32,
                           nchannels=1,sample_rate=RATE)
    x = np.frombuffer(snd.samples,dtype=np.float32)
    if len(x)<2 or not np.isfinite(x).all():
        raise ValueError('节拍分析没有有效音频')
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(x,512,mode='reflect'),1024)[::441]
    win = (np.hanning(1025)[:-1]/32).astype(np.float32)
    bank = filters()
    mel = np.empty((len(frames),128),np.float32)
    for i in range(0,len(frames),512):
        fft = np.abs(np.fft.rfft(frames[i:i+512]*win)).astype(np.float32)
        mel[i:i+512] = np.log1p(1000*(fft@bank))
    return mel


def predict(path):
    from gpu_dispatch import beat
    mel = features(path)
    # Keep the 6-frame border out of the output. Blend a little extra context
    # so that chunk boundaries are not interpreted as musical cuts.
    x = np.pad(mel,((6,6),(0,0)))
    total = len(mel)
    n = min(1500,len(x))
    last = len(x)-n
    starts = np.rint(np.linspace(0,last,1+int(np.ceil(last/1350)))).astype(int)
    scores = np.zeros((2,total),np.float32)
    weight = np.zeros(total,np.float32)
    for start in starts:
        block = x[start:start+n]
        inp = block if n>=128 else np.pad(block,((0,128-n),(0,0)))
        raw = beat(inp)
        if raw is None:
            raw = _session().run(['beat_logits','downbeat_logits'],{'mel':inp[None]})
        result = np.vstack(raw)[:,6:n-6]
        w = np.minimum(1, np.minimum(np.arange(n-12)+1,np.arange(n-12,0,-1))/70)
        scores[:,start:start+n-12] += result*w
        weight[start:start+n-12] += w
    if np.any(weight<=0) or not np.isfinite(scores).all():
        raise ValueError('模型未返回完整的拍点分数')
    return scores/weight

