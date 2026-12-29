# ytcue

*Note: This repository is an experiment in AI-assisted development with Google Antigravity.*

ytcue is a set of small Python command-line tools. They turn YouTube mix tracklists into MusicBee-compatible CUE sheets, structured JSON, or live per-track metadata while `mpv` streams the mix. Each tool does one job and composes over pipes.

## What ytcue does

A YouTube mix usually arrives as one long audio file or stream. Players and scrobblers treat it as a single song, so track names never update and the scrobbler logs the whole mix once instead of each track. `ytcue` finds the tracklist in the YouTube chapters, the video description, or the top comments, splits each line into artist and title, and outputs the format your player needs.

### Turn a downloaded mix into a chaptered CUE sheet

```bash
ytcue mix.flac
```

`ytcue` reads the tags from `mix.flac` (including an embedded YouTube URL), fetches the tracklist, and writes `mix.cue`:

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

`mpv` plays the mix as one continuous stream, with no file splitting. When the mix loads, `ytcue-live` reads `chapter-list` and `metadata.ytdl_description` from `mpv`, and falls back to the top comments in the background if neither has a tracklist. It writes the parsed tracks back into `mpv`'s chapter list. It also publishes each track's artist, title, album, artwork, and duration to MPRIS on Linux or SMTC on Windows. Scrobblers such as Pano Scrobbler see the track's real duration instead of the mix length, so tracks under 4 minutes scrobble.

For scripts or debugging, attach to a running `mpv` with `--sink jsonl`:

```bash
ytcue-live --ipc /tmp/mpv.sock --sink jsonl
```

```json
{"event": "track_changed", "session_id": 1, "track_index": 0, "track_number": 1, "track_count": 3, "artist": "Artist One", "title": "Opening", "album": "Late Night House Mix", "duration": 180.0, "position": 12.0, "is_playing": true, "art_url": "https://i.ytimg.com/vi/abc123/hqdefault.jpg", "url": "https://www.youtube.com/watch?v=abc123", "seek_revision": 0}
```

## Installation

ytcue needs Python 3.10 or newer. The commands below work on Windows and Linux. Replace
`0.1.0` with the latest version tag shown on [GitHub Releases](https://github.com/tdpeuter/ytcue/releases).

Install the base tools:

```bash
uv tool install "https://github.com/tdpeuter/ytcue/releases/download/v0.1.0/ytcue-0.1.0-py3-none-any.whl"
```

To install `ytcue-live` with its MPRIS or SMTC dependencies:

```bash
uv tool install "ytcue[live] @ https://github.com/tdpeuter/ytcue/releases/download/v0.1.0/ytcue-0.1.0-py3-none-any.whl"
```

For development, clone the repository and install an editable copy:

```bash
uv pip install -e .

# Add MPRIS (Linux) or SMTC (Windows) dependencies for ytcue-live
uv pip install -e ".[live]"
```

`ytcue-live` also needs `mpv` on your `PATH`. For full YouTube support, install [Deno](https://deno.land/). See [YouTube JavaScript runtimes](docs/usage.md#youtube-javascript-runtimes).

## Quick start

```bash
# Local audio files: search YouTube for each file and write a .cue next to it
ytcue track1.mp3 track2.flac

# A URL: print the CUE sheet to stdout, or write it with -o
ytcue -a mix.flac -o mix.cue "https://www.youtube.com/watch?v=abc123"

# A folder, with a prompt for each file
ytcue-batch ./my_mixes/

# A folder tree, with no prompts
ytcue-auto ./music_library/
```

## Tools

| Tool | Purpose |
|---|---|
| `ytcue` | All-in-one: chapters, then description, then comments, to CUE or JSON |
| `ytcue-live` | Live track reporter for `mpv` (MPRIS on Linux, SMTC on Windows, JSONL) |
| `ytcue-batch` | Interactive processing of folders and files |
| `ytcue-auto` | Unattended recursive processing of folders and files |
| `ytcue-parse` | Tracklist text on stdin or from a file to CUE or JSON |
| `ytdesc` | Print a YouTube description |
| `ytcomments` | Print the tracklist comment of a video |
| `ytaudio-query` | Print a YouTube search query built from an audio file's tags |

## Documentation

- [Usage guide](docs/usage.md) covers every command, its options, and pipe examples.
- [Live track reporting](docs/live.md) covers `ytcue-live`, the `mpv` hook, and scrobbler setup.
- [Parsing heuristics](docs/heuristics.md) explains how the parser splits artists and titles.
- [MusicBee compatibility](docs/musicbee.md) lists the CUE format MusicBee requires.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).
