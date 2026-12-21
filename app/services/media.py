import asyncio
import json
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict


class MediaError(Exception):
    pass


class WordSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    start: float
    end: float


class TranscriptionProvider(Protocol):
    async def transcribe(self, path: Path) -> list[WordSegment]: ...


class FasterWhisperProvider:
    def __init__(self, model_size: str = "small", device: str = "cpu"):
        self.model_size = model_size
        self.device = device

    async def transcribe(self, path: Path) -> list[WordSegment]:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise MediaError("Install the optional media dependencies to enable transcription") from exc

        def run():
            model = WhisperModel(
                self.model_size,
                device=self.device,
                compute_type="int8" if self.device == "cpu" else "float16",
            )
            segments, _ = model.transcribe(
                str(path), word_timestamps=True, vad_filter=True
            )
            words = []
            for segment in segments:
                for word in segment.words or []:
                    if word.start is not None and word.end is not None:
                        words.append(
                            WordSegment(text=word.word, start=word.start, end=word.end)
                        )
            return words

        return await asyncio.to_thread(run)


async def probe_media(path: Path, timeout_seconds: int = 30) -> dict:
    if not path.is_file():
        raise MediaError("Media file does not exist")
    try:
        process = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,width,height,codec_name",
            "-of",
            "json",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
    except FileNotFoundError as exc:
        raise MediaError("ffprobe is not installed on this worker") from exc
    except TimeoutError as exc:
        raise MediaError("Media probe timed out") from exc
    if process.returncode:
        raise MediaError(f"Media probe failed: {stderr.decode(errors='replace')[:300]}")
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise MediaError("ffprobe returned invalid JSON") from exc


def ffmpeg_vertical_command(input_path: Path, output_path: Path) -> list[str]:
    """Return a shell-free FFmpeg command for a normalized vertical H.264/AAC deliverable."""
    return [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-i",
        str(input_path),
        "-vf",
        "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-af",
        "loudnorm",
        str(output_path),
    ]


async def render_media(command: list[str], timeout_seconds: int = 600) -> None:
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
    except FileNotFoundError as exc:
        raise MediaError("FFmpeg is not installed on this worker") from exc
    except TimeoutError as exc:
        raise MediaError("Media rendering timed out") from exc
    if process.returncode:
        raise MediaError(f"Media render failed: {stderr.decode(errors='replace')[-500:]}")
