"""Windows SMTC (SystemMediaTransportControls) reporter backed by WinRT."""

import asyncio
import contextlib
import importlib
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from ytcue.live.reporters.base import ControlCallbacks, NowPlayingState


@dataclass
class _WinrtBackend:
    """Loaded WinRT types needed for SMTC control (injectable for unit tests)."""

    media_player_cls: Any
    media_playback_type: Any
    media_playback_status: Any
    smtc_button: Any
    timeline_properties_cls: Any
    uri_cls: Any
    stream_ref_cls: Any


def _load_winrt_backend() -> _WinrtBackend:
    try:
        foundation = importlib.import_module("winrt.windows.foundation")
        media = importlib.import_module("winrt.windows.media")
        playback = importlib.import_module("winrt.windows.media.playback")
        streams = importlib.import_module("winrt.windows.storage.streams")
    except ImportError as exc:
        raise RuntimeError(
            'Windows SMTC dependencies are missing. Install with: uv pip install "ytcue[live]"'
        ) from exc

    return _WinrtBackend(
        media_player_cls=playback.MediaPlayer,
        media_playback_type=media.MediaPlaybackType,
        media_playback_status=media.MediaPlaybackStatus,
        smtc_button=media.SystemMediaTransportControlsButton,
        timeline_properties_cls=media.SystemMediaTransportControlsTimelineProperties,
        uri_cls=foundation.Uri,
        stream_ref_cls=streams.RandomAccessStreamReference,
    )


class SmtcReporter:
    """Publishes track metadata and timeline to Windows SMTC while a mix is active."""

    def __init__(
        self,
        callbacks: ControlCallbacks,
        *,
        backend: _WinrtBackend | None = None,
    ) -> None:
        self._callbacks = callbacks
        self._backend = backend
        self._loop: asyncio.AbstractEventLoop | None = None
        self._player: Any = None
        self._smtc: Any = None
        self._button_token: Any = None
        self._position_token: Any = None
        self._active = False

    def _dispatch(self, coro: Awaitable[None]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def schedule() -> None:
            loop.create_task(self._run_callback(coro))

        loop.call_soon_threadsafe(schedule)

    async def _run_callback(self, coro: Awaitable[None]) -> None:
        await coro

    def _on_button_pressed(self, _sender: Any, args: Any) -> None:
        if self._backend is None:
            return
        button = args.button
        btn_enum = self._backend.smtc_button
        if button == btn_enum.PLAY:
            self._dispatch(self._callbacks.play())
        elif button == btn_enum.PAUSE:
            self._dispatch(self._callbacks.pause())
        elif button == btn_enum.STOP:
            self._dispatch(self._callbacks.pause())
        elif button == btn_enum.NEXT:
            self._dispatch(self._callbacks.next_track())
        elif button == btn_enum.PREVIOUS:
            self._dispatch(self._callbacks.previous_track())

    def _on_position_requested(self, _sender: Any, args: Any) -> None:
        requested = args.requested_playback_position
        if isinstance(requested, timedelta):
            self._dispatch(self._callbacks.set_position(requested.total_seconds()))

    async def start(self) -> None:
        if self._smtc is not None:
            return
        if self._backend is None:
            self._backend = _load_winrt_backend()

        self._loop = asyncio.get_running_loop()
        player = self._backend.media_player_cls()
        player.command_manager.is_enabled = False
        smtc = player.system_media_transport_controls
        smtc.is_enabled = False

        self._button_token = smtc.add_button_pressed(self._on_button_pressed)
        self._position_token = smtc.add_playback_position_change_requested(
            self._on_position_requested
        )
        self._player = player
        self._smtc = smtc

    async def update(self, state: NowPlayingState) -> None:
        if self._smtc is None or self._backend is None:
            await self.start()
        assert self._smtc is not None and self._backend is not None

        smtc = self._smtc
        smtc.is_enabled = True
        smtc.is_play_enabled = True
        smtc.is_pause_enabled = True
        smtc.is_stop_enabled = True
        smtc.is_next_enabled = True
        smtc.is_previous_enabled = True

        updater = smtc.display_updater
        updater.type = self._backend.media_playback_type.MUSIC
        music = updater.music_properties
        music.title = state.title
        music.artist = state.artist
        music.album_title = state.album
        music.album_artist = "Various Artists"
        music.track_number = state.track_index + 1

        if state.art_url:
            with contextlib.suppress(Exception):
                uri = self._backend.uri_cls(state.art_url)
                updater.thumbnail = self._backend.stream_ref_cls.create_from_uri(uri)

        updater.update()

        if state.duration_seconds is not None:
            duration = max(0.0, state.duration_seconds)
            position = max(0.0, min(state.position_seconds, duration))
            timeline = self._backend.timeline_properties_cls()
            timeline.start_time = timedelta(seconds=0)
            timeline.min_seek_time = timedelta(seconds=0)
            timeline.end_time = timedelta(seconds=duration)
            timeline.max_seek_time = timedelta(seconds=duration)
            timeline.position = timedelta(seconds=position)
            smtc.update_timeline_properties(timeline)

        status_enum = self._backend.media_playback_status
        smtc.playback_status = status_enum.PLAYING if state.is_playing else status_enum.PAUSED
        self._active = True

    async def clear(self) -> None:
        if self._smtc is None or self._backend is None or not self._active:
            return
        with contextlib.suppress(Exception):
            self._smtc.playback_status = self._backend.media_playback_status.STOPPED
            self._smtc.is_enabled = False
            updater = self._smtc.display_updater
            updater.clear_all()
            updater.update()
        self._active = False

    async def close(self) -> None:
        await self.clear()
        if self._smtc is not None:
            if self._button_token is not None:
                with contextlib.suppress(Exception):
                    self._smtc.remove_button_pressed(self._button_token)
                self._button_token = None
            if self._position_token is not None:
                with contextlib.suppress(Exception):
                    self._smtc.remove_playback_position_change_requested(self._position_token)
                self._position_token = None
            self._smtc = None
        if self._player is not None:
            close_fn = getattr(self._player, "close", None)
            if callable(close_fn):
                with contextlib.suppress(Exception):
                    close_fn()
            self._player = None
