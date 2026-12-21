from pathlib import Path

from app.services.media import (
    MediaError,
    TranscriptionProvider,
    ffmpeg_vertical_command,
    probe_media,
    render_media,
)


class MediaProcessingWorker:
    def __init__(
        self,
        transcriber: TranscriptionProvider | None = None,
        max_duration_seconds: int = 7200,
    ):
        self.transcriber = transcriber
        self.max_duration_seconds = max_duration_seconds

    async def process(self, input_path: Path, output_path: Path) -> dict:
        probe = await probe_media(input_path)
        duration = float(probe.get("format", {}).get("duration") or 0)
        video_streams = [
            stream for stream in probe.get("streams", [])
            if stream.get("codec_type") == "video"
        ]
        if not video_streams:
            raise MediaError("Uploaded asset does not contain a video stream")
        if duration <= 0 or duration > self.max_duration_seconds:
            raise MediaError("Uploaded video duration is outside the configured limit")

        transcript = (
            await self.transcriber.transcribe(input_path) if self.transcriber else []
        )
        await render_media(ffmpeg_vertical_command(input_path, output_path))
        return {
            "duration_seconds": duration,
            "video": video_streams[0],
            "transcript_segments": [word.model_dump() for word in transcript],
            "output_path": str(output_path),
        }
