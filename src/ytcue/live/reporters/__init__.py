"""Now-playing reporter backends and factory for ytcue-live."""

import sys

from ytcue.live.reporters.base import ControlCallbacks, NowPlayingState, Reporter
from ytcue.live.reporters.jsonl import JsonlReporter

__all__ = [
    "ControlCallbacks",
    "JsonlReporter",
    "NowPlayingState",
    "Reporter",
    "create_reporter",
]


def create_reporter(sink: str, callbacks: ControlCallbacks) -> Reporter:
    """Instantiates the requested now-playing reporter backend."""
    selected = sink
    if selected == "auto":
        if sys.platform == "linux":
            selected = "mpris"
        elif sys.platform == "win32":
            selected = "smtc"
        else:
            raise RuntimeError(
                f"No default OS media reporter for platform {sys.platform!r}. Use --sink jsonl."
            )

    if selected == "jsonl":
        return JsonlReporter()

    if selected == "mpris":
        try:
            from ytcue.live.reporters.mpris import MprisReporter
        except ImportError as exc:
            raise RuntimeError(
                'MPRIS dependencies are missing. Install with: uv pip install "ytcue[live]"'
            ) from exc
        return MprisReporter(callbacks)

    if selected == "smtc":
        if sys.platform != "win32":
            raise RuntimeError("SMTC reporter is only supported on Windows.")
        from ytcue.live.reporters.smtc import SmtcReporter

        return SmtcReporter(callbacks)

    raise ValueError(f"Unknown reporter sink: {sink!r}")
