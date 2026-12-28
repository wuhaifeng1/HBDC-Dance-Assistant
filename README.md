<p align="center">
  <img src="assets/wujian-logo.svg" alt="舞会见 · 双人交谊舞" width="88">
</p>
<h1 align="center">舞会助手</h1>
<p align="center">
  <strong>华中科技大学国际标准交谊舞俱乐部（HBDC）</strong><br>
  HUST Ballroom Dancing Club
</p>
<p align="center">
  <img src="assets/tagline-xingkai.svg" alt="让交谊舞走进每个人的生活" width="355">
</p>

简体中文 · [English](README.en.md)

## 1 项目简介

舞会助手是一款用于舞会筹备和现场投屏的 Windows 应用。筹备时，助手根据导入的音乐生成歌单，自动检测节拍，并将歌词与演唱时间对齐。现场播放时，浏览器随音乐同步显示曲名、拍位和歌词。

助手默认离线运行。发布包不含舞曲数据库，首次使用时无需配置曲库。

## 2 使用方法

### 2.1 下载与启动

在 64 位 Windows 电脑上[下载舞会助手](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest/download/HBDC-Dance-Assistant.exe)。新建一个可写入的文件夹，将下载的 `HBDC-Dance-Assistant.exe` 放入其中，双击即可运行。

### 2.2 准备与导入舞曲

将同一场舞会的音频放在一个文件夹中。助手按文件名排列曲目，建议用数字标明播放顺序，例如 `01 慢四.mp3`、`02 伦巴.mp3`。如有歌词，请将歌词文件与对应的音频放在一起，并使用相同的文件名，例如 `01 慢四.lrc`。

将文件夹或其 ZIP 压缩包拖入助手窗口，确认窗口中显示的名称和路径正确。助手支持 MP3、WAV、FLAC、OGG 音频，也可直接导入 SongList v1 工程。

### 2.3 生成与核对歌单

选中“完整处理”，点击“开始处理”。处理完成后，点击“核对词与拍”，试听曲目，检查歌词出现的时间和拍位变化是否与音乐一致。

如需在线查找歌词，请在开始处理前勾选“联网匹配歌词”。助手可能向第三方服务发送曲名、歌手、专辑、搜索词或歌曲编号。未找到匹配歌词时，投屏仍可显示节拍。

### 2.4 现场播放与投屏

点击“启动播放器”，在浏览器顶部选择曲目，点击底部的播放键。确认声音和画面正常后，点击“全屏”。按 `Esc` 键可退出全屏。

如需换用现场电脑，请点击“定位文件”，将包含原曲和 `舞会投屏.exe` 的整个舞会文件夹复制到现场电脑，再双击其中的 `舞会投屏.exe` 试播。

### 2.5 建立与复用本地曲库（可选）

如需保留核对结果，点击助手右上角的“导出精核 Skill”，按照[逐曲核对指南](src/core/skills/dance-track-review/SKILL.md)核对并提交曲目。首次提交成功后，助手会在程序所在文件夹中创建 `舞曲数据库.db`。下次处理同一录音和舞种时，助手会自动沿用已提交的结果。

如已有兼容的曲库，请关闭助手，备份数据库，再将 `舞曲数据库.db` 放入助手所在文件夹。对外分享软件时，建议只提供[发布页链接](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest)，将曲库、音频和含有场次资料的投屏文件留在本地。

## 3 开发者说明

### 3.1 处理流程

[导入歌单](src/core/flow.py)后先查[本地曲库](src/core/dance_store.py)，对未命中的录音进行[节拍分析](src/core/beat_model.py)和[歌词校时](src/core/ctc_clock.py)。[投屏页](src/core/投屏/projection.js)按音频播放进度更新拍位和歌词。

### 3.2 源码构建与测试

在 64 位 Windows 系统上安装 Python 3.11 或更高版本，并准备 .NET Framework 4.x 的 C# 编译器。

从[发布页](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases) 下载与源码同版本的 EXE，重命名为 `舞会助手.exe`，放到 `build.py` 旁边。构建脚本按[依赖清单](src/runtime.json)从中读取运行库和模型。

在项目根目录打开 PowerShell，依次执行以下命令，构建程序并测试离线处理、投屏和曲库读写功能。

```powershell
python -X utf8 build.py
python -X utf8 smoke_test.py ".\build\舞会助手.exe"
```

## 4 借鉴项目与致谢

| 项目 | 用途 |
| --- | --- |
| [Beat This!](https://github.com/CPJKU/beat_this) | 检测节拍和每小节的第一拍。 |
| [SenseVoice](https://github.com/FunAudioLLM/SenseVoice)、[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) | 在本地识别人声，辅助定位歌词。 |
| [lyric-align](https://github.com/xycld/lyric-align)、[torchaudio](https://docs.pytorch.org/audio/stable/tutorials/forced_alignment_tutorial.html) | 参考其对齐方法，确定每句歌词的演唱时间。 |
| [Sync Toolbox](https://github.com/groupmm/synctoolbox) | 参考其音频同步方法，校对重复段落的时间。 |
| [Essentia](https://essentia.upf.edu/reference/std_SingleBeatLoudness.html)、[librosa](https://librosa.org/doc/latest/generated/librosa.onset.onset_strength.html) | 参考其音频分析方法，判断每一拍的强弱。 |
| [OpenCC](https://github.com/BYVoid/OpenCC) | 使用其词典进行歌词简繁转换。 |

感谢舞会见（SongList）提供的舞会歌单设计参考。页首图标和标语均来自舞会见。更多来源及许可见[第三方说明](THIRD_PARTY.md)和[项目许可证](LICENSE)。
