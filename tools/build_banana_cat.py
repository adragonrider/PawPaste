"""Convert the supplied banana-cat green-screen clip into runtime frames."""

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
OUTPUT = PROJECT / "assets" / "banana_cat" / "front"
FRAME_RATE = 30
CANVAS_SIZE = (210, 190)
SUBJECT_LONG_EDGE = 120


def ffmpeg_executable() -> str:
    sys.path.insert(0, str(VIDEO_TOOLS))
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def union_alpha_bounds(paths: list[Path]) -> tuple[int, int, int, int]:
    union: tuple[int, int, int, int] | None = None
    for path in paths:
        with Image.open(path) as image:
            alpha = image.convert("RGBA").getchannel("A")
            bounds = alpha.point(lambda value: 255 if value >= 12 else 0).getbbox()
        if not bounds:
            continue
        union = bounds if union is None else (
            min(union[0], bounds[0]),
            min(union[1], bounds[1]),
            max(union[2], bounds[2]),
            max(union[3], bounds[3]),
        )
    if union is None:
        raise RuntimeError("No subject found after chroma keying")
    return union


def convert(video: Path) -> int:
    if not video.is_file():
        raise SystemExit(f"Video does not exist: {video}")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for path in OUTPUT.glob("front_*.png"):
        path.unlink()

    temp_dir = Path(tempfile.mkdtemp(prefix="pawpaste-banana-"))
    try:
        subprocess.run(
            [
                ffmpeg_executable(), "-y", "-hide_banner", "-loglevel", "error",
                "-i", str(video),
                "-vf",
                (
                    f"fps={FRAME_RATE},"
                    "chromakey=0x00FF00:0.24:0.09,"
                    "scale=480:-1:flags=lanczos,format=rgba"
                ),
                str(temp_dir / "raw_%04d.png"),
            ],
            check=True,
        )
        raw_frames = sorted(temp_dir.glob("raw_*.png"))
        left, top, right, bottom = union_alpha_bounds(raw_frames)
        subject_w, subject_h = right - left, bottom - top
        left, top = max(0, left - 4), max(0, top - 4)
        right, bottom = min(480, right + 4), min(270, bottom + 4)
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
                alpha = subject.getchannel("A").point(
                    lambda value: 255 if value >= 96 else 0
                )
                subject.putalpha(alpha)
                canvas = Image.new("RGBA", CANVAS_SIZE, (0, 0, 0, 0))
                canvas.alpha_composite(
                    subject,
                    ((CANVAS_SIZE[0] - size[0]) // 2, CANVAS_SIZE[1] - size[1]),
                )
                canvas.save(OUTPUT / f"front_{index:04d}.png", optimize=True)
        return len(raw_frames)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path)
    args = parser.parse_args()
    count = convert(args.video.resolve())
    print(f"Generated {count} banana-cat frames at {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
