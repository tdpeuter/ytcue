"""Structured diagnostic messages, batch results, and mix validation checks."""

import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TextIO

from ytcue.core.models import Mix
from ytcue.core.parser import timestamp_to_seconds


class Severity(Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


@dataclass
class Diagnostic:
    severity: Severity
    message: str
    track_index: int | None = None

    def __str__(self) -> str:
        prefix = f"[{self.severity.value}]"
        if self.track_index is not None:
            prefix += f" Track {self.track_index}:"
        return f"{prefix} {self.message}"


DiagnosticCallback = Callable[[Diagnostic], None]


def emit_diagnostic(
    diag: Diagnostic,
    *,
    stream: TextIO | None = None,
    prefix: str = "ytcue: ",
) -> None:
    """Writes a formatted diagnostic line to the given stream (default: stderr)."""
    target = stream if stream is not None else sys.stderr
    target.write(f"{prefix}{diag}\n")
    target.flush()


@dataclass
class ProcessingResult:
    file_path: Path
    success: bool = False
    skipped: bool = False
    cue_written: bool = False
    diagnostics: list[Diagnostic] = field(default_factory=list)

    def add_info(self, message: str, track_index: int | None = None) -> None:
        self.diagnostics.append(Diagnostic(Severity.INFO, message, track_index))

    def add_warning(self, message: str, track_index: int | None = None) -> None:
        self.diagnostics.append(Diagnostic(Severity.WARNING, message, track_index))

    def add_error(self, message: str, track_index: int | None = None) -> None:
        self.diagnostics.append(Diagnostic(Severity.ERROR, message, track_index))
        self.success = False

    def mark_skipped(self, reason: str | None = None) -> None:
        self.skipped = True
        self.success = False
        if reason is not None:
            self.add_info(reason)

    @property
    def has_errors(self) -> bool:
        return any(d.severity == Severity.ERROR for d in self.diagnostics)

    @property
    def has_warnings(self) -> bool:
        return any(d.severity == Severity.WARNING for d in self.diagnostics)


def diagnose_mix(mix: Mix, *, audio_duration: float | None = None) -> list[Diagnostic]:
    """Checks a parsed Mix for common metadata and timestamp anomalies."""
    diagnostics: list[Diagnostic] = []
    effective_duration = audio_duration if audio_duration is not None else mix.duration_seconds
    prev_start: float | None = None

    for idx, track in enumerate(mix.tracks, start=1):
        if not track.title.strip():
            diagnostics.append(
                Diagnostic(Severity.WARNING, "Track has an empty title.", track_index=idx)
            )
        if not track.artist.strip():
            diagnostics.append(
                Diagnostic(
                    Severity.WARNING,
                    "Could not determine artist (missing separator).",
                    track_index=idx,
                )
            )

        start: float | None
        if track.start_seconds is not None:
            start = track.start_seconds
        else:
            try:
                start = timestamp_to_seconds(track.start_time_str)
            except ValueError:
                start = None

        if start is not None:
            if prev_start is not None and start < prev_start:
                diagnostics.append(
                    Diagnostic(
                        Severity.WARNING,
                        f"Timestamp ({track.start_time_str}) is earlier than the previous track.",
                        track_index=idx,
                    )
                )
            elif prev_start is not None and start == prev_start:
                diagnostics.append(
                    Diagnostic(
                        Severity.WARNING,
                        f"Timestamp ({track.start_time_str}) duplicates the previous track.",
                        track_index=idx,
                    )
                )
            prev_start = start

            if effective_duration is not None and start > effective_duration:
                diagnostics.append(
                    Diagnostic(
                        Severity.WARNING,
                        f"Timestamp ({track.start_time_str}) exceeds media duration.",
                        track_index=idx,
                    )
                )

    return diagnostics


def format_summary(results: list[ProcessingResult]) -> str:
    """
    Formats a summary report of all diagnostics across multiple files.
    Files with no diagnostics are excluded from the detailed output.
    """
    if not results:
        return "No files processed."

    total = len(results)
    succeeded = sum(1 for r in results if r.success)
    skipped = sum(1 for r in results if r.skipped and not r.success)
    failed = total - succeeded - skipped
    written = sum(1 for r in results if r.cue_written)

    lines: list[str] = []
    lines.append("=" * 50)
    lines.append(" PROCESSING SUMMARY ")
    lines.append("=" * 50)
    lines.append(f"Total files: {total}")
    lines.append(f"Succeeded:   {succeeded}")
    lines.append(f"Skipped:     {skipped}")
    lines.append(f"Failed:      {failed}")
    lines.append(f"CUE written: {written}")
    lines.append("")

    # Only show files that had diagnostics (info, warnings, or errors)
    files_with_issues = [r for r in results if r.diagnostics]

    if files_with_issues:
        lines.append("--- Details ---")
        for res in files_with_issues:
            status = "PASS" if res.success else ("SKIP" if res.skipped else "FAIL")
            lines.append(f"\n{res.file_path.name} [{status}]")
            for diag in res.diagnostics:
                lines.append(f"  {diag}")

    return "\n".join(lines)
