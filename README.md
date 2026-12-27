# ytcue

*Note: This repository was written as an experiment exploring AI-assisted development with Google Antigravity.*

A modular Python CLI tool suite for turning YouTube mix tracklists into MusicBee-compatible CUE sheets, structured JSON, or live per-track metadata in `mpv`. Each tool does one job and composes over pipes.

## What ytcue does

YouTube mixes usually arrive as one long audio file or stream. Music players and scrobblers treat the whole mix as a single song, so track names never update and tracks under 4 minutes miss scrobble thresholds. `ytcue` finds the tracklist from YouTube chapters, the video description, or the top comments, splits each line into artist and title, and outputs it in the format your player needs.

### Turn a downloaded mix into a chaptered CUE sheet

```bash
ytcue mix.flac
```

`ytcue` reads tags from `mix.flac` (including any embedded YouTube URL), pulls the tracklist, and writes `mix.cue`:

```cue
REM GENRE "Mix"
PERFORMER "Various Artists"
TITLE "Late Night House Mix"
FILE "mix.flac" WAVE
  TRACK 01 AUDIO
    TITLE "Opening"
    PERFORMER "Artist One"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Middle"
    PERFORMER "Artist Two"
    INDEX 01 03:00:00
  TRACK 03 AUDIO
    TITLE "Closing"
    PERFORMER "Artist Three"
    INDEX 01 06:00:00
```

### Pull a structured tracklist as JSON

```bash
ytcue --json "https://www.youtube.com/watch?v=abc123"
```

```json
{
  "title": "Late Night House Mix",
  "url": "https://www.youtube.com/watch?v=abc123",
  "duration": 540.0,
  "thumbnail": "https://i.ytimg.com/vi/abc123/hqdefault.jpg",
  "source": "chapters",
  "tracks": [
    {
      "index": 1,
      "start_time": "00:00",
      "start": 0.0,
      "end": 180.0,
      "duration": 180.0,
      "artist": "Artist One",
      "title": "Opening",
      "label": null
    }
  ]
}
```

### Report individual tracks while streaming a mix in mpv

```bash
ytcue-live install-mpv
mpv "https://www.youtube.com/watch?v=abc123"
```

`mpv` plays the mix as one continuous stream with no file splitting. When a mix loads, `ytcue-live` reads `chapter-list` and `metadata.ytdl_description` directly from `mpv` (falling back to comments in the background if needed), writes parsed tracks back into `mpv`'s chapter list, and publishes per-track artist, title, album, artwork, and track duration to MPRIS on Linux or SMTC on Windows. Scrobblers like Pano Scrobbler see each track's real duration instead of the full mix length, so songs under 4 minutes scrobble properly.

For scripts or debugging, attach with `--sink jsonl`:

```bash
ytcue-live --ipc /tmp/mpv.sock --sink jsonl
```

```json
{"event": "track_changed", "session_id": 1, "track_index": 0, "track_number": 1, "track_count": 3, "artist": "Artist One", "title": "Opening", "album": "Late Night House Mix", "duration": 180.0, "position": 12.0, "is_playing": true, "art_url": "https://i.ytimg.com/vi/abc123/hqdefault.jpg", "url": "https://www.youtube.com/watch?v=abc123", "seek_revision": 0}
```

## Installation

```bash
uv pip install -e .

# Include MPRIS (Linux) or SMTC (Windows) dependencies for ytcue-live
uv pip install -e ".[live]"
```

For full YouTube compatibility, install [Deno](https://deno.land/) (`winget install --id=DenoLand.Deno` on Windows).

## Quick Start

```bash
# From multiple local audio files (auto-searches each, writes .cue files)
ytcue track1.mp3 track2.flac URL1

# Batch: interactively process folders or multiple files
ytcue-batch ./my_mixes/ file1.mp3

# Fully autonomous: recursively process directories or multiple files
ytcue-auto ./music_library/ file1.mp3
```

## Tool Suite

| Tool | Purpose |
|---|---|
| `ytcue` | All-in-one orchestrator (chapters/description → comments fallback → CUE or JSON) |
| `ytcue-live` | Live track reporter for `mpv` (MPRIS on Linux, SMTC on Windows, JSONL) |
| `ytcue-batch` | Interactive batch processing for directories |
| `ytcue-auto` | Fully autonomous recursive processing |
| `ytcue-parse` | Core parser: tracklist text → CUE sheet or JSON |
| `ytdesc` | Fetch YouTube description → stdout |
| `ytcomments` | Find tracklist in comments → stdout |
| `ytaudio-query` | Audio file tags → search query string |

## Piping Examples

```bash
ytdesc "https://youtube..." | ytcue-parse -a mix.flac > mix.cue
ytcomments "https://youtube..." | ytcue-parse -a mix.flac > mix.cue
ytcue --json "https://youtube..."
ytcue-live --ipc /tmp/mpv.sock --sink jsonl
```

## Documentation

- **[Usage Guide](docs/usage.md)** — Detailed tool reference, options, and composition examples
- **[Live Track Reporting](docs/live.md)** — Streaming YouTube mixes in `mpv` with MPRIS, SMTC, or JSONL
- **[Parsing Heuristics](docs/heuristics.md)** — How the parser splits artists, titles, and handles edge cases
- **[MusicBee Compatibility](docs/musicbee.md)** — CUE sheet format requirements for MusicBee

## Contributing

Contributions are welcome! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on how to get started.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
