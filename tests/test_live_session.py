"""Tests for LiveSession, URL matching, chapter loop guard, and JsonlReporter."""

import asyncio
import io
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from ytcue.core.diagnostics import Diagnostic, Severity
from ytcue.live.ipc import EventHandler, MpvIpcClient
from ytcue.live.reporters.base import NowPlayingState
from ytcue.live.reporters.jsonl import JsonlReporter
from ytcue.live.session import (
    LiveSession,
    extract_youtube_video_id,
    is_youtube_url,
    youtube_thumbnail_url,
)


class FakeMpvClient:
    """In-memory fake implementing MpvClientProtocol."""

    def __init__(self, props: dict[str, Any] | None = None) -> None:
        self.props: dict[str, Any] = dict(props or {})
        self.observed: list[tuple[int, str]] = []
        self.commands: list[tuple[Any, ...]] = []
        self.set_calls: list[tuple[str, Any]] = []
        self._handlers: list[EventHandler] = []
        self._closed = asyncio.Event()

    async def connect(self, timeout: float = 5.0, retry_interval: float = 0.1) -> None:
        return None

    async def close(self) -> None:
        self._closed.set()

    async def command(self, *args: Any) -> Any:
        self.commands.append(args)
        return None

    async def get_property(self, name: str) -> Any:
        return self.props.get(name)

    async def set_property(self, name: str, value: Any) -> None:
        self.props[name] = value
        self.set_calls.append((name, value))

    async def observe_property(self, observer_id: int, name: str) -> None:
        self.observed.append((observer_id, name))

    def on_event(self, handler: EventHandler) -> None:
        self._handlers.append(handler)

    async def wait_closed(self) -> None:
        await self._closed.wait()

    async def emit(self, event: dict[str, Any]) -> None:
        for handler in self._handlers:
            res = handler(event)
            if asyncio.iscoroutine(res):
                await res


class RecordingReporter:
    """Captures all update and clear calls."""

    def __init__(self) -> None:
        self.updates: list[NowPlayingState] = []
        self.clears = 0

    async def start(self) -> None:
        return None

    async def update(self, state: NowPlayingState) -> None:
        self.updates.append(state)

    async def clear(self) -> None:
        self.clears += 1

    async def close(self) -> None:
        return None


def test_youtube_url_helpers():
    assert extract_youtube_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_youtube_video_id("ytdl://https://youtu.be/abc123def") == "abc123def"
    assert extract_youtube_video_id("https://music.youtube.com/watch?v=xyz7890") == "xyz7890"
    assert is_youtube_url("https://m.youtube.com/watch?v=abc123") is True
    assert is_youtube_url("/home/user/music/mix.flac") is False
    assert is_youtube_url("https://example.com/watch?v=abc123") is False
    assert youtube_thumbnail_url("https://youtu.be/abc123") == (
        "https://i.ytimg.com/vi/abc123/hqdefault.jpg"
    )


def test_live_session_initial_snapshot_and_chapter_loop_guard():
    async def run() -> None:
        mpv = FakeMpvClient(
            {
                "path": "https://www.youtube.com/watch?v=mix1234",
                "media-title": "Sunset Mix",
                "duration": 600.0,
                "chapter-list": [
                    {"time": 0.0, "title": "Intro"},
                    {"time": 300.0, "title": "Outro"},
                ],
                "metadata": {
                    "YTDL_DESCRIPTION": (
                        "00:00 Artist A - Track 1\n"
                        "03:00 Artist B - Track 2\n"
                        "06:00 Artist C - Track 3\n"
                    )
                },
                "pause": False,
                "idle-active": False,
                "playback-time": 10.0,
            }
        )
        reporter = RecordingReporter()
        session = LiveSession(mpv, reporter, allow_comments=False)
        await session.start()

        # Description beat coarse chapters (3 vs 2)
        assert len(reporter.updates) == 1
        state = reporter.updates[0]
        assert state.artist == "Artist A"
        assert state.title == "Track 1"
        assert state.album == "Sunset Mix"
        assert state.duration_seconds == 180.0
        assert state.position_seconds == 10.0
        assert state.art_url == "https://i.ytimg.com/vi/mix1234/hqdefault.jpg"

        # Chapters were written back to mpv once
        chapter_writes = [c for c in mpv.set_calls if c[0] == "chapter-list"]
        assert len(chapter_writes) == 1
        injected = chapter_writes[0][1]
        assert len(injected) == 3

        # Re-emitting the exact injected chapter-list must NOT re-trigger updates or writes
        await mpv.emit({"event": "property-change", "name": "chapter-list", "data": injected})
        assert len(mpv.set_calls) == 1
        assert len(reporter.updates) == 1

        # Advance into track 2
        await mpv.emit({"event": "property-change", "name": "playback-time", "data": 195.0})
        assert len(reporter.updates) == 2
        assert reporter.updates[1].title == "Track 2"
        assert reporter.updates[1].position_seconds == 15.0

        # Pause updates state
        await mpv.emit({"event": "property-change", "name": "pause", "data": True})
        assert reporter.updates[-1].is_playing is False

        # Explicit seek bumps seek_revision
        prev_rev = reporter.updates[-1].seek_revision
        await mpv.emit({"event": "seek"})
        assert reporter.updates[-1].seek_revision == prev_rev + 1

        await session.close()

    asyncio.run(run())


