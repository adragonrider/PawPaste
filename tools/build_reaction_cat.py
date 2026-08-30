"""Convert a green-screen banana-cat reaction clip into normalized frames."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image


PROJECT = Path(__file__).resolve().parents[1]
VIDEO_TOOLS = PROJECT / ".video-tools"
CANVAS_SIZE = (210, 190)
SUBJECT_LONG_EDGE = 120


def ffmpeg_executable() -> str:
    sys.path.insert(0, str(VIDEO_TOOLS))
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def convert(video: Path, state: str, frame_rate: int) -> int:
    output = PROJECT / "assets" / "banana_cat" / state
    output.mkdir(parents=True, exist_ok=True)
    for path in output.glob(f"{state}_*.png"):
        path.unlink()
    temp_dir = Path(tempfile.mkdtemp(prefix=f"pawpaste-{state}-"))
    try:
        subprocess.run(
            [
                ffmpeg_executable(), "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(video), "-vf",
                f"fps={frame_rate},chromakey=0x00FF00:0.24:0.09,scale=480:-1:flags=lanczos,format=rgba",
                str(temp_dir / "raw_%04d.png"),
            ],
            check=True,
        )
        raw_frames = sorted(temp_dir.glob("raw_*.png"))
        bounds = []
        for path in raw_frames:
            with Image.open(path) as image:
                box = image.convert("RGBA").getchannel("A").point(
                    lambda value: 255 if value >= 12 else 0
                ).getbbox()
            if box:
                bounds.append(box)
        if not bounds:
            raise RuntimeError(f"No subject found in {video}")
        left = max(0, min(box[0] for box in bounds) - 4)
        top = max(0, min(box[1] for box in bounds) - 4)
        right = min(480, max(box[2] for box in bounds) + 4)
        bottom = min(270, max(box[3] for box in bounds) + 4)
        subject_w = max(box[2] for box in bounds) - min(box[0] for box in bounds)
        subject_h = max(box[3] for box in bounds) - min(box[1] for box in bounds)
        crop_w, crop_h = right - left, bottom - top
        scale = min(
            SUBJECT_LONG_EDGE / max(subject_w, subject_h),
            CANVAS_SIZE[0] / crop_w,
            CANVAS_SIZE[1] / crop_h,
        )
        size = (round(crop_w * scale), round(crop_h * scale))
        for index, raw_path in enumerate(raw_frames):
            with Image.open(raw_path) as raw:
                subject = raw.convert("RGBA").crop((left, top, right, bottom))
                subject = subject.resize(size, Image.Resampling.LANCZOS)
                subject.putalpha(subject.getchannel("A").point(
                    lambda value: 255 if value >= 96 else 0
                ))
                canvas = Image.new("RGBA", CANVAS_SIZE, (0, 0, 0, 0))
                canvas.alpha_composite(
                    subject,
                    ((CANVAS_SIZE[0] - size[0]) // 2, CANVAS_SIZE[1] - size[1]),
                )
                canvas.save(output / f"{state}_{index:04d}.png", optimize=True)
        return len(raw_frames)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    parser.add_argument("state", choices=("kiss", "vomit"))
    parser.add_argument("--fps", type=int, default=24)
    args = parser.parse_args()
    count = convert(args.video.resolve(), args.state, args.fps)
    print(f"Generated {count} {args.state} frames")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
