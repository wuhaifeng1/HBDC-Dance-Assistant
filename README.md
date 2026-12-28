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

## 项目简介

舞会助手能把一场舞会的音乐整理成歌单，自动检测节拍、对齐歌词。播放时，浏览器会同步显示曲名、拍位和歌词，方便现场投屏。

## 如何使用

1. **[下载舞会助手（Windows x64）](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest/download/HBDC-Dance-Assistant.exe)**　把下载的 EXE 放进一个可写的独立文件夹，双击运行。无需安装 Python。
2. **准备舞曲**　把音乐放在同一个文件夹，按播放顺序命名，如 `01 慢四.mp3`、`02 伦巴.mp3`。有歌词时，把同名文件（如 `01 慢四.lrc`）放在旁边。
3. **导入歌单**　把文件夹或 ZIP 拖进助手，也可以点 **选文件夹** 或 **选 ZIP 文件**。
4. **处理歌单**　保留默认的 **完整处理**，点 **开始处理**。完成后可点 **核对词与拍**，试听并检查歌词和节拍。
5. **全屏播放**　点 **启动播放器**，在浏览器顶部选曲，点底部播放键，再点 **全屏**。按 `Esc` 退出全屏。

**换电脑播放**　点 **定位文件**，把整个舞会文件夹连同原曲一起复制到另一台电脑，再双击里面的 `舞会投屏.exe`。

<details>
<summary>支持哪些格式？没有歌词怎么办？</summary>

支持 MP3、WAV、FLAC、OGG 和 SongList v1 工程。使用 FLAC 或 OGG 时，建议提前在投屏电脑上试播。

默认离线处理。没有本地歌词时，可以在第 4 步开始前勾选 **联网匹配歌词**。这可能会向第三方服务发送曲名、歌手、专辑、搜索词或歌曲编号。找不到匹配歌词时仍可显示节拍。

</details>

<details>
<summary>如何建立或使用自己的曲库？</summary>

下载包不含舞曲数据库，第一次使用直接处理即可。只有核对并提交的曲目才会入库。

- **新建曲库**　点右上角的 **导出精核 Skill**，按[逐曲指南](src/core/skills/dance-track-review/SKILL.md)核对并提交第一首歌。成功后，助手会在自身所在文件夹创建 `舞曲数据库.db`。
- **沿用曲库**　关闭助手，备份已有的兼容数据库，再把 `舞曲数据库.db` 放到助手旁边。下次选 **完整处理** 时，助手会自动复用同一录音、同一舞种的核对结果。

对外分享软件时请使用 [Releases](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest) 链接。场次投屏程序、核对页和工作稿可能含有歌词、录音指纹或本机路径，请和音频、数据库、缓存一起留在本地。

</details>

<details>
<summary>开发者：处理流程、构建与自测</summary>

[导入歌单](src/core/flow.py)后先查[本地曲库](src/core/dance_store.py)，对未命中的录音进行[节拍分析](src/core/beat_model.py)和[歌词校时](src/core/ctc_clock.py)。[投屏页](src/core/投屏/projection.js)按音频播放进度更新拍位和歌词。

在 Windows x64 上准备 Python 3.11+ 和 .NET Framework 4.x 的 C# 编译器。从 [Releases](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases) 下载与源码同版本的 EXE，重命名为 `舞会助手.exe`，放到 `build.py` 旁边。构建脚本按 [SHA-256 清单](src/runtime.json)从中读取运行库和模型。在项目根目录打开 PowerShell，运行以下命令。

```powershell
python -X utf8 build.py
python -X utf8 smoke_test.py ".\build\舞会助手.exe"
```

</details>

[版本与下载](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest) · [SHA-256](SHA256SUMS) · [GPL v3.0](LICENSE) · [开源项目与素材致谢](THIRD_PARTY.md)