def test_live_session_async_comments_and_cancellation():
    async def run() -> None:
        mpv = FakeMpvClient(
            {
                "path": "https://www.youtube.com/watch?v=commentmix",
                "media-title": "Comment Mix",
                "duration": 540.0,
                "chapter-list": [],
                "metadata": {"ytdl_description": "No timestamps."},
                "pause": False,
                "idle-active": False,
                "playback-time": 0.0,
            }
        )
        reporter = RecordingReporter()
        calls: list[str] = []

        def fake_fetch(url: str, max_comments: int) -> dict[str, Any]:
            calls.append(url)
            return {
                "title": "Comment Mix",
                "comments": [
                    {
                        "text": (
                            "00:00 DJ One - Alpha\n03:00 DJ Two - Beta\n06:00 DJ Three - Gamma\n"
                        )
                    }
                ],
            }

        session = LiveSession(mpv, reporter, comment_fetcher=fake_fetch)
        await session.start()
        for _ in range(20):
            if reporter.updates:
                break
            await asyncio.sleep(0.01)

        assert calls == ["https://www.youtube.com/watch?v=commentmix"]
        assert len(reporter.updates) == 1
        assert reporter.updates[0].artist == "DJ One"
        assert reporter.updates[0].title == "Alpha"

        # Switching to non-YouTube file clears reporter (strictly mixes-only)
        await mpv.emit({"event": "property-change", "name": "path", "data": "/tmp/song.flac"})
        assert reporter.clears >= 1

        # Idle clears reporter too
        await mpv.emit({"event": "property-change", "name": "idle-active", "data": True})
        await session.close()

    asyncio.run(run())


def test_live_session_single_track_stays_cleared():
    async def run() -> None:
        mpv = FakeMpvClient(
            {
                "path": "https://www.youtube.com/watch?v=singlevid",
                "media-title": "Single Song",
                "duration": 200.0,
                "chapter-list": [{"time": 0.0, "title": "Single Song"}],
                "metadata": {"ytdl_description": "00:00 Artist - Single Song"},
                "pause": False,
                "idle-active": False,
                "playback-time": 5.0,
            }
        )
        reporter = RecordingReporter()
        session = LiveSession(mpv, reporter, allow_comments=False)
        await session.start()
        assert reporter.updates == []
        assert reporter.clears >= 1
        await session.close()

    asyncio.run(run())


def test_live_session_controls():
    async def run() -> None:
        mpv = FakeMpvClient(
            {
                "path": "https://www.youtube.com/watch?v=ctrlmix",
                "media-title": "Controls Mix",
                "duration": 600.0,
                "chapter-list": [
                    {"time": 0.0, "title": "A - One"},
                    {"time": 180.0, "title": "B - Two"},
                    {"time": 360.0, "title": "C - Three"},
                ],
                "metadata": {},
                "pause": False,
                "idle-active": False,
                "playback-time": 190.0,
            }
        )
        reporter = RecordingReporter()
        session = LiveSession(mpv, reporter, allow_comments=False)
        await session.start()
        controls = session.build_control_callbacks()

        await controls.next_track()
        assert ("seek", 360.0, "absolute") in mpv.commands

        # >3s into track 2 restarts track 2
        await controls.previous_track()
        assert ("seek", 180.0, "absolute") in mpv.commands

        # <=3s into track 2 goes back to track 1
        await mpv.emit({"event": "property-change", "name": "playback-time", "data": 181.0})
        await controls.previous_track()
        assert ("seek", 0.0, "absolute") in mpv.commands

        # seek_relative and set_position clamp inside current track bounds
        await controls.set_position(500.0)
        assert ("seek", 360.0, "absolute") in mpv.commands

        await controls.seek_relative(-20.0)
        assert ("seek", 180.0, "absolute") in mpv.commands

        await controls.play()
        await controls.pause()
        await controls.play_pause()
        assert ("pause", False) in mpv.set_calls
        assert ("pause", True) in mpv.set_calls
        assert ("cycle", "pause") in mpv.commands

        await session.close()

    asyncio.run(run())


