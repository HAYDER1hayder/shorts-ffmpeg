import os
import shutil
import subprocess
import tempfile
from typing import List, Optional

import requests
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI(title="Free FFmpeg Shorts Render Server", version="1.0.0")

API_SECRET = os.getenv("API_SECRET", "CHANGE_ME_STRONG_SECRET")


class ClipItem(BaseModel):
    video_url: str
    audio_url: Optional[str] = None


class RenderRequest(BaseModel):
    clips: List[ClipItem]
    clip_duration: float = 5.0
    width: int = 1080
    height: int = 1920
    fps: int = 30


def download_file(url: str, dest_path: str) -> None:
    headers = {"User-Agent": "Mozilla/5.0"}
    with requests.get(url, headers=headers, stream=True, allow_redirects=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 64):
                if chunk:
                    f.write(chunk)


def has_audio_stream(video_path: str) -> bool:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=codec_type",
        "-of", "csv=p=0",
        video_path,
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return bool(res.stdout.strip())


def run_ffmpeg(cmd: List[str]) -> None:
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg error: {result.stderr[-1000:]}")


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "ffmpeg-render-server"}


@app.post("/render")
def render_video(
    payload: RenderRequest,
    background_tasks: BackgroundTasks,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    if API_SECRET and x_api_key != API_SECRET:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")

    if not payload.clips:
        raise HTTPException(status_code=400, detail="clips list cannot be empty")

    work_dir = tempfile.mkdtemp(prefix="shorts_render_")
    background_tasks.add_task(shutil.rmtree, work_dir, True)

    try:
        normalized_paths = []
        vf_filter = (
            f"scale={payload.width}:{payload.height}:force_original_aspect_ratio=increase,"
            f"crop={payload.width}:{payload.height},fps={payload.fps},format=yuv420p"
        )

        for idx, clip in enumerate(payload.clips):
            raw_video = os.path.join(work_dir, f"raw_v_{idx}.mp4")
            download_file(clip.video_url, raw_video)

            norm_clip = os.path.join(work_dir, f"norm_{idx}.mp4")

            if clip.audio_url and clip.audio_url.strip():
                raw_audio = os.path.join(work_dir, f"raw_a_{idx}.mp3")
                download_file(clip.audio_url, raw_audio)
                cmd = [
                    "ffmpeg", "-y",
                    "-i", raw_video,
                    "-i", raw_audio,
                    "-t", str(payload.clip_duration),
                    "-vf", vf_filter,
                    "-map", "0:v:0",
                    "-map", "1:a:0",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                    "-shortest",
                    norm_clip,
                ]
            elif has_audio_stream(raw_video):
                # Keep built-in audio from video model (e.g., LTX-2.5 / Veo 3.1 / Kling 2.6)
                cmd = [
                    "ffmpeg", "-y",
                    "-i", raw_video,
                    "-t", str(payload.clip_duration),
                    "-vf", vf_filter,
                    "-map", "0:v:0",
                    "-map", "0:a:0",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                    norm_clip,
                ]
            else:
                # Add silent stereo track so concat never fails on silent clips
                cmd = [
                    "ffmpeg", "-y",
                    "-i", raw_video,
                    "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                    "-t", str(payload.clip_duration),
                    "-vf", vf_filter,
                    "-map", "0:v:0",
                    "-map", "1:a:0",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                    "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                    "-shortest",
                    norm_clip,
                ]

            run_ffmpeg(cmd)
            normalized_paths.append(norm_clip)

        concat_list = os.path.join(work_dir, "concat.txt")
        with open(concat_list, "w", encoding="utf-8") as f:
            for path in normalized_paths:
                f.write(f"file '{path}'\n")

        final_output = os.path.join(work_dir, "final_short.mp4")
        concat_cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", concat_list,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            final_output,
        ]
        run_ffmpeg(concat_cmd)

        return FileResponse(
            path=final_output,
            media_type="video/mp4",
            filename="final_short.mp4",
        )

    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
