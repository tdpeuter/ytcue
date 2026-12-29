"""Tests for MPRIS reporter, mocked Windows SMTC reporter, and create_reporter factory."""

import asyncio
import sys
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from ytcue.live.reporters import create_reporter
from ytcue.live.reporters.base import ControlCallbacks, NowPlayingState
from ytcue.live.reporters.jsonl import JsonlReporter
from ytcue.live.reporters.smtc import SmtcReporter, _load_winrt_backend, _WinrtBackend


def _make_callbacks(log: list[tuple[str, Any]]) -> ControlCallbacks:
    async def record(name: str, arg: Any = None) -> None:
        log.append((name, arg))

    return ControlCallbacks(
        play=lambda: record("play"),
        pause=lambda: record("pause"),
        play_pause=lambda: record("play_pause"),
        next_track=lambda: record("next"),
        previous_track=lambda: record("previous"),
        seek_relative=lambda delta: record("seek_relative", delta),
        set_position=lambda pos: record("set_position", pos),
    )


def _sample_state(**overrides: Any) -> NowPlayingState:
    defaults: dict[str, Any] = {
        "artist": "Artist A; Artist B",
        "title": "Sunset Dub",
        "album": "Late Night Mix",
        "track_index": 1,
        "track_count": 5,
        "duration_seconds": 180.0,
        "position_seconds": 30.0,
        "is_playing": True,
        "art_url": "https://i.ytimg.com/vi/abc123/hqdefault.jpg",
        "url": "https://www.youtube.com/watch?v=abc123",
        "session_id": 7,
        "seek_revision": 0,
    }
    defaults.update(overrides)
    return NowPlayingState(**defaults)


class FakeDbusBus:
    """In-memory fake implementing MprisBusProtocol."""

    def __init__(self) -> None:
        self.connected = False
        self.exported: list[tuple[str, Any]] = []
        self.unexported: list[tuple[str, Any]] = []
        self.requested_names: list[str] = []
        self.released_names: list[str] = []

    async def connect(self) -> None:
        self.connected = True

    def export(self, path: str, interface: Any) -> None:
        self.exported.append((path, interface))

    def unexport(self, path: str, interface: Any = None) -> None:
        self.unexported.append((path, interface))

    async def request_name(self, name: str) -> None:
        self.requested_names.append(name)

    async def release_name(self, name: str) -> None:
        self.released_names.append(name)

    def disconnect(self) -> None:
        self.connected = False


@pytest.mark.skipif(sys.platform != "linux", reason="MPRIS requires Linux and dbus-fast")
def test_build_mpris_metadata():
    from ytcue.live.reporters.mpris import build_mpris_metadata

    state = _sample_state()
    meta = build_mpris_metadata(state)
    assert meta["mpris:trackid"].value == "/org/ytcue/Track/7/1"
    assert meta["xesam:title"].value == "Sunset Dub"
    assert meta["xesam:artist"].value == ["Artist A", "Artist B"]
    assert meta["xesam:album"].value == "Late Night Mix"
    assert meta["xesam:trackNumber"].value == 2
    assert meta["mpris:length"].value == 180_000_000
    assert meta["mpris:artUrl"].value == state.art_url
    assert meta["xesam:url"].value == state.url

    no_artist = build_mpris_metadata(_sample_state(artist="", duration_seconds=None))
    assert "xesam:artist" not in no_artist
    assert "mpris:length" not in no_artist


