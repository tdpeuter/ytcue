"""Tests for unified tracklist resolution, durations, and JSON serialization."""

import io
import json
import sys
from unittest.mock import patch

import pytest

from ytcue.cli.parser import main as parser_main
from ytcue.core.models import Mix, Track
from ytcue.core.parser import seconds_to_timestamp, timestamp_to_seconds
from ytcue.core.tracklist import (
    build_mix_from_chapters,
    build_mix_from_lines,
    mix_to_dict,
    populate_track_durations,
    resolve_local_tracklist,
    resolve_youtube_tracklist,
    track_at_time,
)


def test_timestamp_to_seconds():
    assert timestamp_to_seconds("00:00") == 0.0
    assert timestamp_to_seconds("03:45") == 225.0
    assert timestamp_to_seconds("01:02:03") == 3723.0
    assert timestamp_to_seconds("01:02:03.5") == 3723.5
    with pytest.raises(ValueError):
        timestamp_to_seconds("invalid")


def test_seconds_to_timestamp():
    assert seconds_to_timestamp(-5.0) == "00:00"
    assert seconds_to_timestamp(0.0) == "00:00"
    assert seconds_to_timestamp(185.9) == "03:05"
    assert seconds_to_timestamp(3661.0) == "01:01:01"


def test_build_mix_from_chapters_ytdlp_and_mpv():
    ytdlp_chapters = [
        {"start_time": 120.5, "end_time": 300.0, "title": "Artist B - Track Two"},
        {"start_time": 0.0, "end_time": 120.5, "title": "Artist A - Track One"},
        {"start_time": -1, "title": "Invalid Negative"},
        {"start_time": 400, "title": "   "},
        {"title": "Missing Time"},
        {"start_time": True, "title": "Boolean Time"},
        "not-a-dict",
    ]
    mix = build_mix_from_chapters(ytdlp_chapters, title="Demo Mix", duration_seconds=300.0)
    assert mix.source == "chapters"
    assert len(mix.tracks) == 2
    assert mix.tracks[0].artist == "Artist A"
    assert mix.tracks[0].title == "Track One"
    assert mix.tracks[0].start_seconds == 0.0
    assert mix.tracks[0].duration_seconds == 120.5
    assert mix.tracks[1].start_time_str == "02:00"
    assert mix.tracks[1].duration_seconds == 179.5

    mpv_chapters = [
        {"time": 0.0, "title": "Song 1 by Band 1"},
        {"time": 210.0, "title": "Song 2 by Band 2"},
    ]
    mpv_mix = build_mix_from_chapters(mpv_chapters, duration_seconds=450.0)
    assert len(mpv_mix.tracks) == 2
    assert mpv_mix.tracks[0].artist == "Band 1"
    assert mpv_mix.tracks[0].title == "Song 1"
    assert mpv_mix.tracks[0].duration_seconds == 210.0
    assert mpv_mix.tracks[1].duration_seconds == 240.0


def test_populate_track_durations_fills_gaps():
    tracks = [
        Track(start_time_str="00:00", artist="A", title="One"),
        Track(start_time_str="02:30", artist="B", title="Two"),
        Track(start_time_str="05:00", artist="C", title="Three"),
    ]
    populate_track_durations(tracks, total_duration=480.0)
    assert [t.start_seconds for t in tracks] == [0.0, 150.0, 300.0]
    assert [t.duration_seconds for t in tracks] == [150.0, 150.0, 180.0]


def test_resolve_local_tracklist_prefers_more_tracks_and_tiebreaks():
    coarse_chapters = [
        {"start_time": 0.0, "title": "Part 1"},
        {"start_time": 1800.0, "title": "Part 2"},
    ]
    rich_description = "\n".join(
        [
            "00:00 Artist A - Track 1",
            "03:00 Artist B - Track 2",
            "06:00 Artist C - Track 3",
        ]
    )
    mix = resolve_local_tracklist(coarse_chapters, rich_description, duration_seconds=540.0)
    assert mix is not None
    assert mix.source == "description"
    assert len(mix.tracks) == 3

    equal_chapters = [
        {"start_time": 0.5, "title": "Artist A - Track 1"},
        {"start_time": 180.5, "title": "Artist B - Track 2"},
    ]
    equal_desc = "00:00 Artist A - Track 1\nLabel One\n03:00 Artist B - Track 2\nLabel Two"
    tie_default = resolve_local_tracklist(equal_chapters, equal_desc)
    assert tie_default is not None
    assert tie_default.source == "chapters"
    assert tie_default.tracks[0].start_seconds == 0.5

    tie_labels = resolve_local_tracklist(equal_chapters, equal_desc, include_labels=True)
    assert tie_labels is not None
    assert tie_labels.source == "description"
    assert tie_labels.tracks[0].label == "Label One"


