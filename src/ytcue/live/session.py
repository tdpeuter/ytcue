"""Live session engine linking mpv playback state to a now-playing reporter."""

import asyncio
import contextlib
import re
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlparse

from ytcue.core.comments import find_tracklist_comment
from ytcue.core.diagnostics import Diagnostic, DiagnosticCallback, Severity, diagnose_mix
from ytcue.core.models import Mix, Track
from ytcue.core.parser import parse_lines
from ytcue.core.tracklist import (
    MIN_MIX_TRACKS,
    build_mix_from_lines,
    resolve_local_tracklist,
    track_at_time,
)
from ytcue.core.youtube import COMMENT_FETCH_TIMEOUT, fetch_video_info
from ytcue.live.ipc import MpvClientProtocol, MpvIpcError
from ytcue.live.reporters.base import ControlCallbacks, NowPlayingState, Reporter

_SEEK_JUMP_THRESHOLD = 2.5
_PREVIOUS_TRACK_RESTART_SECONDS = 3.0
_DEFAULT_ART_URL_TEMPLATE = "https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
_YTDL_PREFIX = "ytdl://"
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")

_OBSERVED_PROPERTIES: list[tuple[int, str]] = [
    (1, "path"),
    (2, "media-title"),
    (3, "duration"),
    (4, "chapter-list"),
    (5, "metadata"),
    (6, "pause"),
    (7, "idle-active"),
    (8, "playback-time"),
]

CommentFetcher = Callable[[str, int], dict[str, Any] | None]


def normalize_youtube_url(path: str) -> str:
    """Strips an optional ytdl:// prefix from an mpv path."""
    if path.startswith(_YTDL_PREFIX):
        return path[len(_YTDL_PREFIX) :]
    return path


def extract_youtube_video_id(path: str | None) -> str | None:
    """Extracts the video ID from supported YouTube watch or short URLs."""
    if not path:
        return None
    normalized = normalize_youtube_url(path.strip())
    parsed = urlparse(normalized)
    host = parsed.netloc.lower()
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
        if parsed.path == "/watch":
            video_ids = parse_qs(parsed.query).get("v")
            if video_ids and _VIDEO_ID_RE.match(video_ids[0]):
                return video_ids[0]
        elif parsed.path.startswith("/live/"):
            candidate = parsed.path[len("/live/") :].split("/")[0]
            if candidate and _VIDEO_ID_RE.match(candidate):
                return candidate
    elif host in ("youtu.be", "www.youtu.be"):
        candidate = parsed.path.lstrip("/").split("/")[0]
        if candidate and _VIDEO_ID_RE.match(candidate):
            return candidate
    return None


def is_youtube_url(path: str | None) -> bool:
    """Returns True if path points to a supported YouTube video URL."""
    return extract_youtube_video_id(path) is not None


def youtube_thumbnail_url(path: str | None) -> str | None:
    """Builds the standard YouTube thumbnail URL without an extra network call."""
    video_id = extract_youtube_video_id(path)
    if not video_id:
        return None
    return _DEFAULT_ART_URL_TEMPLATE.format(video_id=video_id)


def _extract_description(metadata: Any) -> str:
    if not isinstance(metadata, dict):
        return ""
    for key, value in metadata.items():
        if isinstance(key, str) and key.lower() == "ytdl_description":
            return value if isinstance(value, str) else ""
    return ""


def _chapter_signature(chapters: Any) -> list[tuple[float, str]]:
    if not isinstance(chapters, list):
        return []
    signature: list[tuple[float, str]] = []
    for entry in chapters:
        if not isinstance(entry, dict):
            continue
        raw_time = entry.get("time")
        title = entry.get("title")
        if isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)):
            continue
        if not isinstance(title, str):
            continue
        signature.append((round(float(raw_time), 3), title.strip()))
    return signature


def _format_chapter_title(track: Track) -> str:
    if track.artist:
        return f"{track.artist} - {track.title}"
    return track.title