@pytest.mark.skipif(sys.platform != "linux", reason="MPRIS requires Linux and dbus-fast")
def test_mpris_lifecycle_position_and_controls():
    from ytcue.live.reporters.mpris import MPRIS_OBJECT_PATH, MprisReporter, build_track_id

    async def run() -> None:
        now = [100.0]
        log: list[tuple[str, Any]] = []
        bus = FakeDbusBus()
        reporter = MprisReporter(
            _make_callbacks(log),
            bus_name="org.mpris.MediaPlayer2.ytcue.test",
            bus_factory=lambda: bus,
            clock=lambda: now[0],
        )

        # Does NOT acquire bus name before a mix is active
        await reporter.start()
        assert bus.connected is True
        assert bus.requested_names == []
        assert bus.exported == []

        emitted: list[dict[str, Any]] = []
        seeked_events: list[int] = []
        reporter._player.emit_properties_changed = (  # type: ignore[method-assign]
            lambda changed, invalidated=None: emitted.append(changed)
        )
        reporter._player.seeked = (  # type: ignore[method-assign]
            lambda pos: seeked_events.append(pos) or pos
        )

        state = _sample_state(position_seconds=10.0)
        await reporter.update(state)
        assert bus.requested_names == ["org.mpris.MediaPlayer2.ytcue.test"]
        assert len(bus.exported) == 2
        assert bus.exported[0][0] == MPRIS_OBJECT_PATH

        # Live position interpolates while playing and clamps to duration
        now[0] = 105.5
        assert reporter._player.current_position_us() == 15_500_000
        now[0] = 500.0
        assert reporter._player.current_position_us() == 180_000_000

        # Paused state freezes position
        now[0] = 110.0
        await reporter.update(_sample_state(position_seconds=42.0, is_playing=False))
        now[0] = 150.0
        assert reporter._player.current_position_us() == 42_000_000
        assert len(emitted) == 1
        assert emitted[0]["PlaybackStatus"] == "Paused"

        # Seek revision change emits Seeked
        await reporter.update(
            _sample_state(position_seconds=55.0, is_playing=False, seek_revision=1)
        )
        assert seeked_events == [55_000_000]

        # Controls dispatch callbacks
        reporter._player.play()
        reporter._player.pause()
        reporter._player.play_pause()
        reporter._player.next_track()
        reporter._player.previous_track()
        reporter._player.seek(2_500_000)
        reporter._player.set_position(build_track_id(state), 60_000_000)
        reporter._player.set_position(build_track_id(state), -1)
        reporter._player.set_position(build_track_id(state), 180_000_001)
        reporter._player.set_position("/org/ytcue/Track/999/0", 1_000_000)  # Ignored
        await asyncio.sleep(0.01)

        assert log == [
            ("play", None),
            ("pause", None),
            ("play_pause", None),
            ("next", None),
            ("previous", None),
            ("seek_relative", 2.5),
            ("set_position", 60.0),
        ]

        # Clear releases bus name and unexports interfaces
        await reporter.clear()
        assert bus.released_names == ["org.mpris.MediaPlayer2.ytcue.test"]
        assert len(bus.unexported) == 2

        await reporter.close()
        assert bus.connected is False

    asyncio.run(run())


class FakeMusicProperties:
    def __init__(self) -> None:
        self.title = ""
        self.artist = ""
        self.album_title = ""
        self.album_artist = ""
        self.track_number = 0


class FakeDisplayUpdater:
    def __init__(self) -> None:
        self.type: Any = None
        self.music_properties = FakeMusicProperties()
        self.thumbnail: Any = None
        self.updates = 0
        self.cleared = 0

    def update(self) -> None:
        self.updates += 1

    def clear_all(self) -> None:
        self.cleared += 1


class FakeSmtc:
    def __init__(self) -> None:
        self.is_enabled = True
        self.is_play_enabled = False
        self.is_pause_enabled = False
        self.is_stop_enabled = False
        self.is_next_enabled = False
        self.is_previous_enabled = False
        self.playback_status: Any = None
        self.display_updater = FakeDisplayUpdater()
        self.timelines: list[Any] = []
        self.button_handler: Any = None
        self.position_handler: Any = None
        self.removed_tokens: list[Any] = []

    def add_button_pressed(self, handler: Any) -> str:
        self.button_handler = handler
        return "btn-token"

    def remove_button_pressed(self, token: Any) -> None:
        self.removed_tokens.append(token)

    def add_playback_position_change_requested(self, handler: Any) -> str:
        self.position_handler = handler
        return "pos-token"

    def remove_playback_position_change_requested(self, token: Any) -> None:
        self.removed_tokens.append(token)

    def update_timeline_properties(self, timeline: Any) -> None:
        self.timelines.append(timeline)


class FakeMediaPlayer:
    def __init__(self) -> None:
        self.command_manager = SimpleNamespace(is_enabled=True)
        self.system_media_transport_controls = FakeSmtc()
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeTimelineProps:
    def __init__(self) -> None:
        self.start_time = timedelta(0)
        self.min_seek_time = timedelta(0)
        self.end_time = timedelta(0)
        self.max_seek_time = timedelta(0)
        self.position = timedelta(0)


