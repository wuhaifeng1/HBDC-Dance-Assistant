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

**[Download for Windows x64](https://github.com/wuhaifeng1/HBDC-Dance-Assistant/releases/latest)** · [SHA-256](SHA256SUMS)

Select the EXE under **Assets**. The download is database-free. Your reviewed library stays on your computer.

Turn a folder of dance tracks into a playlist with a projection view. The app estimates beats, aligns lyrics, and highlights words and beat positions in a local browser. A separate review page helps you locate passages to check by ear before saving a track to your library. The Windows interface is in Chinese.

## First run

1. Put **舞会助手.exe** in its own writable folder on 64-bit Windows. No separate Python installation is needed to run the app. Use a modern browser with local audio support.
2. Select one event folder or ZIP. MP3, WAV, FLAC, OGG and SongList v1 projects are supported. For a plain folder, number tracks 01, 02, 03 to control filename order. You can place a matching LRC file beside each recording.
3. Choose **完整处理** (full processing). Matching starts offline by default. Enabling **联网匹配歌词** may send track names, artists, albums, search terms or public track IDs to external services. A track can still display beats without reliable lyrics.
4. Choose **核对词与拍** (review) or double-click **舞会投屏.exe** in the event folder. Select a track, start playback and switch to full screen. When moving an event to another machine, copy the entire folder and preserve the original audio paths relative to it.

The projector renders local HTML on demand. Use the top bar to select tracks and the bottom controls to pause, seek and skip. In full screen, move the pointer to the top or bottom to reveal the controls. Press Esc to exit. Test your browser with OGG and FLAC before a live event.

## Bring your own library

| Action | What happens |
| --- | --- |
| Process an event for the first time | No database is required. Automatic analysis produces a projection and a cache. The draft stays out of the reviewed library. |
| Save your first review | Choose **导出精核 Skill**. Follow the [review guide in Chinese](src/core/skills/dance-track-review/SKILL.md) to prepare, check and publish with `review.py publish`. A successful first submission creates `舞曲数据库.db` beside the assistant and updates the current event. |
| Process the same recording again | The app looks up the audio SHA-256 and dance type. A different recording with the same title is analyzed separately. |
| Switch libraries | Put a separate copy of the assistant in another folder. To reuse a compatible library, close the app, back up the file and put it beside the second executable under the fixed name `舞曲数据库.db`. |

There is no server configuration. Avoid creating a blank file or renaming an unrelated database. Only the current event is updated at submission. Run full processing again for other events. If versions conflict, retain your changes, refresh, then prepare and reconcile a new draft. A verified write confirms consistency. Check the actual timing by ear.

**Keep event files private.** The generated projector contains event metadata, lyrics and fingerprints. Review pages and drafts may contain local paths. Exclude audio, databases, workspaces and caches under `%LOCALAPPDATA%\DanceAssistant` from any distribution. Decide what to share before using an external model to review drafts.

## How it works

- [Ingestion and scheduling](src/core/flow.py) read the project, look up reviewed tracks, analyze unmatched recordings, and revisit uncertain passages.
- [Beat analysis](src/core/beat_model.py) uses Beat This! predictions, dance type, meter and local energy. [Vocal timing](src/core/ctc_clock.py) provides alignment evidence. Review edits, backing vocals and version mismatches manually.
- [SQLite storage](src/core/dance_store.py) holds reviewed results. [Track submission](src/core/studio.py) checks the recording, revision and draft, updates the event and reads it back.
- [Projection](src/core/投屏/projection.js) follows the audio clock. The app reads SongList projects and uses an independent renderer. It does not bundle the SongList player or its themes.

## Build and test

Use Windows x64, Python 3.11 or later and the .NET Framework 4.x C# compiler. Place the matching **舞会助手.exe** next to this file and run in PowerShell.

```powershell
python -X utf8 build.py
python -X utf8 smoke_test.py ".\build\舞会助手.exe"
```

The build compiles both launchers, packages the analysis code, and reads third-party runtimes and models from the matching distribution against a [SHA-256 manifest](src/runtime.json). A source-only checkout requires this binary input for an offline build. Existing output is never overwritten. The smoke test generates synthetic pulses in a temporary directory, runs offline analysis, checks both views, publishes a test record and verifies reuse.

## License and credits

Original code is licensed under [GNU GPL v3.0](LICENSE). Third-party code, models, dictionaries and external services retain their individual terms. Thanks to [Beat This!](https://github.com/CPJKU/beat_this), [SenseVoice](https://github.com/FunAudioLLM/SenseVoice), [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) and [OpenCC](https://github.com/BYVoid/OpenCC). See [credits and sources](THIRD_PARTY.md) for the full breakdown.
