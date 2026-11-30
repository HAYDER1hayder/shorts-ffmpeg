import os
import shutil
import subprocess
import tempfile
import urllib.request
from typing import List
from fastapi import FastAPI, Header, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()
API_SECRET = os.getenv("API_SECRET", "")


class Clip(BaseModel):
    video_url: str
    audio_url: str


class RenderRequest(BaseModel):
    clips: List[Clip]
    clip_duration: float = 5.0


def download_file(url: str, dest: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
        shutil.copyfileobj(resp, out)


@app.get("/health")
def health():
    return {"status": "ok", "service": "ffmpeg-render-server"}


@app.post("/render")
def render_video(
    req: RenderRequest,
    background_tasks: BackgroundTasks,
    x_api_key: str = Header(default=""),
):
    if API_SECRET and x_api_key != API_SECRET:
        raise HTTPException(status_code=401, detail="Invalid API key")

    tmpdir = tempfile.mkdtemp()
    try:
        processed_files = []
        dur = str(req.clip_duration)

        for i, clip in enumerate(req.clips):
            raw_v = os.path.join(tmpdir, f"v_{i}.mp4")
            raw_a = os.path.join(tmpdir, f"a_{i}.mp3")
            out_c = os.path.join(tmpdir, f"c_{i}.mp4")

            download_file(clip.video_url, raw_v)
            download_file(clip.audio_url, raw_a)

            cmd = [
                "ffmpeg", "-y", "-threads", "1",
                "-i", raw_v, "-i", raw_a,
                "-t", dur,
                "-vf", "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,fps=30",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
                "-map", "0:v:0", "-map", "1:a:0",
                "-shortest", out_c,
            ]
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            os.remove(raw_v)
            os.remove(raw_a)
            processed_files.append(out_c)

        list_path = os.path.join(tmpdir, "list.txt")
        with open(list_path, "w") as f:
            for p in processed_files:
                f.write(f"file '{p}'\n")

        final_path = os.path.join(tmpdir, "final.mp4")
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy", final_path],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        background_tasks.add_task(shutil.rmtree, tmpdir, True)
        return FileResponse(final_path, media_type="video/mp4", filename="final.mp4")

    except Exception as e:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(e))
