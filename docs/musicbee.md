# MusicBee compatibility

This page lists what a CUE sheet needs for [MusicBee](https://getmusicbee.com/) to load it, and what `ytcue` writes.

## File requirements

| Requirement | Detail |
|---|---|
| Encoding | UTF-8 with BOM (`utf-8-sig`). Without the BOM, MusicBee can read Unicode as ANSI and show garbled text. |
| File name | Same base name as the audio file, such as `mix.flac` and `mix.cue`. |
| Location | Same folder as the audio file. |

`ytcue` writes the BOM whenever it writes the file itself: `-o`, `ytcue` on an audio file, `ytcue-batch`, and `ytcue-auto`. A shell redirect such as `> mix.cue` writes no BOM, so use `-o` for MusicBee.

## FILE line

The `FILE` line names the audio file, with its extension:

```
FILE "mix.flac" WAVE
```

| Audio format | CUE type | Notes |
|---|---|---|
| `.wav`, `.flac`, `.aiff`, `.aif` | `WAVE` | MusicBee treats `WAVE` as a generic lossless container. |
| `.mp3` | `MP3` | MP3 files must use `MP3`. |
| `.ogg`, `.opus`, `.m4a`, `.aac`, `.wma` | `WAVE` | CUE has no type for these. `WAVE` is the safest fallback. |

Without `-a` and without a local audio file, `ytcue` writes `FILE "audio.flac" WAVE`. Pass `-a` to set the real name.

## Track blocks

Each track follows this order:

```
  TRACK 01 AUDIO
    TITLE "Track Name"
    PERFORMER "Artist Name"
    INDEX 01 MM:SS:FF
```

- `TITLE` is required. `ytcue` replaces double quotes inside values with single quotes.
- `PERFORMER` is optional. If you omit it, the track inherits the disc-level `PERFORMER`, which `ytcue` sets to `Various Artists`. `ytcue` leaves it out when the parser finds no artist.
- `INDEX 01` is required. `FF` is a frame count from 00 to 74. `ytcue` always writes `00`. Minutes can pass 99 for long mixes.

## Multiple artists

MusicBee reads `;` as the separator between artists in `PERFORMER`:

```
    PERFORMER "Artist A; Artist B"
```

`ytcue` converts commas in artist names to `;` by default. Change it with `-s`. Featured artists join the same way. See [Featured artists](heuristics.md#featured-artists).

## REM fields

`ytcue` writes `REM GENRE "Mix"` on every sheet and `REM LABEL "Record Label"` on each track when you pass `--include-labels`. It does not write `REM DATE`. MusicBee reads `REM GENRE` and `REM DATE` for library organization.

## Common problems

- A `WAVE` type on an `.mp3` file can stop MusicBee from loading the tracks.
- Without the BOM, non-ASCII characters such as emoji and accented letters appear garbled.
- If the `FILE` name differs from the real audio file name, MusicBee ignores the CUE sheet without an error.
- An unescaped `"` in `TITLE` or `PERFORMER` breaks the CUE parser. `ytcue` avoids this by replacing it.
