import argparse
import json
import sys
from pathlib import Path

from ytcue.core.cue import generate_cue_sheet
from ytcue.core.models import Mix
from ytcue.core.tracklist import build_mix_from_lines, mix_to_dict


def process_input(lines: list[str], format_guess: str, extract_feat: bool) -> Mix:
    return build_mix_from_lines(lines, format_guess=format_guess, extract_feat=extract_feat)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Convert YouTube descriptions with timestamps into MusicBee-compatible CUE sheets."
        ),
        epilog=(
            "Use DOTADIW workflow: yt-dlp to download the audio and description, "
            "then pipe the description into ytcue."
        ),
    )

    parser.add_argument(
        "input",
        nargs="?",
        type=argparse.FileType("r", encoding="utf-8"),
        default=sys.stdin,
        help="Input text file containing the YouTube description. If omitted, reads from stdin.",
    )

    parser.add_argument(
        "-a",
        "--audio",
        type=str,
        help="Name of the audio file to reference in the CUE sheet (e.g. 'mix.flac').",
    )

    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output CUE file path. Prints to stdout if omitted.",
    )

    parser.add_argument(
        "-f",
        "--format",
        choices=["auto", "artist-title", "title-artist"],
        default="auto",
        help=(
            "Heuristic format for the tracklist. Default is 'auto'. "
            "Use 'artist-title' or 'title-artist' to force."
        ),
    )

    parser.add_argument(
        "-s",
        "--separator",
        type=str,
        default="; ",
        help="Artist separator for CUE PERFORMER. Default '; ' (MusicBee compatible).",
    )

    parser.add_argument(
        "--extract-feat",
        action="store_true",
        help="Enable attempting to extract (feat.) artists into the performer field.",
    )

    parser.add_argument(
        "--include-labels",
        action="store_true",
        help=(
            "Include record label info as REM LABEL comments (parsed from lines "
            "following each track)."
        ),
    )

    parser.add_argument(
        "--json",
        action="store_true",
        help="Output the parsed tracklist as JSON instead of a CUE sheet.",
    )

    parser.add_argument(
        "-y", "--yes", action="store_true", help="Overwrite output file without asking."
    )

    args = parser.parse_args()

    # Read lines
    if args.input.isatty():
        # Running interactively without piping
        parser.print_help()
        sys.exit(1)

    try:
        lines = args.input.readlines()
    except UnicodeDecodeError:
        print(
            "Error: Could not decode input. Ensure the file is UTF-8 encoded.",
            file=sys.stderr,
        )
        sys.exit(1)

    if not lines:
        print("No input provided.", file=sys.stderr)
        sys.exit(1)

    # Process models
    mix = process_input(lines, args.format, args.extract_feat)
    mix.source = "stdin" if args.input is sys.stdin else "file"

    if args.audio:
        mix.audio_file = Path(args.audio)

    # Generate output
    if args.json:
        output_content = json.dumps(mix_to_dict(mix), indent=2, ensure_ascii=False) + "\n"
        output_encoding = "utf-8"
        label = "JSON tracklist"
    else:
        output_content = generate_cue_sheet(mix, args.separator, include_labels=args.include_labels)
        output_encoding = "utf-8-sig"
        label = "CUE sheet"

    # Output handling
    if args.output:
        if args.output.exists() and not args.yes:
            answer = input(f"File {args.output} already exists. Overwrite? [y/N]: ")
            if answer.lower() not in ["y", "yes"]:
                print("Aborted.", file=sys.stderr)
                sys.exit(0)

        args.output.write_text(output_content, encoding=output_encoding)
        print(f"Successfully wrote {label} to {args.output}", file=sys.stderr)
    else:
        # Print to stdout
        # stdout handles its own encoding, but we should probably encode to utf-8 if piping?
        # sys.stdout.write normally takes a string and encodes to sys.stdout.encoding.
        # But if we want emojis to work in bash stdout on Windows, it might be tricky.
        # Python 3 handles this decently.
        sys.stdout.write(output_content)


if __name__ == "__main__":
    main()