def test_jsonl_reporter_events():
    async def run() -> None:
        buf = io.StringIO()
        reporter = JsonlReporter(stream=buf)
        base = NowPlayingState(
            artist="Artist A",
            title="Track 1",
            album="Mix",
            track_index=0,
            track_count=2,
            duration_seconds=180.0,
            position_seconds=0.0,
            is_playing=True,
            session_id=1,
            seek_revision=0,
        )
        await reporter.start()
        await reporter.update(base)
        await reporter.update(base)  # No duplicate emit
        await reporter.update(NowPlayingState(**{**base.__dict__, "is_playing": False}))
        await reporter.update(
            NowPlayingState(**{**base.__dict__, "track_index": 1, "title": "Track 2"})
        )
        await reporter.clear()
        await reporter.clear()  # No duplicate cleared

        lines = [json.loads(line) for line in buf.getvalue().splitlines()]
        assert [item["event"] for item in lines] == [
            "track_changed",
            "state_changed",
            "track_changed",
            "cleared",
        ]
        assert lines[0]["track_number"] == 1
        assert lines[2]["title"] == "Track 2"

    asyncio.run(run())


def test_live_session_video_switch_clears_stale_metadata_and_defers_comments():
    async def run() -> None:
        mpv = FakeMpvClient(
            {
                "path": "https://www.youtube.com/watch?v=mixaaaa",
                "media-title": "Mix A",
                "duration": 600.0,
                "chapter-list": [
                    {"time": 0.0, "title": "Artist A1 - Song A1"},
                    {"time": 180.0, "title": "Artist A2 - Song A2"},
                ],
                "metadata": {},
                "pause": False,
                "idle-active": False,
                "playback-time": 10.0,
            }
        )
        reporter = RecordingReporter()
        comment_calls: list[str] = []

        def fake_fetch(url: str, max_comments: int) -> dict[str, Any]:
            comment_calls.append(url)
            return {
                "title": "Mix B",
                "comments": [
                    {
                        "text": (
                            "00:00 Artist B1 - Song B1\n"
                            "03:00 Artist B2 - Song B2\n"
                            "06:00 Artist B3 - Song B3\n"
                        )
                    }
                ],
            }

        session = LiveSession(mpv, reporter, comment_fetcher=fake_fetch)
        await session.start()
        assert len(reporter.updates) == 1
        assert reporter.updates[0].album == "Mix A"
        clears_before = reporter.clears

        # Switching path must clear Mix A without reusing stale metadata or fetching comments yet
        mpv.props.update(
            {
                "path": "https://www.youtube.com/watch?v=mixbbbb",
                "media-title": "Mix B",
                "duration": 540.0,
                "chapter-list": [],
                "metadata": {"ytdl_description": "No timestamps."},
                "playback-time": 0.0,
            }
        )
        await mpv.emit(
            {
                "event": "property-change",
                "name": "path",
                "data": "https://www.youtube.com/watch?v=mixbbbb",
            }
        )
        await asyncio.sleep(0.02)
        assert reporter.clears == clears_before + 1
        assert len(reporter.updates) == 1
        assert comment_calls == []

        # Early metadata/chapter property changes before file-loaded must not launch comments
        await mpv.emit(
            {
                "event": "property-change",
                "name": "metadata",
                "data": {"ytdl_description": "Still no timestamps."},
            }
        )
        await asyncio.sleep(0.02)
        assert comment_calls == []

        # Once file-loaded fires, fresh snapshot loads and comment fallback resolves Mix B
        await mpv.emit({"event": "file-loaded"})
        for _ in range(20):
            if len(reporter.updates) >= 2:
                break
            await asyncio.sleep(0.01)

        assert comment_calls == ["https://www.youtube.com/watch?v=mixbbbb"]
        assert len(reporter.updates) == 2
        assert reporter.updates[1].album == "Mix B"
        assert reporter.updates[1].artist == "Artist B1"
        assert reporter.updates[1].title == "Song B1"

        await session.close()

    asyncio.run(run())


