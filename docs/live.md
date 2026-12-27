# Live track reporting for mpv

`ytcue-live` reports individual track metadata while `mpv` streams a YouTube mix as one continuous file. It does not split streams or write `.cue` files.

On Linux it publishes an MPRIS player on D-Bus (`org.mpris.MediaPlayer2.ytcue.instance<pid>`). On Windows it publishes to System Media Transport Controls (SMTC). For scripting or debugging, `--sink jsonl` prints newline-delimited JSON events to stdout.

## How it works

1. `ytcue-live` attaches to `mpv` over JSON IPC (a Unix socket on Linux, an overlapped named pipe on Windows).
2. It reads `chapter-list` and `metadata.ytdl_description` directly from `mpv` and picks whichever source yields more tracks. That path makes zero extra requests to YouTube.
3. If neither source has at least two tracks, it fetches top-sorted comments in the background without pausing playback.
4. Once it resolves a mix, it writes the parsed tracks back into `mpv`'s `chapter-list` and pushes per-track artist, title, album, duration, artwork, and track-relative position to the active reporter.
5. For non-YouTube files, single-track videos, and idle state, the reporter stays unregistered or disabled.

Because each track reports its own duration, scrobblers apply the 50% or 4-minute threshold to the track instead of the full mix length.

## Install

Install the live extra for your platform:

```bash
uv pip install -e ".[live]"
```

On Linux this installs `dbus-fast`. On Windows it installs the WinRT `Windows.Media` packages. `--sink jsonl` needs no extra dependencies.

Install the `mpv` Lua hook so `mpv <youtube-url>` starts `ytcue-live` automatically:

```bash
ytcue-live install-mpv
```

That copies `ytcue.lua` to:

- Linux: `$XDG_CONFIG_HOME/mpv/scripts/ytcue.lua` (or `~/.config/mpv/scripts/ytcue.lua`)
- Windows: `%APPDATA%\mpv\scripts\ytcue.lua`

To remove it, run `ytcue-live install-mpv --uninstall`. Pass `--dir <path>` to target a different scripts folder.

## Usage

Automatic mode works after running `install-mpv`:

```bash
mpv "https://www.youtube.com/watch?v=..."
```

You can also launch `mpv` through `ytcue-live` without installing the Lua script. Pass extra `mpv` flags after `--`:

```bash
ytcue-live "https://www.youtube.com/watch?v=..." -- --no-video
```

Attach directly to an already running `mpv` instance that has `--input-ipc-server` set:

```bash
ytcue-live --ipc /tmp/mpv.sock --sink jsonl
```

Options:

| Flag | Purpose |
|---|---|
| `--ipc <path>` | Attach to an existing `mpv` JSON IPC socket or named pipe |
| `--sink <name>` | `auto` (default), `mpris`, `smtc`, or `jsonl` |
| `-f, --format <mode>` | `auto`, `artist-title`, or `title-artist` |
| `--extract-feat` | Move `(feat. ...)` credits into the artist field |
| `--no-comments` | Skip background comment fallback |
| `--max-comments <n>` | Limit top-sorted comments scanned during fallback (default 100) |
| `--no-osd` | Suppress the brief `mpv` OSD message when a mix loads |

## Lua hook configuration

Create `script-opts/ytcue.conf` inside your `mpv` config directory to override defaults:

```ini
executable=ytcue-live
sink=auto
comments=yes
format=auto
extract_feat=no
```

## Scrobbler setup

### Linux (Pano Scrobbler, rescrobbled, mpris-scrobbler)

Install and run your MPRIS scrobbler. When a mix starts, `ytcue-live` claims `org.mpris.MediaPlayer2.ytcue.instance<pid>` with Identity `ytcue`.

If you also run `mpv-mpris`, disable raw `mpv` in your scrobbler when you want to avoid duplicate scrobbles during mixes. For example, in `rescrobbled` whitelist `ytcue` or ignore `mpv`; in Pano Scrobbler disable `mpv` in the app list if you only want mix tracks from `ytcue`, or keep both disabled only when a mix plays.

Media keys (`Play`, `Pause`, `Next`, `Previous`, `Seek`, `SetPosition`) sent to the `ytcue` MPRIS player control `mpv` directly. `Next` jumps to the next track in the mix. `Previous` restarts the current track after 3 seconds, or jumps to the previous track before that.

### Windows (Pano Scrobbler and SMTC)

`ytcue-live` publishes through a headless WinRT `MediaPlayer` and `SystemMediaTransportControls`. It does not touch audio output. It enables SMTC while a mix plays and disables it again on single tracks, local files, or exit.

Live Windows smoke testing against Pano Scrobbler is still pending. When testing on Windows, verify these items:

1. Run `mpv <mix-url>` (or `ytcue-live <mix-url>`) and confirm `ytcue-live.exe` connects over `\\.\pipe\ytcue-mpv-<pid>`.
2. Confirm the Windows media overlay displays the current track title, artist, album (mix title), thumbnail, and per-track duration.
3. Confirm Pano Scrobbler detects the track change when crossing a chapter boundary and when skipping with `Next` or `Previous`.
4. Confirm Pano Scrobbler scrobbles a track shorter than 4 minutes once half of its duration plays.
5. Confirm opening a local file or a single-track YouTube video disables the SMTC card.
