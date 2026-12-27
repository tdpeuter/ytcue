# Parsing heuristics

YouTube descriptions have no standard format, so `ytcue` splits each tracklist line into artist and title with a set of rules. This page lists them. The code lives in three files:

- `src/ytcue/core/parser.py` finds timestamps and labels.
- `src/ytcue/core/tracklist.py` applies list-wide rules.
- `src/ytcue/core/heuristics.py` splits single lines and extracts featured artists.

YouTube chapter titles skip timestamp parsing and go through the same splitting rules as description lines.

## Timestamps

A line is a track only if it starts with a timestamp. The parser ignores every other line.

| Form | Example |
|---|---|
| `MM:SS` or `H:MM:SS` | `03:15`, `1:02:30` |
| `MM.SS` | `03.15` |
| Bracketed | `[03:15]`, `[1:02:30]` |
| Track number prefix | `1. 03:15`, `01 - 03:15` |

The hour field needs a colon, so dots work for `MM.SS` only. The track number prefix keeps `1. 00:00` from reading as an hour.

Between the timestamp and the track text, the parser skips any run of hyphens, en dashes, em dashes, horizontal bars, colons, pipes, and spaces:

```
00:00 | ASC - Vapour Trail
06:48 - Eusebeia - More Than Lucky
1:00:14 – Pixl - Empath
```

None of these separators reach the splitting rules.

## Label extraction

Some descriptions put the record label on the line after each track:

```
00:00 | ASC - Vapour Trail
Over/Shadow

06:48 | Eusebeia - More Than Lucky
Modern Conveniences
```

`parse_lines_with_labels` checks the next non-empty line after each track. If that line has no timestamp, it becomes the track's `label`. `--include-labels` writes it to the CUE sheet as a `REM LABEL` line.

## Tracklist-wide rules

Before splitting lines, `ytcue` looks at the whole list.

- If more than 60% of the lines contain ` by ` and fewer than 40% contain ` - `, the list uses `by` as its separator.
- Otherwise each line uses the dash rules below.
- After splitting, if more than 80% of the titles end with a period, the parser strips the trailing period from all of them.

## Splitting a line

### Format flag

`-f artist-title` takes the text before the first dash as the artist. `-f title-artist` takes it as the title. Both skip the scoring below. With `-f auto`, the default, the parser scores each line. A line with no separator becomes a title with no artist.

### Dash separator

The separator is a hyphen, en dash, em dash, or horizontal bar with a space on each side. The text before the first separator is the left part, and the rest is the right part.

With `-f auto`, the parser scores whether the left part is the title:

| Signal | Score |
|---|---|
| Left part contains `remix`, `edit`, `mix`, or `dub` | +2 |
| Left part contains a quote (`"`, `'`, or `’`) | +1 |
| Left part contains both `(` and `)` | +1 |
| Right part contains `remix`, `edit`, `mix`, or `dub` | -2 |
| Right part contains both `(` and `)` | -1 |

A score above 0 makes the left part the title. Otherwise the left part is the artist.

### "by" separator

When the list uses `by`, each line splits on every ` by `. The first part is the title and the rest is the artist. A line with no `by` falls back to the dash rules.

A line with no dash can still split on `by`, as in `Song by Artist`. The word is common in titles, so `_find_by_split` tests the occurrences from last to first and skips any match that looks like part of a title:

1. The match sits inside parentheses, brackets, or quotes.
2. The text after it is a pronoun: `me`, `you`, `him`, `her`, `it`, `us`, or `them`.
3. The text after it starts with `the`, `a`, or `an` followed by a lowercase word, as in `Down by the river`. `Song by The Beatles` still splits.
4. The text before it ends with `stand`, `down`, `close`, `surrounded`, `passed`, `pass`, `fly`, `go`, or `went`, as in `Stand by Me`.

The first match that passes all four checks splits the line. If none does, the line keeps no artist.

### Mixed and remix tags

DJ sets from YouTube Music often end track names with `(Mixed)` or `[Mixed]`. These tags skew the dash scoring and clutter `PERFORMER`.

- Before any splitting, `ytcue` removes every `(Mixed)` and `[Mixed]`, case-insensitive.
- After splitting, it removes `(Remix)`, `[Remix]`, and a trailing ` Remix` from the artist.
- It appends all removed tags to the end of the title.

## Featured artists

With `--extract-feat`, `ytcue` searches both the title and the artist for these patterns:

- `(feat. XYZ)` and `[feat. XYZ]`
- `(ft. XYZ)` and `[ft. XYZ]`
- `(featuring XYZ)` and `[featuring XYZ]`
- `feat XYZ`, `ft XYZ`, and `featuring XYZ` at the end of the string, up to the next hyphen
- `(with XYZ)`, `[with XYZ]`, `(w/ XYZ)`, and `[w/ XYZ]`
- `(prod. XYZ)` and `[prod. XYZ]`, which covers producer credits

`ytcue` removes each match from where it was found and appends the name to the artist, skipping names the artist already contains. The separator is `;`, so `Main Artist (feat. XYZ)` becomes `Main Artist; XYZ`. The `-s` option changes the separator in the CUE sheet.
