import io
from pathlib import Path
from unittest.mock import patch

from ytcue.cli.ytcue.auto import process_single_file
from ytcue.core.diagnostics import (
    Diagnostic,
    ProcessingResult,
    Severity,
    diagnose_mix,
    emit_diagnostic,
    format_summary,
)
from ytcue.core.models import Mix, Track


def test_processing_result_initialization():
    result = ProcessingResult(file_path=Path("test.mp3"))
    assert not result.success
    assert not result.cue_written
    assert not result.has_errors
    assert not result.has_warnings
    assert len(result.diagnostics) == 0


def test_add_warning():
    result = ProcessingResult(file_path=Path("test.mp3"))
    result.add_warning("This is a warning", track_index=1)

    assert not result.has_errors
    assert result.has_warnings
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0].severity == Severity.WARNING
    assert result.diagnostics[0].message == "This is a warning"
    assert result.diagnostics[0].track_index == 1


def test_add_error():
    result = ProcessingResult(file_path=Path("test.mp3"))
    result.success = True  # Should be set to False when error added
    result.add_error("This is an error")

    assert result.has_errors
    assert not result.has_warnings
    assert not result.success
    assert len(result.diagnostics) == 1
    assert result.diagnostics[0].severity == Severity.ERROR
    assert result.diagnostics[0].message == "This is an error"
    assert result.diagnostics[0].track_index is None


def test_diagnostic_formatting():
    diag_sys = Diagnostic(Severity.ERROR, "System failure")
    assert str(diag_sys) == "[ERROR] System failure"

    diag_track = Diagnostic(Severity.WARNING, "Title too long", track_index=3)
    assert str(diag_track) == "[WARNING] Track 3: Title too long"


def test_format_summary_empty():
    assert format_summary([]) == "No files processed."


def test_format_summary_with_mixed_results():
    success_result = ProcessingResult(file_path=Path("success.mp3"), success=True, cue_written=True)

    warn_result = ProcessingResult(file_path=Path("warning.mp3"), success=True, cue_written=True)
    warn_result.add_warning("Audio duration exceeded", 2)

    error_result = ProcessingResult(file_path=Path("error.mp3"), success=False, cue_written=False)
    error_result.add_error("No tracklist found")

    results = [success_result, warn_result, error_result]
    summary = format_summary(results)

    # Check header stats
    assert "Total files: 3" in summary
    assert "Succeeded:   2" in summary
    assert "Failed:      1" in summary
    assert "CUE written: 2" in summary

    # Check details section
    assert "--- Details ---" in summary
    assert "warning.mp3 [PASS]" in summary
    assert "[WARNING] Track 2: Audio duration exceeded" in summary
    assert "error.mp3 [FAIL]" in summary
    assert "[ERROR] No tracklist found" in summary

    # Success without diagnostics should NOT be in the details section
    assert "success.mp3" not in summary.split("--- Details ---")[1]


def test_info_and_skipped_summary():
    skipped = ProcessingResult(file_path=Path("existing.mp3"))
    skipped.mark_skipped("CUE file already exists.")
    assert skipped.skipped is True
    assert skipped.success is False
    assert skipped.diagnostics[0].severity == Severity.INFO

    ok = ProcessingResult(file_path=Path("ok.mp3"), success=True, cue_written=True)
    ok.add_info("Resolved from chapters.")

    err = ProcessingResult(file_path=Path("bad.mp3"))
    err.add_error("No tracklist found.")

    summary = format_summary([skipped, ok, err])
    assert "Total files: 3" in summary
    assert "Succeeded:   1" in summary
    assert "Skipped:     1" in summary
    assert "Failed:      1" in summary
    assert "CUE written: 1" in summary
    assert "existing.mp3 [SKIP]" in summary
    assert "[INFO] CUE file already exists." in summary
    assert "ok.mp3 [PASS]" in summary
    assert "bad.mp3 [FAIL]" in summary


