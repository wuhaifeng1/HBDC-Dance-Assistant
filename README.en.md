<p align="center">
  <img src="assets/wujian-logo.svg" alt="舞会见 · 双人交谊舞" width="88">
</p>
<h1 align="center">Dance Assistant</h1>
<p align="center">
  <strong>HUST Ballroom Dancing Club (HBDC)</strong><br>
  Huazhong University of Science and Technology<br>
  华中科技大学国际标准交谊舞俱乐部
</p>
<p align="center">
  <img src="assets/tagline-xingkai.svg" alt="让交谊舞走进每个人的生活" width="355">
</p>
<p align="center">Bringing ballroom dance into everyday life for everyone.</p>

[简体中文](README.md) · English

## 1. Overview

Dance Assistant is a Windows application for preparing and presenting music at ballroom dance events. It organizes recordings into a playlist, detects beats and aligns lyrics with the vocals. During playback, the browser displays the track title, beat positions and lyrics in time with the music.

The app runs offline by default. The download contains no music database, and you can prepare your first event without setting up a library.

## 2. Instructions

### 2.1 Download and launch the application

[Download Dance Assistant](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest/download/HBDC-Dance-Assistant.exe) on a 64-bit Windows computer. Create a folder where you can save files, move `HBDC-Dance-Assistant.exe` into it and double-click the file. The interface is in Chinese. The instructions below include the labels you will see.

### 2.2 Prepare and import the music

Place all recordings for one event in a single folder. The app sorts tracks by filename, so number them in playback order, for example `01 Waltz.mp3` and `02 Rumba.mp3`. If you have lyrics for the first track, save them as `01 Waltz.lrc` in the same folder.

Drag the folder or a ZIP archive of it into the application window. Check that the displayed name and path are correct. The app accepts MP3, WAV, FLAC and OGG files, as well as SongList v1 projects.

### 2.3 Generate and review the playlist

Select “完整处理” (Full processing) and click “开始处理” (Start). Once processing finishes, click “核对词与拍” (Review lyrics and beats). Listen to the tracks and check whether the lyrics and beat indicators follow the music.

To search for lyrics online, select “联网匹配歌词” (Look up lyrics online) before starting. This may send track titles, artists, albums, search terms or song identifiers to third-party services. The player can still display beats when no lyrics match.

### 2.4 Play music on the event screen

Click “启动播放器” (Launch player). Choose a track at the top of the browser window and press play at the bottom. Check the sound and display, then click “全屏” (Full screen). Press `Esc` to leave full screen.

If you will use another computer at the venue, click “定位文件” (Locate file). Copy the entire event folder, including the recordings and `舞会投屏.exe`, to that computer. Double-click `舞会投屏.exe` to test playback.

### 2.5 Create or reuse a local library (optional)

To save reviewed timing, click “导出精核 Skill” (Export review skill) in the upper right. Follow the [track review guide in Chinese](src/core/skills/dance-track-review/SKILL.md) to check and submit a track. The first successful submission creates `舞曲数据库.db` alongside the application. The app reuses your review when it encounters the same recording and dance style again.

If you already have a compatible library, close the app, back up the database and place `舞曲数据库.db` in the application folder. To share the software, send the [release page](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest) and keep your database, recordings and event files private.

## 3. Developer guide

### 3.1 Processing workflow

The [importer](src/core/flow.py) checks the [local library](src/core/dance_store.py) before running [beat detection](src/core/beat_model.py) and [lyric alignment](src/core/ctc_clock.py) on unmatched recordings. The [projection page](src/core/投屏/projection.js) follows the audio clock.

### 3.2 Building and testing

On Windows x64, use Python 3.11+ and the .NET Framework 4.x C# compiler.

Download the EXE matching your source version from [Releases](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases), rename it to `舞会助手.exe` and place it next to `build.py`. The build reads runtimes and models from the EXE using the [dependency manifest](src/runtime.json).

From the repository root, run the following commands in PowerShell to build the app and test offline processing, projection and library access.

```powershell
python -X utf8 build.py
python -X utf8 smoke_test.py ".\build\舞会助手.exe"
```

## 4. Projects and acknowledgments

| Project | Contribution |
| --- | --- |
| [Beat This!](https://github.com/CPJKU/beat_this) | Detects beats and the first beat of each bar. |
| [SenseVoice](https://github.com/FunAudioLLM/SenseVoice) and [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) | Recognize vocals locally to help time the lyrics. |
| [lyric-align](https://github.com/xycld/lyric-align) and [torchaudio](https://docs.pytorch.org/audio/stable/tutorials/forced_alignment_tutorial.html) | Informed the method for aligning each lyric line with the recording. |
| [Sync Toolbox](https://github.com/groupmm/synctoolbox) | Informed timing checks across repeated passages. |
| [Essentia](https://essentia.upf.edu/reference/std_SingleBeatLoudness.html) and [librosa](https://librosa.org/doc/latest/generated/librosa.onset.onset_strength.html) | Guided the analysis of beat strength. |
| [OpenCC](https://github.com/BYVoid/OpenCC) | Provides dictionaries for converting between simplified and traditional Chinese. |

The playlist design draws on 舞会见 (SongList), the source of the icon and slogan above. See the [third-party notices](THIRD_PARTY.md) and [project license](LICENSE) for details.
