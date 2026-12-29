"""JSON-lines stdout reporter for DOTADIW scripting and debugging."""

import json
import sys
from typing import TextIO

from ytcue.live.reporters.base import NowPlayingState


class JsonlReporter:
    """Writes structured track and playback events as newline-delimited JSON."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream: TextIO = stream if stream is not None else sys.stdout
        self._active = False
        self._last_track_key: tuple[int, int] | None = None
        self._last_is_playing: bool | None = None
        self._last_seek_revision: int | None = None

    def _emit(self, event: str, state: NowPlayingState | None = None) -> None:
        payload: dict[str, object] = {"event": event}
        if state is not None:
            payload.update(
                {
                    "session_id": state.session_id,
                    "track_index": state.track_index,
                    "track_number": state.track_index + 1,
                    "track_count": state.track_count,
                    "artist": state.artist,
                    "title": state.title,
                    "album": state.album,
                    "duration": state.duration_seconds,
                    "position": state.position_seconds,
                    "is_playing": state.is_playing,
                    "art_url": state.art_url,
                    "url": state.url,
                    "seek_revision": state.seek_revision,
                }
            )
        self._stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._stream.flush()

    async def start(self) -> None:
        return None

    async def update(self, state: NowPlayingState) -> None:
        track_key = (state.session_id, state.track_index)
        if track_key != self._last_track_key:
            self._emit("track_changed", state)
        elif (
            state.is_playing != self._last_is_playing
            or state.seek_revision != self._last_seek_revision
        ):
            self._emit("state_changed", state)

        self._active = True
        self._last_track_key = track_key
        self._last_is_playing = state.is_playing
        self._last_seek_revision = state.seek_revision

    async def clear(self) -> None:
        if self._active:
            self._emit("cleared")
            self._active = False
            self._last_track_key = None
            self._last_is_playing = None
            self._last_seek_revision = None

    async def close(self) -> None:
        await self.clear()
