# Live track reporting for mpv

`ytcue-live` reports individual track metadata while `mpv` streams a YouTube mix as one continuous file. It does not split streams or write `.cue` files. For offline CUE sheets, see the [usage guide](usage.md).

On Linux it publishes an MPRIS player on D-Bus (`org.mpris.MediaPlayer2.ytcue.instance<pid>`, identity `ytcue`). On Windows it publishes to System Media Transport Controls (SMTC). With `--sink jsonl` it prints newline-delimited JSON events to stdout instead.

## How it works

1. `ytcue-live` attaches to `mpv` over JSON IPC: a Unix socket on Linux, a named pipe on Windows.
2. It reads `chapter-list` and `metadata.ytdl_description` from `mpv` and uses whichever has more tracks. This makes no extra request to YouTube.
3. If neither has at least 2 tracks, it fetches the top comments in the background without pausing playback.
4. Once it resolves a mix, it writes the tracks back into `mpv`'s `chapter-list`, shows a 3-second OSD message such as `ytcue: 12 tracks (chapters)`, and sends artist, title, album, duration, artwork, and track-relative position to the reporter.
5. For local files, single-track videos, and idle state, the reporter stays unregistered or disabled.

Each track reports its own duration. Scrobblers therefore apply the 50% or 4-minute threshold to the track, not to the whole mix.

## Install

The command works on Windows and Linux. Replace `0.1.0` with the latest version tag on
[GitHub Releases](https://github.com/tdpeuter/ytcue/releases):

```bash
uv tool install "ytcue[live] @ https://github.com/tdpeuter/ytcue/releases/download/v0.1.0/ytcue-0.1.0-py3-none-any.whl"
```

For local development, clone the repository and install the live dependencies in editable mode:

```bash
uv pip install -e ".[live]"
```

On Linux this installs `dbus-fast`. On Windows it installs the WinRT `Windows.Media` packages. `--sink jsonl` needs no extra packages.

To start `ytcue-live` automatically when `mpv` opens a YouTube URL, install the Lua hook:

```bash
ytcue-live install-mpv
```

This copies `ytcue.lua` to:

- Linux: `$XDG_CONFIG_HOME/mpv/scripts/ytcue.lua`, or `~/.config/mpv/scripts/ytcue.lua`
- Windows: `%APPDATA%\mpv\scripts\ytcue.lua`

Pass `--dir <path>` to use another scripts folder. Remove the hook with `ytcue-live install-mpv --uninstall`, plus the same `--dir` if you used one.

## Usage

With the hook installed, open a YouTube URL in `mpv`:

```bash
mpv "https://www.youtube.com/watch?v=abc123"
```

Without the hook, launch `mpv` through `ytcue-live`. It starts `mpv` with an IPC server and terminates `mpv` when `ytcue-live` ends. Flags after `--` go to `mpv`:

```bash
ytcue-live "https://www.youtube.com/watch?v=abc123" -- --no-video
```

To attach to a running `mpv` that was started with `--input-ipc-server`, pass `--ipc`. A URL and `--ipc` are mutually exclusive.

```bash
ytcue-live --ipc /tmp/mpv.sock --sink jsonl
```

| Option | Default | Effect |
|---|---|---|
| `--ipc <path>` | none | Attach to an existing `mpv` socket or named pipe. |
| `--sink <name>` | `auto` | `auto`, `mpris`, `smtc`, or `jsonl`. `auto` picks `mpris` on Linux and `smtc` on Windows. |
| `-f, --format <mode>` | `auto` | `auto`, `artist-title`, or `title-artist`. |
| `--extract-feat` | off | Move `(feat. ...)` credits into the artist field. |
| `--no-comments` | off | Skip the comment fallback. |
| `--max-comments <n>` | 100 | Comments to scan during the fallback. |
| `--no-osd` | off | Hide the OSD message when a mix loads. |
| `-v, --verbose` | off | Show informational resolution diagnostics on stderr. |
| `-q, --quiet` | off | Suppress diagnostic messages on stderr. |

Diagnostics (warnings by default, plus info with `-v`) go to stderr so stdout stays clean for `--sink jsonl`.

### JSONL events

`--sink jsonl` emits one JSON object per line:

- `track_changed` when the active track changes. It carries the fields shown in the [README](../README.md#report-individual-tracks-while-streaming-a-mix-in-mpv).
- `state_changed` on play, pause, or seek. It carries the same fields.
- `cleared` when playback stops being a tracked mix, such as a new file, idle state, or a video with no tracklist. It carries only `event`.

## Lua hook configuration

The hook starts `ytcue-live` for `youtube.com/watch`, `youtube.com/live/`, and `youtu.be` URLs only. It reuses `mpv`'s `input-ipc-server` if you set one. Otherwise it creates `ytcue-mpv-<pid>` in `$TMPDIR` (or `/tmp`) on Linux, and the pipe `\\.\pipe\ytcue-mpv-<pid>` on Windows.

To override the defaults, create `script-opts/ytcue.conf` in your `mpv` config directory:

```ini
executable=ytcue-live
sink=auto
comments=yes
format=auto
extract_feat=no
```

The hook does not expose `--max-comments` or `--no-osd`.

## Scrobbler setup

### Linux

Run an MPRIS scrobbler such as Pano Scrobbler, `rescrobbled`, or `mpris-scrobbler`. When a mix starts, `ytcue-live` claims `org.mpris.MediaPlayer2.ytcue.instance<pid>`.

If you also run `mpv-mpris`, your scrobbler sees two players for one stream and can scrobble the whole mix as one song. Ignore `mpv` in the scrobbler and keep `ytcue`. In `rescrobbled`, whitelist `ytcue` or ignore `mpv`. In Pano Scrobbler, disable `mpv` in the app list.

Media keys sent to the `ytcue` player control `mpv` directly. They are `Play`, `Pause`, `Next`, `Previous`, `Seek`, and `SetPosition`. `Next` jumps to the next track. `Previous` restarts the current track if it has played more than 3 seconds, and otherwise jumps to the previous track.

### Windows

`ytcue-live` publishes through a headless WinRT `MediaPlayer` and `SystemMediaTransportControls`. It does not touch audio output. It enables SMTC while a mix plays and disables it on single tracks, local files, and exit.

Live Windows testing against Pano Scrobbler is still pending. Check these items on Windows:

1. Run `mpv <mix-url>` and confirm `ytcue-live.exe` connects over `\\.\pipe\ytcue-mpv-<pid>`. If you launch `ytcue-live <mix-url>` instead, the pipe is `\\.\pipe\ytcue-live-<pid>`.
2. Confirm the Windows media overlay shows the current track title, artist, album (the mix title), thumbnail, and per-track duration.
3. Confirm Pano Scrobbler detects the track change when playback crosses a chapter boundary and when you skip with `Next` or `Previous`.
4. Confirm Pano Scrobbler scrobbles a track shorter than 4 minutes once half of its duration has played.
5. Confirm that opening a local file or a single-track YouTube video disables the SMTC card.