def test_smtc_reporter_with_fake_backend():
    async def run() -> None:
        log: list[tuple[str, Any]] = []
        created_players: list[FakeMediaPlayer] = []

        def make_player() -> FakeMediaPlayer:
            p = FakeMediaPlayer()
            created_players.append(p)
            return p

        backend = _WinrtBackend(
            media_player_cls=make_player,
            media_playback_type=SimpleNamespace(MUSIC="music"),
            media_playback_status=SimpleNamespace(
                PLAYING="playing", PAUSED="paused", STOPPED="stopped"
            ),
            smtc_button=SimpleNamespace(
                PLAY="play", PAUSE="pause", STOP="stop", NEXT="next", PREVIOUS="prev"
            ),
            timeline_properties_cls=FakeTimelineProps,
            uri_cls=lambda url: ("uri", url),
            stream_ref_cls=SimpleNamespace(create_from_uri=lambda uri: ("thumb", uri)),
        )

        reporter = SmtcReporter(_make_callbacks(log), backend=backend)
        await reporter.start()
        player = created_players[0]
        smtc = player.system_media_transport_controls
        assert player.command_manager.is_enabled is False
        assert smtc.is_enabled is False

        await reporter.update(_sample_state(position_seconds=25.0))
        assert smtc.is_enabled is True
        assert smtc.playback_status == "playing"
        assert smtc.display_updater.music_properties.title == "Sunset Dub"
        assert smtc.display_updater.music_properties.artist == "Artist A; Artist B"
        assert smtc.display_updater.music_properties.album_title == "Late Night Mix"
        assert smtc.display_updater.music_properties.track_number == 2
        assert smtc.display_updater.thumbnail == (
            "thumb",
            ("uri", "https://i.ytimg.com/vi/abc123/hqdefault.jpg"),
        )
        assert len(smtc.timelines) == 1
        assert smtc.timelines[0].end_time == timedelta(seconds=180.0)
        assert smtc.timelines[0].position == timedelta(seconds=25.0)

        # Button and position callbacks
        smtc.button_handler(None, SimpleNamespace(button="next"))
        smtc.button_handler(None, SimpleNamespace(button="prev"))
        smtc.button_handler(None, SimpleNamespace(button="pause"))
        smtc.position_handler(
            None, SimpleNamespace(requested_playback_position=timedelta(seconds=75.0))
        )
        await asyncio.sleep(0.02)
        assert log == [
            ("next", None),
            ("previous", None),
            ("pause", None),
            ("set_position", 75.0),
        ]

        await reporter.clear()
        assert smtc.playback_status == "stopped"
        assert smtc.is_enabled is False
        assert smtc.display_updater.cleared == 1

        await reporter.close()
        assert smtc.removed_tokens == ["btn-token", "pos-token"]
        assert player.closed is True

    asyncio.run(run())


def test_create_reporter_factory(monkeypatch):
    callbacks = _make_callbacks([])
    is_linux = sys.platform == "linux"
    assert isinstance(create_reporter("jsonl", callbacks), JsonlReporter)

    monkeypatch.setattr("sys.platform", "linux")
    if is_linux:
        from ytcue.live.reporters.mpris import MprisReporter

        assert isinstance(create_reporter("auto", callbacks), MprisReporter)

    with pytest.raises(RuntimeError, match="Windows"):
        create_reporter("smtc", callbacks)

    monkeypatch.setattr("sys.platform", "win32")
    assert isinstance(create_reporter("auto", callbacks), SmtcReporter)
    assert isinstance(create_reporter("smtc", callbacks), SmtcReporter)

    monkeypatch.setattr("sys.platform", "darwin")
    with pytest.raises(RuntimeError, match="jsonl"):
        create_reporter("auto", callbacks)

    with pytest.raises(ValueError, match="Unknown reporter sink"):
        create_reporter("bogus", callbacks)


@pytest.mark.skipif(sys.platform != "win32", reason="WinRT SMTC packages are Windows-only")
def test_smtc_winrt_backend_imports_on_windows():
    backend = _load_winrt_backend()
    assert backend.media_player_cls is not None
