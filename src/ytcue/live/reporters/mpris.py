"""Linux MPRIS D-Bus reporter backed by dbus-fast."""

import asyncio
import contextlib
import os
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Protocol

from dbus_fast import PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.annotations import (
    DBusBool,
    DBusDict,
    DBusDouble,
    DBusInt64,
    DBusObjectPath,
    DBusSignature,
    DBusStr,
)
from dbus_fast.service import ServiceInterface, dbus_property, method, signal

from ytcue.live.reporters.base import ControlCallbacks, NowPlayingState

DBusStrList = Annotated[list[str], DBusSignature("as")]

MPRIS_OBJECT_PATH = "/org/mpris/MediaPlayer2"
MPRIS_BUS_PREFIX = "org.mpris.MediaPlayer2.ytcue.instance"
_MICROSECONDS = 1_000_000


class MprisBusProtocol(Protocol):
    """Subset of dbus_fast.aio.MessageBus used by MprisReporter."""

    async def connect(self) -> Any: ...

    def export(self, path: str, interface: ServiceInterface) -> None: ...

    def unexport(self, path: str, interface: ServiceInterface | str | None = None) -> None: ...

    async def request_name(self, name: str) -> Any: ...

    async def release_name(self, name: str) -> Any: ...

    def disconnect(self) -> None: ...


def build_track_id(state: NowPlayingState) -> str:
    """Builds a session-unique D-Bus object path for the active track."""
    return f"/org/ytcue/Track/{state.session_id}/{state.track_index}"


def build_mpris_metadata(state: NowPlayingState) -> dict[str, Variant]:
    """Converts a NowPlayingState into an MPRIS/Xesam metadata dictionary."""
    metadata: dict[str, Variant] = {
        "mpris:trackid": Variant("o", build_track_id(state)),
        "xesam:title": Variant("s", state.title),
        "xesam:album": Variant("s", state.album),
        "xesam:trackNumber": Variant("i", state.track_index + 1),
    }

    artists = [part.strip() for part in state.artist.split(";") if part.strip()]
    if artists:
        metadata["xesam:artist"] = Variant("as", artists)

    if state.duration_seconds is not None:
        length_us = max(0, round(state.duration_seconds * _MICROSECONDS))
        metadata["mpris:length"] = Variant("x", length_us)

    if state.art_url:
        metadata["mpris:artUrl"] = Variant("s", state.art_url)

    if state.url:
        metadata["xesam:url"] = Variant("s", state.url)

    return metadata


class _MprisRootInterface(ServiceInterface):
    """org.mpris.MediaPlayer2 root interface."""

    def __init__(self) -> None:
        super().__init__("org.mpris.MediaPlayer2")

    @method(name="Raise")
    def raise_player(self) -> None:
        return None

    @method(name="Quit")
    def quit_player(self) -> None:
        return None

    @dbus_property(PropertyAccess.READ, name="CanQuit")
    def can_quit(self) -> DBusBool:
        return False

    @dbus_property(PropertyAccess.READ, name="CanRaise")
    def can_raise(self) -> DBusBool:
        return False

    @dbus_property(PropertyAccess.READ, name="HasTrackList")
    def has_track_list(self) -> DBusBool:
        return False

    @dbus_property(PropertyAccess.READ, name="Identity")
    def identity(self) -> DBusStr:
        return "ytcue"

    @dbus_property(PropertyAccess.READ, name="DesktopEntry")
    def desktop_entry(self) -> DBusStr:
        return "ytcue"

    @dbus_property(PropertyAccess.READ, name="SupportedUriSchemes")
    def supported_uri_schemes(self) -> DBusStrList:
        return []

    @dbus_property(PropertyAccess.READ, name="SupportedMimeTypes")
    def supported_mime_types(self) -> DBusStrList:
        return []


