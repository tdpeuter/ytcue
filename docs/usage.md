# Usage guide

This guide covers every command except `ytcue-live`, which has its own page: [Live track reporting](live.md). For the install steps, see the [README](../README.md#installation).

## Generating CUE sheets

### `ytcue`

`ytcue` takes one or more sources. A source is a YouTube URL, a search query, or the path to a local audio file.

```bash
# One audio file: writes mix.cue next to it
ytcue mix.flac

# Several sources
ytcue mix1.flac mix2.mp3 "https://www.youtube.com/watch?v=abc123"

# A URL with an explicit audio name and output path
ytcue -a mix.flac -o mix.cue "https://www.youtube.com/watch?v=abc123"
```

For each source, `ytcue`:

1. Builds a YouTube search query from the audio file's tags, if the source is a file. An embedded YouTube URL wins. Otherwise the query is `artist - title`, then the title alone, then the file name. Generic artists such as "Various Artists" are skipped.
2. Fetches the video, then picks the tracklist from its chapters or its description, whichever has more tracks. At least 2 tracks are required, except that CUE output also accepts a description with a single timestamp.
3. Falls back to the top comments if neither has a tracklist. Use `--no-comments` to skip this step.
4. Writes the CUE sheet. The mix title is the audio file's title tag for a local file and the video title otherwise.

Where the output goes depends on the source:

- An audio file writes `<name>.cue` next to the file and sets the file's grouping tag to the mix title.
- A URL or query prints to stdout unless you pass `-o`.
- `-a` and `-o` apply to a single source. With several sources, `ytcue` ignores them and warns.
- To save JSON for an audio file, pass `-o`. Without it, `ytcue` uses the `.cue` path.

Progress and warnings go to stderr, so stdout stays clean for redirection. Redirected output has no UTF-8 BOM, which MusicBee needs. Prefer `-o` when you write a CUE sheet. See [MusicBee compatibility](musicbee.md#file-requirements).

### `ytcue-batch`

`ytcue-batch` walks audio files that have no `.cue` file and asks you about each one. It takes files and folders. It does not recurse into subfolders.

```bash
ytcue-batch ./my_mixes/ file1.mp3 file2.m4a
```

For each file it:

1. Prompts for a YouTube URL. Enter searches with the tag-based query, and `s` skips the file.
2. Fetches the description. If it has no timestamps, it offers to try the comments, or lets you paste a tracklist.
3. Shows the track count and the first three parsed tracks, then asks you to confirm.
4. Writes the CUE sheet and the grouping tag. It asks before it overwrites an existing `.cue`, unless you pass `-y`.

`ytcue-batch` reads the description and comments only. It ignores YouTube chapters.

### `ytcue-auto`

`ytcue-auto` does the same job without prompts. It takes files and folders and recurses into folders.

```bash
ytcue-auto ./music_library/ some_other_mix.mp3
```

For each audio file without a `.cue`, it searches YouTube with the tag-based query, checks chapters and description (picking whichever has more tracks), falls back to comments, and writes the CUE sheet and grouping tag. It prints a processing summary with warnings and errors at the end. `-y` overwrites existing `.cue` files.

### `ytcue-parse`

`ytcue-parse` turns tracklist text into a CUE sheet or JSON. It does no network calls. It reads a file argument or stdin and ignores every line that does not start with a timestamp, so you can pipe a raw description.

```bash
# From a file
ytcue-parse description.txt -a mix.flac -o mix.cue

# From stdin
cat tracklist.txt | ytcue-parse -a mix.flac -o mix.cue

# As JSON
ytcue-parse description.txt --json
```

Without `-o` it prints to stdout. Run interactively with no file and no pipe, it prints the help text and exits with status 1. The parser rules are in [Parsing heuristics](heuristics.md).

## Fetching text

These tools print to stdout so they pipe into `ytcue-parse`. Messages go to stderr.

### `ytdesc`

Prints a video's description. The argument is a URL or a search query. The tool exits with status 1 when the video has no description.

```bash
ytdesc "https://www.youtube.com/watch?v=abc123"
```

### `ytcomments`

Scans the top-sorted comments, prints the one with the most timestamps, and exits with status 1 if that comment has fewer than 3. It scans 100 comments by default. `--max <n>` changes the limit. On Unix, the comment fetch times out after 30 seconds.

```bash
ytcomments --max 200 "https://www.youtube.com/watch?v=abc123"
```

### `ytaudio-query`

Prints the search query `ytcue` would build from an audio file's tags. See the order in the [`ytcue`](#ytcue) steps.

```bash
ytaudio-query mix.flac
# DJ Shadow - Essential Mix 2016
```

## Pipe examples

```bash
# Description to CUE
ytdesc "https://www.youtube.com/watch?v=abc123" | ytcue-parse -a mix.flac -o mix.cue

# Comments to CUE
ytcomments "https://www.youtube.com/watch?v=abc123" | ytcue-parse -a mix.flac -o mix.cue

# Audio tags to search to description to CUE
ytdesc "$(ytaudio-query mix.flac)" | ytcue-parse -a mix.flac -o mix.cue
```

## Options

`-f`, `-s`, `--extract-feat`, `--include-labels`, `--max-comments`, and `-y` mean the same thing in every tool that accepts them.

| Option | Tools | Default | Effect |
|---|---|---|---|
| `-a, --audio <name>` | `ytcue`, `ytcue-parse` | none | Audio file name for the CUE `FILE` line. Without it, `ytcue-parse` and URL runs of `ytcue` write `audio.flac`. |
| `-o, --output <path>` | `ytcue`, `ytcue-parse` | stdout | Write to a file, with a UTF-8 BOM for CUE sheets. |
| `-f, --format <mode>` | `ytcue`, `ytcue-parse`, `ytcue-batch`, `ytcue-auto`, `ytcue-live` | `auto` | `auto`, `artist-title`, or `title-artist`. |
| `-s, --separator <text>` | `ytcue`, `ytcue-parse`, `ytcue-batch`, `ytcue-auto` | `; ` | Separator for `PERFORMER` when a track has several artists. Commas in artist names become this separator. |
| `--extract-feat` | all of the above | off | Move `(feat. ...)` credits into the artist field. |
| `--include-labels` | `ytcue`, `ytcue-parse`, `ytcue-batch`, `ytcue-auto` | off | Write record labels as `REM LABEL` lines. |
| `--json` | `ytcue`, `ytcue-parse` | off | Output the tracklist as JSON instead of a CUE sheet. |
| `--no-comments` | `ytcue`, `ytcue-live` | off | Skip the comment fallback. |
| `--max-comments <n>` | `ytcue`, `ytcue-auto`, `ytcue-live` | 100 | Comments to scan during the fallback. |
| `-y, --yes` | `ytcue`, `ytcue-parse`, `ytcue-batch`, `ytcue-auto` | off | Overwrite existing output without asking. |

`--include-labels` reads the label from the line after each timestamped track. See [Label extraction](heuristics.md#label-extraction).

## YouTube JavaScript runtimes

`yt-dlp` needs a JavaScript runtime to extract some YouTube metadata. If descriptions come back empty or you see warnings about a missing runtime, install [Deno](https://deno.land/):

- Windows: `winget install --id=DenoLand.Deno`
- Linux: `curl -fsSL https://deno.land/install.sh | sh`

The tools hide the "No supported JavaScript runtime" warning.
