"""Unified tracklist resolution from chapters, descriptions, and comments."""

from typing import Any

from ytcue.core.comments import find_tracklist_comment
from ytcue.core.heuristics import split_track_string
from ytcue.core.models import Mix, Track
from ytcue.core.parser import (
    parse_lines_with_labels,
    seconds_to_timestamp,
    timestamp_to_seconds,
)
from ytcue.core.youtube import fetch_video_info

MIN_MIX_TRACKS = 2


def _apply_tracklist_heuristics(
    raw_items: list[tuple[str, float, str, str | None]],
    format_guess: str = "auto",
    extract_feat: bool = False,
) -> list[Track]:
    """Splits raw (timestamp_str, start_seconds, raw_text, label) items into Track models."""
    by_count = 0
    dash_count = 0
    for _, _, raw_text, _ in raw_items:
        if " by " in raw_text.lower():
            by_count += 1
        if " - " in raw_text:
            dash_count += 1

    primary_separator: str | None = None
    if raw_items and by_count > len(raw_items) * 0.6 and dash_count < len(raw_items) * 0.4:
        primary_separator = "by"

    tracks: list[Track] = []
    for timestamp_str, start_seconds, raw_text, label in raw_items:
        artist, title = split_track_string(raw_text, format_guess, extract_feat, primary_separator)
        tracks.append(
            Track(
                start_time_str=timestamp_str,
                artist=artist,
                title=title,
                label=label,
                start_seconds=start_seconds,
            )
        )

    dot_count = sum(1 for t in tracks if t.title.endswith("."))
    if tracks and dot_count > len(tracks) * 0.8:
        for t in tracks:
            if t.title.endswith("."):
                t.title = t.title[:-1].strip()

    return tracks


def populate_track_durations(tracks: list[Track], total_duration: float | None = None) -> None:
    """Computes start_seconds (if missing) and duration_seconds for each track in place."""
    if not tracks:
        return

    for track in tracks:
        if track.start_seconds is None:
            track.start_seconds = timestamp_to_seconds(track.start_time_str)

    for i in range(len(tracks) - 1):
        start = tracks[i].start_seconds
        next_start = tracks[i + 1].start_seconds
        if start is not None and next_start is not None:
            tracks[i].duration_seconds = max(0.0, next_start - start)

    last = tracks[-1]
    if (
        last.duration_seconds is None
        and last.start_seconds is not None
        and total_duration is not None
        and total_duration > last.start_seconds
    ):
        last.duration_seconds = total_duration - last.start_seconds


def build_mix_from_lines(
    lines: list[str],
    format_guess: str = "auto",
    extract_feat: bool = False,
    *,
    title: str | None = None,
    duration_seconds: float | None = None,
    url: str | None = None,
    thumbnail: str | None = None,
    source: str | None = None,
) -> Mix:
    """Parses tracklist text lines into a Mix with computed start times and durations."""
    parsed = parse_lines_with_labels(lines)
    raw_items = [
        (timestamp, timestamp_to_seconds(timestamp), raw_text, label)
        for timestamp, raw_text, label in parsed
    ]
    tracks = _apply_tracklist_heuristics(raw_items, format_guess, extract_feat)
    populate_track_durations(tracks, total_duration=duration_seconds)
    return Mix(
        tracks=tracks,
        title=title,
        duration_seconds=duration_seconds,
        thumbnail=thumbnail,
        url=url,
        source=source,
    )


def _extract_chapter_start(chapter: dict[str, Any]) -> float | None:
    raw_start = chapter.get("start_time")
    if raw_start is None:
        raw_start = chapter.get("time")
    if isinstance(raw_start, bool) or not isinstance(raw_start, (int, float)):
        return None
    start = float(raw_start)
    if start < 0:
        return None
    return start


def _extract_chapter_end(chapter: dict[str, Any]) -> float | None:
    raw_end = chapter.get("end_time")
    if isinstance(raw_end, bool) or not isinstance(raw_end, (int, float)):
        return None
    return float(raw_end)


def build_mix_from_chapters(
    chapters: list[dict[str, Any]],
    format_guess: str = "auto",
    extract_feat: bool = False,
    *,
    title: str | None = None,
    duration_seconds: float | None = None,
    url: str | None = None,
    thumbnail: str | None = None,
) -> Mix:
    """Parses yt-dlp or mpv chapter dicts into a Mix with heuristics and durations."""
    valid_entries: list[tuple[float, float | None, str]] = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            continue
        start = _extract_chapter_start(chapter)
        raw_title = chapter.get("title")
        if start is None or not isinstance(raw_title, str):
            continue
        cleaned_title = raw_title.strip()
        if not cleaned_title:
            continue
        end = _extract_chapter_end(chapter)
        valid_entries.append((start, end, cleaned_title))

    valid_entries.sort(key=lambda item: item[0])

    raw_items: list[tuple[str, float, str, str | None]] = [
        (seconds_to_timestamp(start), start, raw_title, None)
        for start, _, raw_title in valid_entries
    ]
    tracks = _apply_tracklist_heuristics(raw_items, format_guess, extract_feat)

    for track, (start, end, _) in zip(tracks, valid_entries):
        if end is not None and end > start:
            track.duration_seconds = end - start

    populate_track_durations(tracks, total_duration=duration_seconds)

    return Mix(
        tracks=tracks,
        title=title,
        duration_seconds=duration_seconds,
        thumbnail=thumbnail,
        url=url,
        source="chapters",
    )


