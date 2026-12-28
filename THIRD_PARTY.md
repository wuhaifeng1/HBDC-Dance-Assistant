# 致谢与第三方说明 · Credits and third-party notices

[简体中文](README.md) · [English](README.en.md)

## 标识与标语 · Visual credits

**HBDC** 是[华中科技大学国际标准交谊舞俱乐部](https://ese.hust.edu.cn/info/1047/3014.htm)的简称。两份 README 中的[双人交谊舞图标](assets/wujian-logo.svg)、舞会助手与舞会投屏程序内嵌的 [Windows 图标](assets/wujian.ico)，以及[「让交谊舞走进每个人的生活」行楷标语](assets/tagline-xingkai.svg)均来自舞会见 / SongList，沿用原图。原有权利归相应权利人，项目代码的 GPL 许可不涵盖上述素材。

**HBDC** stands for the [HUST Ballroom Dancing Club](https://english.hust.edu.cn/info/1105/3555.htm) at Huazhong University of Science and Technology. The dance icon and calligraphic slogan in both READMEs and the [Windows icon](assets/wujian.ico) embedded in both executables come from 舞会见 / SongList. These assets are reproduced unchanged, remain the property of their respective rights holders and are excluded from the code license.

## 借鉴的算法与资料 · Methods and references

这些资料帮助设计分析流程。这里列的是方法出处，随包组件另列于下表。  
These references informed the methods. The next section identifies bundled components.

| 来源 · Source | 借鉴之处 · Contribution | 实现 · Implementation |
| --- | --- | --- |
| [xycld/lyric-align](https://github.com/xycld/lyric-align) · [torchaudio](https://docs.pytorch.org/audio/stable/tutorials/forced_alignment_tutorial.html) · [sherpa-onnx SenseVoice example](https://github.com/k2-fsa/sherpa-onnx/blob/master/scripts/sense-voice/test.py) | 按短句寻找人声位置，参考 CTC 强制对齐及模型输入处理 / short segments, CTC alignment and model inputs | [ctc_clock.py](src/core/ctc_clock.py) |
| [FMP self-similarity matrices](https://www.audiolabs-erlangen.de/resources/MIR/FMP/C4/C4S2_SSM.html) · [Sync Toolbox](https://github.com/groupmm/synctoolbox) | 比较同一录音中的重复段，仅在局部时差稳定时转移时间点 / repetition and synchronization with a constrained local offset | [replica.py](src/core/replica.py) |
| [Essentia SingleBeatLoudness](https://essentia.upf.edu/reference/std_SingleBeatLoudness.html) · [librosa onset_strength](https://librosa.org/doc/latest/generated/librosa.onset.onset_strength.html) | 用拍点附近频带能量与频谱变化估计听感强弱 / band energy and spectral flux for beat accents | [beat_strength.py](src/core/beat_strength.py) |

## 实际使用的组件 · Included components

| 项目 · Project | 用途 · Role | 许可与出处 · Terms and provenance |
| --- | --- | --- |
| [Beat This!](https://github.com/CPJKU/beat_this) · [nilsbc ONNX conversion](https://huggingface.co/nilsbc/beat-this-onnx) | 节拍与小节首拍 / beat and downbeat inference, final0 | F. Foscarin, J. Schlüter, G. Widmer, ISMIR 2024. © 2024 Institute of Computational Perception, JKU Linz. MIT. See `节拍模型/LICENSE.txt`. |
| [SenseVoice](https://github.com/FunAudioLLM/SenseVoice) · [FunASR](https://github.com/modelscope/FunASR) | 离线人声识别 / quantized ONNX speech model | Alibaba Group. FunASR Model Open Source License Agreement 1.1. See `离线听写/MODEL_LICENSE.txt` and `SenseVoice-LICENSE`. |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 2.0.4 | 本地识别 / speech inference | Apache-2.0 |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) · [DirectML](https://github.com/microsoft/DirectML) | CPU 1.23.2 and optional DirectML provider 1.24.4 | ONNX Runtime MIT. See the bundled LICENSE and ThirdPartyNotices for each runtime. Microsoft components retain their own terms. |
| [OpenCC 1.1.9](https://github.com/BYVoid/OpenCC/tree/ver.1.1.9/data/dictionary) | 简繁转换 / selected equal-length conversions from TSCharacters and TSPhrases | BYVoid and contributors. Apache-2.0. Modifications, hashes and terms in [中文.js](src/core/投屏/中文.js). |
| [text-unidecode 1.3](https://github.com/kmike/text-unidecode) | 汉字无声调读音编号 / reduced, toneless CJK reading IDs | Mikhail Korobov, Sean M. Burke. Artistic License. See [text-align.js](src/core/投屏/text-align.js). |
| [CPython 3.11](https://github.com/python/cpython) · [NumPy 1.26.4](https://github.com/numpy/numpy) | 运行环境与数值计算 / runtime and numerical processing | PSF license and bundled notices, NumPy BSD-3-Clause with third-party notices including OpenBLAS |
| [pyminiaudio 1.73](https://github.com/irmen/pyminiaudio) · [Mutagen 1.48.1](https://github.com/quodlibet/mutagen) | 音频解码及标签读取 / decoding and metadata | MIT, GPL-2.0-or-later respectively. Mutagen Python sources and COPYING are in the runtime packages. |
| [quickjs-ng Python bindings](https://github.com/genotrance/quickjs-ng) 0.18.0.2 · [CFFI](https://github.com/python-cffi/cffi) 2.1.1 · [pycparser](https://github.com/eliben/pycparser) 3.12 | 本地脚本与绑定 / JavaScript execution and native bindings | See package licenses under `离线听写/runtime/packages` (MIT, MIT-0, BSD-3-Clause respectively). |

## 数据来源与兼容性 · Data sources and compatibility

- 感谢舞会见 / SongList 的舞会工程格式与现场工作流。助手可读取兼容的工程清单，投屏与核对页独立生成。感谢不代表原项目背书或许可转授。  
  Thanks to 舞会见 / SongList for the event workflow and project format. The importer reads compatible manifests. The projector and review view are generated independently. No endorsement or relicensing is implied.
- 可选联网匹配涉及 [LRCLIB](https://lrclib.net/)、[AMLL TTML DB](https://github.com/amll-dev/amll-ttml-db)、Apple iTunes、网易云音乐、酷狗及公开搜索服务。曲目、歌词与服务的权利归各自权利人。  
  Optional online lookups use these providers and public search services. Music, lyrics and services retain their respective rights and terms.

## 查看许可原文 · Inspect bundled terms

可以用 ZIP 阅读器打开助手的副本，查看 `离线听写`、`节拍模型`、`gpu_runtime` 下的许可证、包元数据与第三方声明。各文件摘要见 [runtime.json](src/runtime.json)。  
Open a copy of the assistant as a ZIP archive to inspect license files, package metadata and notices in those three directories. The manifest records checksums of the third-party runtime files.