class _MprisPlayerInterface(ServiceInterface):
    """org.mpris.MediaPlayer2.Player interface backed by mpv callbacks."""

    def __init__(
        self,
        callbacks: ControlCallbacks,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__("org.mpris.MediaPlayer2.Player")
        self._callbacks = callbacks
        self._clock = clock
        self._state: NowPlayingState | None = None
        self._anchor_monotonic: float = self._clock()
        self._background_tasks: set[asyncio.Task[None]] = set()

    def _schedule(self, coro: Awaitable[None]) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._run_callback(coro))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _run_callback(self, coro: Awaitable[None]) -> None:
        await coro

    def cancel_tasks(self) -> None:
        for task in list(self._background_tasks):
            task.cancel()
        self._background_tasks.clear()

    def current_position_us(self) -> int:
        if self._state is None:
            return 0
        pos = self._state.position_seconds
        if self._state.is_playing:
            pos += max(0.0, self._clock() - self._anchor_monotonic)
        if self._state.duration_seconds is not None:
            pos = min(pos, self._state.duration_seconds)
        return max(0, round(pos * _MICROSECONDS))

    def apply_state(self, state: NowPlayingState, *, emit_signals: bool) -> None:
        prev = self._state
        self._state = state
        self._anchor_monotonic = self._clock()

        if not emit_signals:
            return

        changed: dict[str, Any] = {
            "Metadata": build_mpris_metadata(state),
            "PlaybackStatus": "Playing" if state.is_playing else "Paused",
            "CanGoNext": self.can_go_next,
            "CanGoPrevious": self.can_go_previous,
        }
        self.emit_properties_changed(changed)

        if (
            prev is not None
            and (prev.session_id, prev.track_index) == (state.session_id, state.track_index)
            and state.seek_revision != prev.seek_revision
        ):
            self.seeked(self.current_position_us())

    def reset_state(self) -> None:
        self._state = None
        self._anchor_monotonic = self._clock()

    @method(name="Next")
    def next_track(self) -> None:
        self._schedule(self._callbacks.next_track())

    @method(name="Previous")
    def previous_track(self) -> None:
        self._schedule(self._callbacks.previous_track())

    @method(name="Pause")
    def pause(self) -> None:
        self._schedule(self._callbacks.pause())

    @method(name="PlayPause")
    def play_pause(self) -> None:
        self._schedule(self._callbacks.play_pause())

    @method(name="Stop")
    def stop(self) -> None:
        self._schedule(self._callbacks.pause())

    @method(name="Play")
    def play(self) -> None:
        self._schedule(self._callbacks.play())

    @method(name="Seek")
    def seek(self, offset_us: DBusInt64) -> None:
        self._schedule(self._callbacks.seek_relative(offset_us / _MICROSECONDS))

    @method(name="SetPosition")
    def set_position(self, track_id: DBusObjectPath, position_us: DBusInt64) -> None:
        state = self._state
        if state is None or track_id != build_track_id(state) or position_us < 0:
            return
        duration = state.duration_seconds
        if duration is not None and position_us > round(duration * _MICROSECONDS):
            return
        self._schedule(self._callbacks.set_position(position_us / _MICROSECONDS))

    @method(name="OpenUri")
    def open_uri(self, uri: DBusStr) -> None:
        return None

    @signal(name="Seeked")
    def seeked(self, position_us: DBusInt64) -> DBusInt64:
        return position_us

    @dbus_property(PropertyAccess.READ, name="PlaybackStatus")
    def playback_status(self) -> DBusStr:
        if self._state is None:
            return "Stopped"
        return "Playing" if self._state.is_playing else "Paused"

    @dbus_property(PropertyAccess.READ, name="LoopStatus")
    def loop_status(self) -> DBusStr:
        return "None"

    @dbus_property(PropertyAccess.READ, name="Rate")
    def rate(self) -> DBusDouble:
        return 1.0

    @dbus_property(PropertyAccess.READ, name="Shuffle")
    def shuffle(self) -> DBusBool:
        return False

    @dbus_property(PropertyAccess.READ, name="Metadata")
    def metadata(self) -> DBusDict:
        if self._state is None:
            return {}
        return build_mpris_metadata(self._state)

    @dbus_property(PropertyAccess.READ, name="Volume")
    def volume(self) -> DBusDouble:
        return 1.0

    @dbus_property(PropertyAccess.READ, name="Position")
    def position(self) -> DBusInt64:
        return self.current_position_us()

    @dbus_property(PropertyAccess.READ, name="MinimumRate")
    def minimum_rate(self) -> DBusDouble:
        return 1.0

    @dbus_property(PropertyAccess.READ, name="MaximumRate")
    def maximum_rate(self) -> DBusDouble:
        return 1.0

    @dbus_property(PropertyAccess.READ, name="CanGoNext")
    def can_go_next(self) -> DBusBool:
        return self._state is not None

    @dbus_property(PropertyAccess.READ, name="CanGoPrevious")
    def can_go_previous(self) -> DBusBool:
        return self._state is not None

    @dbus_property(PropertyAccess.READ, name="CanPlay")
    def can_play(self) -> DBusBool:
        return True

    @dbus_property(PropertyAccess.READ, name="CanPause")
    def can_pause(self) -> DBusBool:
        return True

    @dbus_property(PropertyAccess.READ, name="CanSeek")
    def can_seek(self) -> DBusBool:
        return True

    @dbus_property(PropertyAccess.READ, name="CanControl")
    def can_control(self) -> DBusBool:
        return True


class MprisReporter:
    """Publishes an MPRIS player on D-Bus strictly while a multi-track mix is active."""

    def __init__(
        self,
        callbacks: ControlCallbacks,
        *,
        bus_name: str | None = None,
        bus_factory: Callable[[], MprisBusProtocol] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._callbacks = callbacks
        self._bus_name = bus_name or f"{MPRIS_BUS_PREFIX}{os.getpid()}"
        self._bus_factory: Callable[[], MprisBusProtocol] = bus_factory or MessageBus
        self._bus: MprisBusProtocol | None = None
        self._root = _MprisRootInterface()
        self._player = _MprisPlayerInterface(callbacks, clock=clock)
        self._active = False

    async def start(self) -> None:
        if self._bus is not None:
            return
        bus = self._bus_factory()
        await bus.connect()
        self._bus = bus

    async def update(self, state: NowPlayingState) -> None:
        if self._bus is None:
            await self.start()
        assert self._bus is not None

        if not self._active:
            self._player.apply_state(state, emit_signals=False)
            self._bus.export(MPRIS_OBJECT_PATH, self._root)
            self._bus.export(MPRIS_OBJECT_PATH, self._player)
            await self._bus.request_name(self._bus_name)
            self._active = True
        else:
            self._player.apply_state(state, emit_signals=True)

    async def clear(self) -> None:
        if self._bus is None or not self._active:
            self._player.reset_state()
            return

        with contextlib.suppress(Exception):
            await self._bus.release_name(self._bus_name)
        with contextlib.suppress(Exception):
            self._bus.unexport(MPRIS_OBJECT_PATH, self._player)
        with contextlib.suppress(Exception):
            self._bus.unexport(MPRIS_OBJECT_PATH, self._root)
        self._active = False
        self._player.reset_state()

    async def close(self) -> None:
        await self.clear()
        self._player.cancel_tasks()
        if self._bus is not None:
            with contextlib.suppress(Exception):
                self._bus.disconnect()
            self._bus = None