def test_diagnose_mix_checks():
    clean_mix = Mix(
        tracks=[
            Track("00:00", "Artist A", "Track 1", start_seconds=0.0),
            Track("03:00", "Artist B", "Track 2", start_seconds=180.0),
        ],
        duration_seconds=360.0,
    )
    assert diagnose_mix(clean_mix) == []

    bad_mix = Mix(
        tracks=[
            Track("00:00", "Artist A", "   ", start_seconds=0.0),
            Track("03:00", "", "No Separator", start_seconds=180.0),
            Track("03:00", "Artist C", "Duplicate", start_seconds=180.0),
            Track("02:00", "Artist D", "Out of order", start_seconds=120.0),
            Track("10:00", "Artist E", "Past end", start_seconds=600.0),
        ],
        duration_seconds=400.0,
    )
    diags = diagnose_mix(bad_mix)
    messages = [(d.track_index, d.message) for d in diags]
    assert (1, "Track has an empty title.") in messages
    assert (2, "Could not determine artist (missing separator).") in messages
    assert (3, "Timestamp (03:00) duplicates the previous track.") in messages
    assert (4, "Timestamp (02:00) is earlier than the previous track.") in messages
    assert (5, "Timestamp (10:00) exceeds media duration.") in messages


def test_emit_diagnostic_writes_to_stream():
    buf = io.StringIO()
    emit_diagnostic(Diagnostic(Severity.WARNING, "Heads up", track_index=2), stream=buf)
    assert buf.getvalue() == "ytcue: [WARNING] Track 2: Heads up\n"


def test_auto_process_single_file_diagnostics(tmp_path: Path):
    existing_audio = tmp_path / "already.flac"
    existing_audio.write_bytes(b"")
    existing_audio.with_suffix(".cue").write_text("existing", encoding="utf-8")

    skipped = process_single_file(existing_audio)
    assert skipped.skipped is True
    assert skipped.success is False

    missing_audio = tmp_path / "missing.flac"
    missing_audio.write_bytes(b"")
    with (
        patch("ytcue.cli.ytcue.auto.get_audio_search_query", return_value="missing query"),
        patch("ytcue.cli.ytcue.auto.fetch_video_info", return_value=None),
    ):
        missing = process_single_file(missing_audio)
    assert missing.has_errors is True
    assert any("Could not find video" in d.message for d in missing.diagnostics)

    no_tl_audio = tmp_path / "notracklist.flac"
    no_tl_audio.write_bytes(b"")
    with (
        patch("ytcue.cli.ytcue.auto.get_audio_search_query", return_value="notl"),
        patch(
            "ytcue.cli.ytcue.auto.fetch_video_info",
            side_effect=[
                {
                    "title": "No Tracklist",
                    "url": "https://www.youtube.com/watch?v=notl123",
                    "description": "",
                    "chapters": [],
                    "duration": 600,
                },
                {
                    "title": "No Tracklist",
                    "url": "https://www.youtube.com/watch?v=notl123",
                    "comments": [],
                },
            ],
        ),
    ):
        no_tl = process_single_file(no_tl_audio)
    assert no_tl.has_errors is True
    assert any("No tracklist found" in d.message for d in no_tl.diagnostics)

    chapters_audio = tmp_path / "chapters.flac"
    chapters_audio.write_bytes(b"")
    with (
        patch("ytcue.cli.ytcue.auto.get_audio_search_query", return_value="chapters query"),
        patch("ytcue.cli.ytcue.auto.get_audio_title", return_value="Chapters Mix"),
        patch("ytcue.cli.ytcue.auto.write_grouping_tag", return_value=False),
        patch(
            "ytcue.cli.ytcue.auto.fetch_video_info",
            return_value={
                "title": "Chapters Mix",
                "url": "https://www.youtube.com/watch?v=chap123",
                "description": "",
                "chapters": [
                    {"start_time": 0.0, "title": "Intro Only"},
                    {"start_time": 180.0, "title": "Artist B - Track 2"},
                ],
                "duration": 360,
            },
        ),
    ):
        res = process_single_file(chapters_audio)

    assert res.success is True
    assert res.cue_written is True
    assert res.has_warnings is True
    assert any("Could not determine artist" in d.message for d in res.diagnostics)
    assert any("Could not write grouping tag" in d.message for d in res.diagnostics)
    assert chapters_audio.with_suffix(".cue").exists()