def _start_mock_mpv_server(
    sock_path: str, props: dict[str, Any], writers: list[asyncio.StreamWriter]
):
    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        try:
            while raw := await reader.readline():
                req = json.loads(raw.decode("utf-8"))
                cmd = req["command"]
                rid = req["request_id"]
                if cmd[0] == "observe_property":
                    obs_id, prop_name = cmd[1], cmd[2]
                    reply = {"request_id": rid, "error": "success", "data": None}
                    writer.write((json.dumps(reply) + "\n").encode("utf-8"))
                    if prop_name in props and props[prop_name] is not None:
                        evt = {
                            "event": "property-change",
                            "id": obs_id,
                            "name": prop_name,
                            "data": props[prop_name],
                        }
                        writer.write((json.dumps(evt) + "\n").encode("utf-8"))
                elif cmd[0] == "get_property":
                    val = props.get(cmd[1])
                    if val is None:
                        reply = {"request_id": rid, "error": "property unavailable"}
                    else:
                        reply = {"request_id": rid, "error": "success", "data": val}
                    writer.write((json.dumps(reply) + "\n").encode("utf-8"))
                elif cmd[0] == "set_property":
                    props[cmd[1]] = cmd[2]
                    reply = {"request_id": rid, "error": "success", "data": None}
                    writer.write((json.dumps(reply) + "\n").encode("utf-8"))
                else:
                    reply = {"request_id": rid, "error": "success", "data": None}
                    writer.write((json.dumps(reply) + "\n").encode("utf-8"))
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    return asyncio.start_unix_server(handle_client, path=sock_path)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix domain socket test")
def test_live_session_real_ipc_already_playing_chapters_emits_immediately(tmp_path: Path):
    async def run() -> None:
        sock_path = str(tmp_path / "chapters.sock")
        props: dict[str, Any] = {
            "path": "https://www.youtube.com/watch?v=chaptermix",
            "media-title": "Chapter Mix",
            "duration": 600.0,
            "chapter-list": [
                {"time": 0.0, "title": "Artist A - Track 1"},
                {"time": 180.0, "title": "Artist B - Track 2"},
                {"time": 360.0, "title": "Artist C - Track 3"},
            ],
            "metadata": {},
            "pause": False,
            "idle-active": False,
            "playback-time": 15.0,
        }
        writers: list[asyncio.StreamWriter] = []
        server = await _start_mock_mpv_server(sock_path, props, writers)
        async with server:
            ipc = MpvIpcClient(sock_path)
            buf = io.StringIO()
            reporter = JsonlReporter(stream=buf)
            session = LiveSession(ipc, reporter, allow_comments=False)
            await ipc.connect(timeout=2.0)
            try:
                await asyncio.wait_for(session.start(), timeout=1.5)

                lines = [json.loads(line) for line in buf.getvalue().splitlines()]
                assert len(lines) >= 1
                assert lines[0]["event"] == "track_changed"
                assert lines[0]["artist"] == "Artist A"
                assert lines[0]["title"] == "Track 1"
                assert lines[0]["position"] == 15.0
            finally:
                await session.close()
                await ipc.close()

    asyncio.run(run())


@pytest.mark.skipif(sys.platform == "win32", reason="Unix domain socket test")
def test_live_session_real_ipc_defers_comments_while_loading_and_handles_file_loaded(
    tmp_path: Path,
):
    async def run() -> None:
        sock_path = str(tmp_path / "loading.sock")
        props: dict[str, Any] = {
            "path": "https://www.youtube.com/watch?v=loadingmix",
            "media-title": "Loading Mix",
            "duration": None,
            "chapter-list": [],
            "metadata": {},
            "pause": False,
            "idle-active": False,
            "playback-time": None,
        }
        writers: list[asyncio.StreamWriter] = []
        comment_calls: list[str] = []

        def fake_fetch(url: str, max_comments: int) -> dict[str, Any]:
            comment_calls.append(url)
            return {
                "title": "Loading Mix",
                "comments": [
                    {
                        "text": (
                            "00:00 DJ One - Alpha\n03:00 DJ Two - Beta\n06:00 DJ Three - Gamma\n"
                        )
                    }
                ],
            }

        server = await _start_mock_mpv_server(sock_path, props, writers)
        async with server:
            ipc = MpvIpcClient(sock_path)
            buf = io.StringIO()
            reporter = JsonlReporter(stream=buf)
            session = LiveSession(ipc, reporter, comment_fetcher=fake_fetch)
            await ipc.connect(timeout=2.0)
            try:
                await asyncio.wait_for(session.start(), timeout=1.5)
                await asyncio.sleep(0.05)

                assert comment_calls == []
                assert buf.getvalue() == ""

                props.update(
                    {
                        "duration": 600.0,
                        "playback-time": 20.0,
                        "chapter-list": [],
                        "metadata": {"ytdl_description": "No timestamps"},
                    }
                )
                writer = writers[0]
                writer.write((json.dumps({"event": "file-loaded"}) + "\n").encode("utf-8"))
                await writer.drain()

                for _ in range(50):
                    if buf.getvalue():
                        break
                    await asyncio.sleep(0.02)

                assert comment_calls == ["https://www.youtube.com/watch?v=loadingmix"]
                lines = [json.loads(line) for line in buf.getvalue().splitlines()]
                assert len(lines) >= 1
                assert lines[0]["event"] == "track_changed"
                assert lines[0]["artist"] == "DJ One"
                assert lines[0]["title"] == "Alpha"

                # Verify IPC loop remained responsive after file-loaded
                assert await asyncio.wait_for(ipc.get_property("duration"), timeout=1.0) == 600.0
            finally:
                await session.close()
                await ipc.close()

    asyncio.run(run())


