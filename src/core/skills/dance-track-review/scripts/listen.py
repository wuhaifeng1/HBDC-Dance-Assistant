"""python -X utf8 listen.py 修订.json [起点秒 终点秒]，只读本地录音。"""
import base64
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import wave

RATE = 16000


def segments(duration):
    start = 0
    while True:
        end = min(start + 20, duration)
        yield {'start': start, 'end': end}
        if end == duration:
            break
        start = end - 2


def decode(raw, start, end):
    try:
        import miniaudio
    except ImportError:
        try:
            import numpy as np
            import soundfile as sf
        except ImportError:
            raise ValueError('请使用本机已有 miniaudio 或 soundfile 和 numpy 的 Python 环境。') from None
        with sf.SoundFile(io.BytesIO(raw)) as src:
            rate = src.samplerate
            duration = src.frames / rate
            if end is None:
                return duration, b''
            first = round(start * rate)
            src.seek(first)
            frames = src.read(round(end * rate) - first, dtype='float32', always_2d=True)
        x = frames.mean(axis=1)
        if rate != RATE and len(x):
            width = min(len(x), max(1, round(rate / RATE)))
            x = np.convolve(x, np.ones(width) / width, mode='same')
            points = np.arange(round(len(x) * RATE / rate)) * rate / RATE
            x = np.interp(points, np.arange(len(x)), x)
        return duration, np.clip(x * 32768, -32768, 32767).astype('<i2').tobytes()
    audio = miniaudio.decode(raw, output_format=miniaudio.SampleFormat.SIGNED16,
                             nchannels=1, sample_rate=RATE)
    pcm = b'' if end is None else audio.samples[round(start * RATE):round(end * RATE)].tobytes()
    return audio.duration, pcm


def main(args):
    if len(args) not in (1, 3):
        raise ValueError('用法：python -X utf8 listen.py 修订.json [起点秒 终点秒]')
    meta = json.loads(Path(args[0]).read_text(encoding='utf-8-sig'))
    identity = meta['identity']
    path, duration = Path(meta['audio']), float(identity['duration'])
    if not path.is_absolute() or path.anchor.startswith(('\\\\', '//')):
        raise ValueError('audio 必须是本机录音的绝对路径。')
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('修订.json 中的录音时长无效。')
    start, end = (0, None) if len(args) == 1 else map(float, args[1:])
    if end is not None and not 0 <= start < end <= duration:
        raise ValueError(f'片段应满足 0 ≤ 起点 < 终点 ≤ {duration} 秒。')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != identity['sha256'].lower():
        raise ValueError('原录音 SHA-256 与修订.json 不一致，已停止。')
    try:
        actual, pcm = decode(raw, start, end)
    except Exception as exc:
        raise ValueError(f'无法解码本地录音。{exc}') from exc
    # MP3 decoders may differ slightly in their handling of encoder padding.
    if actual <= 0 or abs(actual - duration) > .12:
        raise ValueError(f'录音时长 {actual:.3f} 秒与修订.json 的 {duration} 秒不符。')
    if end is None:
        return json.dumps(dict(track=identity['track'], duration=duration, segments=list(segments(duration))))
    if not pcm:
        raise ValueError('所选片段没有解码到音频，请核对起止秒数。')
    out = io.BytesIO()
    with wave.open(out, 'wb') as dst:
        dst.setparams((1, 2, RATE, 0, 'NONE', ''))
        dst.writeframes(pcm)
    return 'data:audio/wav;base64,' + base64.b64encode(out.getvalue()).decode('ascii')


if __name__ == '__main__':
    try:
        sys.stdout.write(main(sys.argv[1:]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        sys.exit(f'试听失败。{exc}')
