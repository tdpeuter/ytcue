import re

# Common separators between timestamp and track info
TIMESTAMP_SEPARATORS = r"[\-\–\—\―\:\|\s]+"

# Matches HH:MM:SS, MM:SS, HH.MM.SS, MM.SS at the beginning of the line
# Now also handles an optional track number prefix (e.g., "1. 00:00")
# to avoid mistaking track numbers for hours.
TIMESTAMP_PATTERN = re.compile(
    r"^"
    r"(?:\d+[\.\-\s]+)?"  # Optional track number prefix (e.g., "1. ", "01 - ")
    r"\[?"
    r"(?:(\d{1,2}):)?"  # HH: (Must be followed by :)
    r"\s*(\d{1,2})[:.]\s*(\d{2})"  # MM:SS or MM.SS
    r"\]?"
    r"(?:" + TIMESTAMP_SEPARATORS + ")?"  # Optional separator
    r"(.*)$"  # Remaining text
)


def parse_lines(lines: list[str]) -> list[tuple[str, str]]:
    """
    Parses a list of text lines, extracting the timestamp and the remaining text.
    Returns a list of tuples: (timestamp_string, remaining_raw_text).
    """
    return [(timestamp, raw_text) for timestamp, raw_text, _ in parse_lines_with_labels(lines)]


def parse_lines_with_labels(lines: list[str]) -> list[tuple[str, str, str | None]]:
    """
    Parses a list of text lines, extracting timestamp, track text, and an optional
    label/publisher from the line immediately following a timestamped track.
    Returns a list of tuples: (timestamp_string, remaining_raw_text, label_or_none).
    """
    parsed = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1

        if not line:
            continue

        match = TIMESTAMP_PATTERN.search(line)
        if match:
            hours, minutes, seconds, raw_text = match.groups()

            if hours:
                timestamp = f"{int(hours):02d}:{int(minutes):02d}:{int(seconds):02d}"
            else:
                timestamp = f"{int(minutes):02d}:{int(seconds):02d}"

            raw_text = raw_text.strip()
            label = None

            if not raw_text:
                # Some tracklists put the timestamp on its own line before the track text
                while i < len(lines):
                    next_line = lines[i].strip()
                    if not next_line:
                        i += 1
                        continue
                    if not TIMESTAMP_PATTERN.search(next_line):
                        raw_text = next_line
                        i += 1
                    break
            else:
                # Peek at the next non-empty line to see if it's a label (non-timestamped text)
                while i < len(lines):
                    next_line = lines[i].strip()
                    if not next_line:
                        i += 1
                        continue
                    # If the next non-empty line is NOT a timestamp, it's a label
                    if not TIMESTAMP_PATTERN.search(next_line):
                        label = next_line
                        i += 1
                    break

            parsed.append((timestamp, raw_text, label))

    return parsed


def timestamp_to_seconds(timestamp: str) -> float:
    """Converts a timestamp string (MM:SS or HH:MM:SS, with optional decimals) to seconds."""
    parts = timestamp.strip().split(":")
    if len(parts) == 3:
        hours, minutes, seconds = int(parts[0]), int(parts[1]), float(parts[2])
        return hours * 3600 + minutes * 60 + seconds
    if len(parts) == 2:
        minutes, seconds = int(parts[0]), float(parts[1])
        return minutes * 60 + seconds
    raise ValueError(f"Invalid timestamp format: {timestamp!r}")


def seconds_to_timestamp(seconds: float) -> str:
    """Formats seconds as MM:SS (< 1 hour) or HH:MM:SS (>= 1 hour), clamping negatives to 0."""
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