def _build_mpv_chapters(tracks: list[Track]) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    for track in tracks:
        chapters.append(
            {
                "title": _format_chapter_title(track),
                "time": float(track.start_seconds or 0.0),
            }
        )
    return chapters


def _resolve_future_val(future: asyncio.Future[Any], value: Any) -> None:
    if not future.done():
        future.set_result(value)


def _resolve_future_exc(future: asyncio.Future[Any], exc: BaseException) -> None:
    if not future.done():
        future.set_exception(exc)


def _run_in_daemon_thread(fn: Callable[..., Any], *args: Any) -> asyncio.Future[Any]:
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    def target() -> None:
        try:
            result = fn(*args)
        except BaseException as exc:
            if not loop.is_closed():
                loop.call_soon_threadsafe(_resolve_future_exc, future, exc)
        else:
            if not loop.is_closed():
                loop.call_soon_threadsafe(_resolve_future_val, future, result)

    thread = threading.Thread(target=target, name="ytcue-comment-fetch", daemon=True)
    thread.start()
    return future


def _default_comment_fetcher(url: str, max_comments: int) -> dict[str, Any] | None:
    return fetch_video_info(url, get_comments=True, max_comments=max_comments)


class LiveSession:
    """Tracks mpv playback state and reports resolved multi-track mixes to a Reporter."""

    def __init__(
        self,
        ipc: MpvClientProtocol,
        reporter: Reporter,
        *,
        format_guess: str = "auto",
        extract_feat: bool = False,
        allow_comments: bool = True,
        max_comments: int = 100,
        show_osd: bool = True,
        comment_timeout: float = COMMENT_FETCH_TIMEOUT,
        comment_fetcher: CommentFetcher | None = None,
        on_diagnostic: DiagnosticCallback | None = None,
    ) -> None:
        self._ipc = ipc
        self._reporter = reporter
        self._format_guess = format_guess
        self._extract_feat = extract_feat
        self._allow_comments = allow_comments
        self._max_comments = max_comments
        self._show_osd = show_osd
        self._comment_timeout = comment_timeout
        self._comment_fetcher: CommentFetcher = comment_fetcher or _default_comment_fetcher
        self._on_diagnostic = on_diagnostic

        self._path: str | None = None
        self._media_title: str | None = None
        self._duration: float | None = None
        self._chapters: list[dict[str, Any]] = []
        self._metadata: dict[str, Any] = {}
        self._paused: bool = False
        self._idle_active: bool = False
        self._playback_time: float = 0.0
        self._last_time_monotonic: float | None = None
        self._media_loaded: bool = False
        self._state_lock = asyncio.Lock()

        self._generation = 0
        self._session_id = 0
        self._seek_revision = 0
        self._mix: Mix | None = None
        self._mix_signature: tuple[tuple[float, str, str], ...] | None = None
        self._active_track_index: int | None = None
        self._injected_chapter_sig: list[tuple[float, str]] | None = None
        self._comment_task: asyncio.Task[None] | None = None
        self._comments_attempted_gen: int | None = None
        self._warned_before_first_track: bool = False

    def _emit_diagnostic(
        self, severity: Severity, message: str, track_index: int | None = None
    ) -> None:
        if self._on_diagnostic is None:
            return
        with contextlib.suppress(Exception):
            self._on_diagnostic(
                Diagnostic(severity=severity, message=message, track_index=track_index)
            )

    def build_control_callbacks(self) -> ControlCallbacks:
        """Builds callbacks forwarding OS media controls back to mpv."""
        return ControlCallbacks(
            play=self._control_play,
            pause=self._control_pause,
            play_pause=self._control_play_pause,
            next_track=self._control_next,
            previous_track=self._control_previous,
            seek_relative=self._control_seek_relative,
            set_position=self._control_set_position,
        )

    async def start(self) -> None:
        """Subscribes to mpv events/properties and resolves the currently loaded item."""
        async with self._state_lock:
            self._ipc.on_event(self._handle_event)
            for observer_id, prop_name in _OBSERVED_PROPERTIES:
                await self._ipc.observe_property(observer_id, prop_name)
            await self._fetch_initial_snapshot()
            if self._path and not is_youtube_url(self._path) and not self._idle_active:
                self._emit_diagnostic(Severity.INFO, f"Skipping non-YouTube media: {self._path}")
            elif is_youtube_url(self._path) and not self._media_loaded:
                self._emit_diagnostic(
                    Severity.INFO, f"Waiting for mpv to finish loading {self._path}..."
                )
            await self._resolve_current_media(
                allow_comment_fetch=bool(self._path) and self._media_loaded
            )

    async def close(self) -> None:
        """Cancels any in-flight background work and clears the reporter."""
        await self._cancel_comment_task()
        async with self._state_lock:
            await self._reporter.clear()

    async def _safe_get_property(self, name: str, default: Any = None) -> Any:
        try:
            return await self._ipc.get_property(name)
        except MpvIpcError:
            return default

    async def _fetch_initial_snapshot(self) -> None:
        path = await self._safe_get_property("path")
        self._path = path if isinstance(path, str) else None

        media_title = await self._safe_get_property("media-title")
        self._media_title = media_title if isinstance(media_title, str) else None

        duration = await self._safe_get_property("duration")
        self._duration = (
            float(duration)
            if isinstance(duration, (int, float)) and not isinstance(duration, bool)
            else None
        )

        chapters = await self._safe_get_property("chapter-list")
        self._chapters = chapters if isinstance(chapters, list) else []

        metadata = await self._safe_get_property("metadata")
        self._metadata = metadata if isinstance(metadata, dict) else {}

        paused = await self._safe_get_property("pause", False)
        self._paused = bool(paused)

        idle = await self._safe_get_property("idle-active", False)
        self._idle_active = bool(idle)

        playback_time = await self._safe_get_property("playback-time", None)
        playback_time_loaded = isinstance(playback_time, (int, float)) and not isinstance(
            playback_time, bool
        )
        if playback_time_loaded:
            self._playback_time = float(playback_time)
            self._last_time_monotonic = time.monotonic()
        else:
            self._playback_time = 0.0
            self._last_time_monotonic = None
        self._media_loaded = self._duration is not None or playback_time_loaded

    async def _cancel_comment_task(self) -> None:
        task = self._comment_task
        self._comment_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _reset_mix(self) -> None:
        self._mix = None
        self._mix_signature = None
        self._active_track_index = None
        self._injected_chapter_sig = None
        await self._reporter.clear()

    async def _begin_new_media(self) -> None:
        self._generation += 1
        self._comments_attempted_gen = None
        await self._cancel_comment_task()
        await self._reset_mix()

    async def _handle_event(self, message: dict[str, Any]) -> None:
        async with self._state_lock:
            event = message.get("event")
            if event == "property-change":
                await self._handle_property_change(message.get("name"), message.get("data"))
            elif event == "file-loaded":
                await self._handle_file_loaded()
            elif event == "seek":
                self._seek_revision += 1
                await self._sync_playback_state(force_update=True)
            elif event in ("end-file", "shutdown"):
                self._generation += 1
                await self._cancel_comment_task()
                await self._reset_mix()

    async def _handle_file_loaded(self) -> None:
        await self._fetch_initial_snapshot()
        await self._begin_new_media()
        if self._path and not is_youtube_url(self._path) and not self._idle_active:
            self._emit_diagnostic(Severity.INFO, f"Skipping non-YouTube media: {self._path}")
        await self._resolve_current_media(allow_comment_fetch=True)

    async def _handle_property_change(self, name: Any, data: Any) -> None:
        if name == "path":
            new_path = data if isinstance(data, str) else None
            if new_path != self._path:
                self._path = new_path
                self._media_title = None
                self._duration = None
                self._chapters = []
                self._metadata = {}
                await self._begin_new_media()
        elif name == "media-title":
            new_title = data if isinstance(data, str) else None
            if new_title != self._media_title:
                self._media_title = new_title
                if self._mix is not None and self._media_title:
                    self._mix.title = self._media_title
                    await self._sync_playback_state(force_update=True)
        elif name == "duration":
            new_duration = (
                float(data)
                if isinstance(data, (int, float)) and not isinstance(data, bool)
                else None
            )
            if new_duration != self._duration:
                self._duration = new_duration
                if is_youtube_url(self._path):
                    await self._resolve_current_media(allow_comment_fetch=False)
        elif name == "chapter-list":
            incoming = data if isinstance(data, list) else []
            if (
                self._injected_chapter_sig is not None
                and _chapter_signature(incoming) == self._injected_chapter_sig
            ):
                return
            self._chapters = incoming
            if is_youtube_url(self._path):
                await self._resolve_current_media(allow_comment_fetch=False)
        elif name == "metadata":
            self._metadata = data if isinstance(data, dict) else {}
            if is_youtube_url(self._path):
                await self._resolve_current_media(allow_comment_fetch=False)
        elif name == "pause":
            new_paused = bool(data)
            if new_paused != self._paused:
                self._paused = new_paused
                self._last_time_monotonic = time.monotonic()
                await self._sync_playback_state(force_update=True)
        elif name == "idle-active":
            self._idle_active = bool(data)
            if self._idle_active:
                self._generation += 1
                await self._cancel_comment_task()
                await self._reset_mix()
        elif name == "playback-time":
            if isinstance(data, (int, float)) and not isinstance(data, bool):
                new_pos = float(data)
                now = time.monotonic()
                jumped = False
                if self._last_time_monotonic is not None and not self._paused:
                    expected = self._playback_time + (now - self._last_time_monotonic)
                    if abs(new_pos - expected) > _SEEK_JUMP_THRESHOLD:
                        jumped = True
                self._playback_time = new_pos
                self._last_time_monotonic = now
                if jumped:
                    self._seek_revision += 1
                await self._sync_playback_state(force_update=jumped)

    async def _resolve_current_media(self, *, allow_comment_fetch: bool) -> None:
        if self._idle_active or not is_youtube_url(self._path):
            await self._reset_mix()
            return

        assert self._path is not None
        normalized_url = normalize_youtube_url(self._path)
        description = _extract_description(self._metadata)
        mix = resolve_local_tracklist(
            self._chapters,
            description,
            title=self._media_title,
            duration_seconds=self._duration,
            url=normalized_url,
            thumbnail=youtube_thumbnail_url(normalized_url),
            format_guess=self._format_guess,
            extract_feat=self._extract_feat,
        )
        if mix is not None:
            await self._cancel_comment_task()
            await self._activate_mix(mix)
            return

        if allow_comment_fetch:
            chapter_count = len(self._chapters)
            desc_ts = len(parse_lines(description.splitlines())) if description else 0
            if (
                self._allow_comments
                and self._mix is None
                and self._comments_attempted_gen != self._generation
            ):
                self._emit_diagnostic(
                    Severity.INFO,
                    f"No multi-track list in chapters ({chapter_count}) or description "
                    f"({desc_ts} timestamps); fetching up to {self._max_comments} comments...",
                )
                self._comments_attempted_gen = self._generation
                generation = self._generation
                self._comment_task = asyncio.create_task(
                    self._fetch_comments_and_activate(
                        generation=generation,
                        url=normalized_url,
                        title=self._media_title,
                        duration=self._duration,
                        thumbnail=youtube_thumbnail_url(normalized_url),
                    )
                )
                return
            if not self._allow_comments and self._mix is None:
                self._emit_diagnostic(
                    Severity.WARNING,
                    f"No multi-track list in chapters ({chapter_count}) or description "
                    f"({desc_ts} timestamps); comment fallback is disabled.",
                )

        if self._comment_task is None or self._comment_task.done():
            await self._reset_mix()

    async def _fetch_comments_and_activate(
        self,
        *,
        generation: int,
        url: str,
        title: str | None,
        duration: float | None,
        thumbnail: str | None,
    ) -> None:
        try:
            comment_info = await asyncio.wait_for(
                _run_in_daemon_thread(self._comment_fetcher, url, self._max_comments),
                timeout=self._comment_timeout,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            self._emit_diagnostic(
                Severity.WARNING,
                f"Comment fetch timed out after {self._comment_timeout:g}s; staying silent.",
            )
            return
        except Exception as exc:
            self._emit_diagnostic(Severity.WARNING, f"Comment fetch failed: {exc}")
            return

        if not comment_info:
            self._emit_diagnostic(
                Severity.WARNING,
                "Could not fetch video comments from YouTube; staying silent.",
            )
            return

        resolved_title = title or comment_info.get("title")
        resolved_duration = duration
        raw_duration = comment_info.get("duration")
        if resolved_duration is None and isinstance(raw_duration, (int, float)):
            resolved_duration = float(raw_duration)
        resolved_thumbnail = thumbnail or comment_info.get("thumbnail")

        resolved_mix = resolve_local_tracklist(
            comment_info.get("chapters"),
            comment_info.get("description"),
            title=resolved_title,
            duration_seconds=resolved_duration,
            url=url,
            thumbnail=resolved_thumbnail,
            format_guess=self._format_guess,
            extract_feat=self._extract_feat,
        )
        if resolved_mix is None:
            comments = comment_info.get("comments") or []
            if not comments:
                self._emit_diagnostic(
                    Severity.WARNING,
                    "No comments returned for this video; staying silent.",
                )
                return
            tracklist = find_tracklist_comment(comments, self._max_comments)
            if not tracklist:
                scanned = min(len(comments), self._max_comments)
                self._emit_diagnostic(
                    Severity.WARNING,
                    f"Scanned {scanned} comments; no comment had enough timestamps "
                    "for a tracklist (minimum 3).",
                )
                return

            comment_mix = build_mix_from_lines(
                tracklist.splitlines(),
                format_guess=self._format_guess,
                extract_feat=self._extract_feat,
                title=resolved_title,
                duration_seconds=resolved_duration,
                url=url,
                thumbnail=resolved_thumbnail,
                source="comments",
            )
            if len(comment_mix.tracks) < MIN_MIX_TRACKS:
                self._emit_diagnostic(
                    Severity.WARNING,
                    f"Tracklist comment yielded fewer than {MIN_MIX_TRACKS} tracks; "
                    "staying silent.",
                )
                return
            resolved_mix = comment_mix

        async with self._state_lock:
            if generation != self._generation or self._mix is not None:
                return
            await self._activate_mix(resolved_mix)

    async def _activate_mix(self, mix: Mix) -> None:
        signature = tuple(
            (round(float(t.start_seconds or 0.0), 3), t.artist, t.title) for t in mix.tracks
        )
        if signature == self._mix_signature and self._mix is not None:
            self._mix.duration_seconds = mix.duration_seconds
            self._mix.tracks = mix.tracks
            await self._sync_playback_state(force_update=False)
            return

        self._mix = mix
        self._mix_signature = signature
        self._session_id += 1
        self._active_track_index = None
        self._warned_before_first_track = False

        self._emit_diagnostic(
            Severity.INFO,
            f"Resolved {len(mix.tracks)} tracks from {mix.source or 'tracklist'}.",
        )
        for diag in diagnose_mix(mix, audio_duration=self._duration):
            self._emit_diagnostic(diag.severity, diag.message, diag.track_index)

        mpv_chapters = _build_mpv_chapters(mix.tracks)
        target_sig = _chapter_signature(mpv_chapters)
        if _chapter_signature(self._chapters) != target_sig:
            self._injected_chapter_sig = target_sig
            with contextlib.suppress(MpvIpcError):
                await self._ipc.set_property("chapter-list", mpv_chapters)

        if self._show_osd:
            source_label = mix.source or "tracklist"
            with contextlib.suppress(MpvIpcError):
                await self._ipc.command(
                    "show-text",
                    f"ytcue: {len(mix.tracks)} tracks ({source_label})",
                    3000,
                )

        await self._sync_playback_state(force_update=True)

    async def _sync_playback_state(self, *, force_update: bool) -> None:
        if self._mix is None:
            return

        found = track_at_time(self._mix.tracks, self._playback_time)
        if found is None:
            if self._mix.tracks and not self._warned_before_first_track:
                self._warned_before_first_track = True
                self._emit_diagnostic(
                    Severity.INFO,
                    f"Playback is before track 1 ({self._mix.tracks[0].start_time_str}); "
                    "waiting to report.",
                )
            if self._active_track_index is not None:
                self._active_track_index = None
                await self._reporter.clear()
            return

        track_index, track = found
        track_changed = track_index != self._active_track_index
        if not track_changed and not force_update:
            return

        self._active_track_index = track_index
        start = float(track.start_seconds or 0.0)
        rel_pos = max(0.0, self._playback_time - start)
        if track.duration_seconds is not None:
            rel_pos = min(rel_pos, track.duration_seconds)

        state = NowPlayingState(
            artist=track.artist,
            title=track.title,
            album=self._mix.title or self._media_title or "YouTube Mix",
            track_index=track_index,
            track_count=len(self._mix.tracks),
            duration_seconds=track.duration_seconds,
            position_seconds=rel_pos,
            is_playing=not self._paused,
            art_url=self._mix.thumbnail,
            url=self._mix.url,
            session_id=self._session_id,
            seek_revision=self._seek_revision,
        )
        await self._reporter.update(state)

    def _current_track_bounds(self) -> tuple[int, float, float | None] | None:
        if self._mix is None or self._active_track_index is None:
            return None
        track = self._mix.tracks[self._active_track_index]
        start = float(track.start_seconds or 0.0)
        end = start + track.duration_seconds if track.duration_seconds is not None else None
        return self._active_track_index, start, end

    async def _control_play(self) -> None:
        with contextlib.suppress(MpvIpcError):
            await self._ipc.set_property("pause", False)

    async def _control_pause(self) -> None:
        with contextlib.suppress(MpvIpcError):
            await self._ipc.set_property("pause", True)

    async def _control_play_pause(self) -> None:
        with contextlib.suppress(MpvIpcError):
            await self._ipc.command("cycle", "pause")

    async def _control_next(self) -> None:
        with contextlib.suppress(MpvIpcError):
            if self._mix is not None and self._active_track_index is not None:
                next_idx = self._active_track_index + 1
                if next_idx < len(self._mix.tracks):
                    target = float(self._mix.tracks[next_idx].start_seconds or 0.0)
                    await self._ipc.command("seek", target, "absolute")
                    return
            await self._ipc.command("playlist-next", "weak")

    async def _control_previous(self) -> None:
        with contextlib.suppress(MpvIpcError):
            bounds = self._current_track_bounds()
            if self._mix is not None and bounds is not None:
                idx, start, _ = bounds
                if self._playback_time - start > _PREVIOUS_TRACK_RESTART_SECONDS:
                    await self._ipc.command("seek", start, "absolute")
                    return
                if idx > 0:
                    target = float(self._mix.tracks[idx - 1].start_seconds or 0.0)
                    await self._ipc.command("seek", target, "absolute")
                    return
            await self._ipc.command("playlist-prev", "weak")

    async def _control_seek_relative(self, delta_seconds: float) -> None:
        bounds = self._current_track_bounds()
        if bounds is None:
            return
        _, start, end = bounds
        target = max(start, self._playback_time + delta_seconds)
        if end is not None:
            target = min(target, end)
        with contextlib.suppress(MpvIpcError):
            await self._ipc.command("seek", target, "absolute")

    async def _control_set_position(self, track_position_seconds: float) -> None:
        bounds = self._current_track_bounds()
        if bounds is None:
            return
        _, start, end = bounds
        target = start + max(0.0, track_position_seconds)
        if end is not None:
            target = min(target, end)
        with contextlib.suppress(MpvIpcError):
            await self._ipc.command("seek", target, "absolute")