def resolve_local_tracklist(
    chapters: list[dict[str, Any]] | None,
    description: str | None,
    *,
    title: str | None = None,
    duration_seconds: float | None = None,
    url: str | None = None,
    thumbnail: str | None = None,
    format_guess: str = "auto",
    extract_feat: bool = False,
    include_labels: bool = False,
) -> Mix | None:
    """Resolves a multi-track Mix from already-fetched chapters and description text.

    Picks whichever source yields more tracks. On a tie, prefers description when
    include_labels is True, otherwise prefers chapters for exact float timestamps.
    Returns None if fewer than MIN_MIX_TRACKS tracks are found.
    """
    chapter_mix: Mix | None = None
    if chapters:
        candidate = build_mix_from_chapters(
            chapters,
            format_guess=format_guess,
            extract_feat=extract_feat,
            title=title,
            duration_seconds=duration_seconds,
            url=url,
            thumbnail=thumbnail,
        )
        if candidate.tracks:
            chapter_mix = candidate

    desc_mix: Mix | None = None
    if description:
        candidate = build_mix_from_lines(
            description.splitlines(),
            format_guess=format_guess,
            extract_feat=extract_feat,
            title=title,
            duration_seconds=duration_seconds,
            url=url,
            thumbnail=thumbnail,
            source="description",
        )
        if candidate.tracks:
            desc_mix = candidate

    winner: Mix | None
    if chapter_mix and desc_mix:
        if len(chapter_mix.tracks) > len(desc_mix.tracks):
            winner = chapter_mix
        elif len(desc_mix.tracks) > len(chapter_mix.tracks):
            winner = desc_mix
        else:
            winner = desc_mix if include_labels else chapter_mix
    else:
        winner = chapter_mix or desc_mix

    if winner is None or len(winner.tracks) < MIN_MIX_TRACKS:
        return None
    return winner


def resolve_youtube_tracklist(
    source: str,
    *,
    include_comments: bool = True,
    max_comments: int = 100,
    format_guess: str = "auto",
    extract_feat: bool = False,
    include_labels: bool = False,
) -> Mix | None:
    """Fetches a YouTube video and resolves a multi-track Mix (chapters/description/comments)."""
    info = fetch_video_info(source)
    if not info:
        return None

    title = info.get("title")
    url = info.get("url")
    raw_duration = info.get("duration")
    duration = float(raw_duration) if isinstance(raw_duration, (int, float)) else None
    thumbnail = info.get("thumbnail")

    mix = resolve_local_tracklist(
        info.get("chapters"),
        info.get("description"),
        title=title,
        duration_seconds=duration,
        url=url,
        thumbnail=thumbnail,
        format_guess=format_guess,
        extract_feat=extract_feat,
        include_labels=include_labels,
    )
    if mix is not None:
        return mix

    if not include_comments or not url:
        return None

    comment_info = fetch_video_info(url, get_comments=True, max_comments=max_comments)
    if not comment_info:
        return None

    comments = comment_info.get("comments") or []
    tracklist = find_tracklist_comment(comments, max_comments)
    if not tracklist:
        return None

    comment_mix = build_mix_from_lines(
        tracklist.splitlines(),
        format_guess=format_guess,
        extract_feat=extract_feat,
        title=title,
        duration_seconds=duration,
        url=url,
        thumbnail=thumbnail,
        source="comments",
    )
    if len(comment_mix.tracks) < MIN_MIX_TRACKS:
        return None
    return comment_mix


def track_at_time(tracks: list[Track], position_seconds: float) -> tuple[int, Track] | None:
    """Returns (0-based index, track) for the last track with start_seconds <= position_seconds."""
    if not tracks:
        return None

    active: tuple[int, Track] | None = None
    for idx, track in enumerate(tracks):
        start = (
            track.start_seconds
            if track.start_seconds is not None
            else timestamp_to_seconds(track.start_time_str)
        )
        if start <= position_seconds:
            active = (idx, track)
        else:
            break
    return active


def mix_to_dict(mix: Mix) -> dict[str, Any]:
    """Serializes a Mix to a JSON-compatible dictionary."""
    track_dicts: list[dict[str, Any]] = []
    for index, track in enumerate(mix.tracks, 1):
        start = (
            track.start_seconds
            if track.start_seconds is not None
            else timestamp_to_seconds(track.start_time_str)
        )
        end = start + track.duration_seconds if track.duration_seconds is not None else None
        track_dicts.append(
            {
                "index": index,
                "start_time": track.start_time_str,
                "start": start,
                "end": end,
                "duration": track.duration_seconds,
                "artist": track.artist,
                "title": track.title,
                "label": track.label,
            }
        )

    return {
        "title": mix.title,
        "url": mix.url,
        "duration": mix.duration_seconds,
        "thumbnail": mix.thumbnail,
        "source": mix.source,
        "tracks": track_dicts,
    }