def test_live_session_close_does_not_hang_on_slow_comment_fetch():
    started = threading.Event()

    def slow_fetch(url: str, max_comments: int) -> dict[str, Any] | None:
        started.set()
        threading.Event().wait(5.0)
        return None

    async def run() -> None:
        mpv = FakeMpvClient(
            {
                "path": "https://www.youtube.com/watch?v=slowmix",
                "media-title": "Slow Mix",
                "duration": 600.0,
                "chapter-list": [],
                "metadata": {"ytdl_description": "No timestamps."},
                "pause": False,
                "idle-active": False,
                "playback-time": 0.0,
            }
        )
        reporter = RecordingReporter()
        session = LiveSession(mpv, reporter, comment_fetcher=slow_fetch)
        await session.start()
        for _ in range(50):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        await session.close()

    t0 = time.monotonic()
    asyncio.run(run())
    assert time.monotonic() - t0 < 1.0


def test_live_session_emits_diagnostics():
    async def run() -> None:
        # Case 1: no local tracklist and comments lack a 3-timestamp tracklist
        diags: list[Diagnostic] = []
        mpv = FakeMpvClient(
            {
                "path": "https://www.youtube.com/watch?v=notlmix",
                "media-title": "No Tracklist Mix",
                "duration": 7200.0,
                "chapter-list": [],
                "metadata": {"ytdl_description": "Promo text only."},
                "pause": False,
                "idle-active": False,
                "playback-time": 0.0,
            }
        )
        reporter = RecordingReporter()

        def no_tracklist_fetch(url: str, max_comments: int) -> dict[str, Any]:
            return {
                "title": "No Tracklist Mix",
                "comments": [{"text": "11:04 rave all night - dj ip"}],
            }

        session = LiveSession(
            mpv,
            reporter,
            comment_fetcher=no_tracklist_fetch,
            on_diagnostic=diags.append,
        )
        await session.start()
        for _ in range(50):
            if any(d.severity == Severity.WARNING for d in diags):
                break
            await asyncio.sleep(0.01)

        assert any(d.severity == Severity.INFO and "fetching up to" in d.message for d in diags)
        assert any(
            d.severity == Severity.WARNING and "no comment had enough timestamps" in d.message
            for d in diags
        )
        await session.close()

        # Case 2: resolved mix starting at 00:12 with missing artist and playback at 0.0
        diags2: list[Diagnostic] = []
        mpv2 = FakeMpvClient(
            {
                "path": "https://www.youtube.com/watch?v=warnmix",
                "media-title": "Warn Mix",
                "duration": 600.0,
                "chapter-list": [
                    {"time": 12.0, "title": "Intro Without Separator"},
                    {"time": 180.0, "title": "Artist B - Track 2"},
                ],
                "metadata": {},
                "pause": False,
                "idle-active": False,
                "playback-time": 0.0,
            }
        )
        session2 = LiveSession(
            mpv2,
            RecordingReporter(),
            allow_comments=False,
            on_diagnostic=diags2.append,
        )
        await session2.start()
        assert any(d.severity == Severity.INFO and "Resolved 2 tracks" in d.message for d in diags2)
        assert any(
            d.severity == Severity.WARNING
            and d.track_index == 1
            and "Could not determine artist" in d.message
            for d in diags2
        )
        assert any(d.severity == Severity.INFO and "before track 1" in d.message for d in diags2)
        await session2.close()

    asyncio.run(run())
