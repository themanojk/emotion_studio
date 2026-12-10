"""YouTube identity and conservative decoded-audio equality (no perceptual deletions)."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from ..core.errors import UserError
from ..core.settings import get_settings

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
# Preserve channels, sample rate and full decoded precision: collapsing channels or downsampling
# can identify two meaningfully different recordings as equal. Only container/metadata is removed.
NORMALIZATION = "decoded-f32le-native-v1"


def youtube_id(value: str) -> str:
    """Accept only a single YouTube video, ignoring tracking and playback offsets."""
    value = value.strip()
    if VIDEO_ID.fullmatch(value):
        return value
    try:
        url = urlsplit(value)
        if url.scheme not in ("https", "http") or url.username or url.password or url.port:
            raise ValueError
        host = (url.hostname or "").lower()
        parts = url.path.strip("/").split("/")
        if host in ("youtu.be", "www.youtu.be") and len(parts) == 1:
            candidate = parts[0]
        elif host in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"):
            if url.path == "/watch":
                values = parse_qs(url.query).get("v", [])
                candidate = values[0] if len(values) == 1 else ""
            elif len(parts) == 2 and parts[0] in ("shorts", "embed", "live"):
                candidate = parts[1]
            else:
                candidate = ""
        elif (
            host in ("youtube-nocookie.com", "www.youtube-nocookie.com")
            and len(parts) == 2
            and parts[0] == "embed"
        ):
            candidate = parts[1]
        else:
            candidate = ""
        if VIDEO_ID.fullmatch(candidate):
            return candidate
    except ValueError:
        pass
    raise UserError("Provide one valid YouTube video URL or its 11-character video ID")


def youtube_clip_id(video_id: str, start_ms: int, end_ms: int) -> str:
    """Stable identity independent of labels, filenames and float formatting."""
    if not VIDEO_ID.fullmatch(video_id) or start_ms < 0 or end_ms <= start_ms:
        raise ValueError("Invalid video ID or clip interval")
    return f"youtube-{video_id}-{start_ms}-{end_ms}"


def normalized_sha256(path: Path) -> str:
    """Hash a versioned native-rate/channel PCM stream; never hash WAV/container metadata."""
    settings = get_settings()
    try:
        probe = subprocess.run(
            [
                settings.ffprobe_binary,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=sample_rate,channels,channel_layout",
                "-of",
                "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        streams = json.loads(probe.stdout)["streams"]
        if not streams:
            raise UserError("Recording has no audio stream")
        info = streams[0]
        info["channel_layout"] = info.get("channel_layout") or {1: "mono", 2: "stereo"}.get(
            info["channels"], "unknown"
        )
        header = (
            f"{NORMALIZATION}:{info['sample_rate']}:{info['channels']}:{info.get('channel_layout', '')}\0"
        )
        digest = hashlib.sha256(header.encode())
        with TemporaryDirectory() as folder:
            pcm = Path(folder) / "normalized.pcm"
            subprocess.run(
                [
                    settings.ffmpeg_binary,
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(path),
                    "-map",
                    "0:a:0",
                    "-vn",
                    "-c:a",
                    "pcm_f32le",
                    "-f",
                    "f32le",
                    str(pcm),
                ],
                check=True,
                capture_output=True,
                timeout=settings.media_timeout_seconds,
            )
            if pcm.stat().st_size == 0:
                raise UserError("Recording contains no decoded audio")
            with pcm.open("rb") as stream:
                while chunk := stream.read(1 << 20):
                    digest.update(chunk)
        return digest.hexdigest()
    except (OSError, subprocess.SubprocessError, KeyError, json.JSONDecodeError) as exc:
        raise UserError(
            "Could not normalize audio; install ffmpeg/ffprobe and supply a valid recording"
        ) from exc


def download_youtube(video_id: str, folder: Path) -> Path:
    """Download a rights-approved single video; no playlists, cookies or access-control bypass."""
    import sys

    settings = get_settings()
    try:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "yt_dlp",
                "--ignore-config",
                "--no-playlist",
                "--no-progress",
                "--no-warnings",
                "--max-filesize",
                str(settings.upload_max_bytes),
                "--socket-timeout",
                "30",
                "--retries",
                "2",
                "-f",
                "bestaudio/best",
                "-o",
                str(folder / "source.%(ext)s"),
                "--",
                f"https://www.youtube.com/watch?v={youtube_id(video_id)}",
            ],
            check=True,
            capture_output=True,
            timeout=settings.media_timeout_seconds,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise UserError("YouTube download failed; verify authorized access and retry") from exc
    files = [p for p in folder.glob("source.*") if p.suffix not in (".part", ".ytdl")]
    if len(files) != 1 or not 0 < files[0].stat().st_size <= settings.upload_max_bytes:
        raise UserError("Download did not produce one recording within the configured size limit")
    return files[0]


def snippet_bytes(path: Path, start_s: float, end_s: float) -> bytes:
    """Decode a bounded 16 kHz mono playback snippet without loading the ML stack."""
    settings = get_settings()
    try:
        result = subprocess.run(
            [
                settings.ffmpeg_binary,
                "-nostdin",
                "-v",
                "error",
                "-ss",
                str(start_s),
                "-i",
                str(path),
                "-t",
                str(end_s - start_s),
                "-map",
                "0:a:0",
                "-vn",
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                "-f",
                "wav",
                "pipe:1",
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise UserError("Could not decode the playback snippet; verify ffmpeg and source audio") from exc
