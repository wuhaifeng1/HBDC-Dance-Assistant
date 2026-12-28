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

[简体中文](README.md) · English · [Credits](THIRD_PARTY.md)

## About

Dance Assistant turns a folder of music into a playlist for a ballroom dance event on Windows. It detects beats and aligns lyrics, then shows the track title, beats and lyrics in sync with playback in your browser.

## Quick start

The app uses Chinese button labels. Follow the labels in bold below.

1. **Download** the [Windows x64 app](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest/download/HBDC-Dance-Assistant.exe). Save it in its own writable folder and double-click it. No Python installation is needed.
2. **Prepare your tracks.** Put the audio files in one folder and number them in playback order, such as `01 Waltz.mp3` and `02 Rumba.mp3`. If you have lyrics, save them alongside the matching track as `01 Waltz.lrc`.
3. **Import the playlist.** Drag the folder or ZIP into the app, or click **选文件夹** (folder) or **选 ZIP 文件** (ZIP).
4. **Create the player.** Leave **完整处理** (full processing) selected and click **开始处理** (start). When it finishes, click **核对词与拍** to check the timing by ear if needed.
5. **Play on the big screen.** Click **启动播放器** (launch player). In your browser, choose a track at the top, press play at the bottom, then click **全屏** (full screen). Press `Esc` to exit full screen.

**Using another computer?** Click **定位文件** (locate file), copy the entire event folder including the audio, then double-click `舞会投屏.exe` on the other computer.

<details>
<summary>Which formats work? What if I have no lyrics?</summary>

The app reads MP3, WAV, FLAC, OGG and SongList v1 projects. Test FLAC and OGG playback in the browser you plan to use at the event.

Processing runs offline by default. To look up lyrics online, select **联网匹配歌词** before starting step 4. This may send titles, artists, albums, search terms or song IDs to third-party services. Beats still appear when no lyrics match.

</details>

<details>
<summary>How do I create or reuse a local library?</summary>

The download includes no database. You can process an event immediately. Automatic results stay out of your reviewed library until you submit them.

- **Create a library.** Click **导出精核 Skill** at the top right. Follow the [track review guide in Chinese](src/core/skills/dance-track-review/SKILL.md) to check and submit your first track. The app creates `舞曲数据库.db` next to the assistant.
- **Reuse a library.** Close the app, back up your compatible database and place `舞曲数据库.db` next to the assistant. The next **完整处理** run reuses reviews for the same recording and dance style.

Share the [Releases link](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest) when distributing the app. Generated players, review pages and drafts can contain lyrics, audio fingerprints or local paths. Keep them private along with your recordings, database and caches.

</details>

<details>
<summary>For developers · Processing, build and test</summary>

The [importer](src/core/flow.py) checks the [local library](src/core/dance_store.py) before running [beat detection](src/core/beat_model.py) and [lyric alignment](src/core/ctc_clock.py) on unmatched recordings. The [projection page](src/core/投屏/projection.js) follows the audio clock.

On Windows x64, use Python 3.11+ and the .NET Framework 4.x C# compiler. Download the EXE matching your source version from [Releases](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases), rename it to `舞会助手.exe` and place it next to `build.py`. The build reads runtimes and models from the EXE using the [SHA-256 manifest](src/runtime.json). Run these commands in PowerShell from the repository root.

```powershell
python -X utf8 build.py
python -X utf8 smoke_test.py ".\build\舞会助手.exe"
```

</details>

[Releases](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest) · [SHA-256](SHA256SUMS) · [GPL v3.0](LICENSE) · [Open-source and artwork credits](THIRD_PARTY.md)
