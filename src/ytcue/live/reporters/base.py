"""Shared data types and protocols for live now-playing reporters."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class NowPlayingState:
    """Snapshot of the currently playing track within a resolved mix."""

    artist: str
    title: str
    album: str
    track_index: int
    track_count: int
    duration_seconds: float | None
    position_seconds: float
    is_playing: bool
    art_url: str | None = None
    url: str | None = None
    session_id: int = 0
    seek_revision: int = 0


@dataclass
class ControlCallbacks:
    """Callbacks invoked by OS media controls (MPRIS / SMTC) back into mpv."""

    play: Callable[[], Awaitable[None]]
    pause: Callable[[], Awaitable[None]]
    play_pause: Callable[[], Awaitable[None]]
    next_track: Callable[[], Awaitable[None]]
    previous_track: Callable[[], Awaitable[None]]
    seek_relative: Callable[[float], Awaitable[None]]
    set_position: Callable[[float], Awaitable[None]]


class Reporter(Protocol):
    """Protocol implemented by all now-playing reporter backends."""

    async def start(self) -> None: ...

    async def update(self, state: NowPlayingState) -> None: ...

    async def clear(self) -> None: ...

    async def close(self) -> None: ...
