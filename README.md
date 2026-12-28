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

简体中文 · [English](README.en.md) · [组件与致谢](THIRD_PARTY.md)

**[下载 Windows x64 版](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest)** · [SHA-256](SHA256SUMS)

在 **Assets** 下选择 EXE。下载包不含舞曲数据库，你的曲库由本机独立建立。

舞会助手把一场舞会的音频整理成可播放的歌单。它分析节拍、对齐歌词，生成带有曲名、拍位和逐字歌词的浏览器投屏页。工作人员可以先在核对页找出可疑段落，回听后再决定哪些结果值得存入自己的曲库。

## 第一次使用

1. 在 64 位 Windows 上，把 **舞会助手.exe** 放进单独、可写的文件夹。直接运行即可，无需额外安装 Python。投屏需要支持本地音频的现代浏览器。
2. 选择一场舞会的文件夹或 ZIP，支持 MP3、WAV、FLAC、OGG 和 SongList v1 工程。普通文件夹按文件名排序，建议用 01、02、03 编号。同名 LRC 可以和音频放在一起。
3. 选 **完整处理**。默认离线。如果勾选 **联网匹配歌词**，助手可能把曲名、歌手、专辑、检索关键词或公开歌曲编号提交给第三方服务。找不到可靠歌词时，仍会保留节拍。
4. 在结果中点 **核对词与拍**，或双击场次里的 **舞会投屏.exe**。在浏览器选择曲目，点击播放，再点全屏。移动到另一台电脑时请复制整场文件夹，保留原曲的相对位置。

投屏程序按需生成本地 HTML。屏幕上方可以选曲，下方可以暂停、拖动进度或前后切歌。全屏时移到上下边缘可找回控件，按 Esc 退出。浏览器对 OGG 和 FLAC 的支持可能不同，演出前请实际试播。

## 怎样使用自己的数据库

| 操作 | 结果 |
| --- | --- |
| 第一次完整处理 | 无需数据库。自动分析会生成投屏和缓存，候选稿不会自动入库。 |
| 保存第一首精核稿 | 从助手导出 **精核 Skill**，按[逐曲指南](src/core/skills/dance-track-review/SKILL.md)准备工作稿、核对并执行 `review.py publish`。成功提交后，助手在自身旁边创建 `舞曲数据库.db` 并更新当前场次。 |
| 下次完整处理 | 用音频文件的 SHA-256 和舞种查找已核准记录。同名的另一版录音会重新分析。 |
| 使用另一套曲库 | 在另一文件夹放一份助手。要沿用旧库，请先关闭助手、备份，然后把兼容的 `舞曲数据库.db` 放到新助手旁边。 |

每个目录使用固定库名，不用填写服务器地址。不要手工创建空文件或把其他类型的数据库改成这个名字。提交只更新当前场次，其他场次需要重新完整处理。遇到版本冲突，请先保留修订稿，刷新后重新导出、合并并核对。回读通过只证明写入一致，现场效果仍需人工确认。

**分享前请检查文件。** 只分发通用助手及源码。你生成的投屏程序含场次资料、歌词和指纹，核对页和工作稿可能含本地路径。数据库、音频、工作稿及 `%LOCALAPPDATA%\DanceAssistant` 下的分析与展示缓存均应留在本地。使用外部模型处理工作稿时，请自行决定允许分享的内容。

## 处理机制

- [导入和调度](src/core/flow.py)读取工程，先查本地库，再将未命中的曲目送往录音识别、词拍匹配和全曲复核。对有疑点的段落追加复核。
- [节拍分析](src/core/beat_model.py)使用 Beat This! 估计节拍和强拍，再结合舞种、拍号与局部能量生成拍灯。[歌词校时](src/core/ctc_clock.py)用人声证据辅助定位。歌词版本、剪辑接缝与伴唱仍需复听。
- [本地曲库](src/core/dance_store.py)用 SQLite 保存精核结果。[逐曲提交](src/core/studio.py)校验录音、版本和修订稿，回写场次并回读。
- [投屏](src/core/投屏/projection.js)用浏览器音频时钟驱动拍位和歌词。支持读取 SongList 工程，展示端独立实现，未打包舞会见播放器及其主题。

## 构建和自测

在 Windows x64 上使用 Python 3.11 或更高版本和 .NET Framework 4.x 的 C# 编译器。把同版的 `舞会助手.exe` 放在本文件旁边，在 PowerShell 中执行以下命令。

```powershell
python -X utf8 build.py
python -X utf8 smoke_test.py ".\build\舞会助手.exe"
```

脚本从源码编译两个启动器、打包分析逻辑，并按 [SHA-256 清单](src/runtime.json)读取已发布 EXE 中的第三方运行库和模型。首次构建需要这份二进制依赖，单独下载源码无法离线重建。构建不会覆盖已有输出。自测在临时目录生成合成脉冲，验证离线处理、投屏和核对页生成、精核入库及二次命中。

## 许可与致谢

本项目原创代码使用 [GNU GPL v3.0](LICENSE)。第三方组件、模型、词典及外部服务各自适用原有条款。特别感谢 [Beat This!](https://github.com/CPJKU/beat_this)、[SenseVoice](https://github.com/FunAudioLLM/SenseVoice)、[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)、[OpenCC](https://github.com/BYVoid/OpenCC) 等项目。算法参考和数据来源见[完整致谢](THIRD_PARTY.md)。