def test_resolve_local_tracklist_rejects_single_track():
    single_chapter = [{"start_time": 0.0, "title": "Only Track"}]
    single_desc = "00:00 Artist - Only Track"
    assert resolve_local_tracklist(single_chapter, single_desc) is None
    assert resolve_local_tracklist([], "") is None


def test_resolve_youtube_tracklist_comment_fallback():
    base_info = {
        "title": "Deep House Mix",
        "url": "https://www.youtube.com/watch?v=abc123",
        "description": "No tracklist here.",
        "chapters": [],
        "duration": 600,
        "thumbnail": "https://i.ytimg.com/vi/abc123/hqdefault.jpg",
        "comments": [],
    }
    comment_info = {
        **base_info,
        "comments": [
            {"text": "Nice set!"},
            {"text": "00:00 DJ A - One\n03:00 DJ B - Two\n06:00 DJ C - Three"},
        ],
    }
    with patch(
        "ytcue.core.tracklist.fetch_video_info",
        side_effect=[base_info, comment_info],
    ):
        mix = resolve_youtube_tracklist("https://www.youtube.com/watch?v=abc123")
    assert mix is not None
    assert mix.source == "comments"
    assert len(mix.tracks) == 3
    assert mix.tracks[2].duration_seconds == 240.0


def test_track_at_time_boundaries_and_seeking():
    mix = build_mix_from_lines(
        [
            "00:30 Artist A - One",
            "03:00 Artist B - Two",
            "06:00 Artist C - Three",
        ],
        duration_seconds=540.0,
    )
    assert track_at_time([], 10.0) is None
    assert track_at_time(mix.tracks, 10.0) is None
    assert track_at_time(mix.tracks, 30.0) == (0, mix.tracks[0])
    assert track_at_time(mix.tracks, 179.9) == (0, mix.tracks[0])
    assert track_at_time(mix.tracks, 180.0) == (1, mix.tracks[1])
    assert track_at_time(mix.tracks, 500.0) == (2, mix.tracks[2])
    # Seeking back
    assert track_at_time(mix.tracks, 45.0) == (0, mix.tracks[0])


def test_mix_to_dict():
    mix = Mix(
        tracks=[
            Track(
                start_time_str="00:00",
                artist="Artist A",
                title="Track One",
                label="Label X",
                start_seconds=0.0,
                duration_seconds=180.0,
            )
        ],
        title="Sample Mix",
        duration_seconds=180.0,
        thumbnail="https://example.com/thumb.jpg",
        url="https://www.youtube.com/watch?v=xyz",
        source="chapters",
    )
    data = mix_to_dict(mix)
    assert data == {
        "title": "Sample Mix",
        "url": "https://www.youtube.com/watch?v=xyz",
        "duration": 180.0,
        "thumbnail": "https://example.com/thumb.jpg",
        "source": "chapters",
        "tracks": [
            {
                "index": 1,
                "start_time": "00:00",
                "start": 0.0,
                "end": 180.0,
                "duration": 180.0,
                "artist": "Artist A",
                "title": "Track One",
                "label": "Label X",
            }
        ],
    }


def test_ytcue_parse_json_output(monkeypatch, capsys):
    fake_stdin = io.StringIO("00:00 Artist A - Song One\n03:00 Artist B - Song Two\n")
    monkeypatch.setattr(sys, "stdin", fake_stdin)
    monkeypatch.setattr(sys, "argv", ["ytcue-parse", "--json"])
    parser_main()
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["source"] == "stdin"
    assert len(payload["tracks"]) == 2
    assert payload["tracks"][0]["artist"] == "Artist A"
    assert payload["tracks"][0]["duration"] == 180.0
    assert payload["tracks"][1]["start"] == 180.0
