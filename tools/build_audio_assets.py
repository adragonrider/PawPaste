"""Extract lightweight PCM WAV tracks used by PawPaste animations."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


PROJECT = Path(__file__).resolve().parents[1]
VIDEO_TOOLS = PROJECT / ".video-tools"
OUTPUT = PROJECT / "assets" / "banana_cat" / "audio"


def ffmpeg_executable() -> str:
    sys.path.insert(0, str(VIDEO_TOOLS))
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def extract(source: Path, output: Path, start: float | None = None, duration: float | None = None) -> None:
    command = [ffmpeg_executable(), "-y", "-hide_banner", "-loglevel", "error"]
    if start is not None:
        command += ["-ss", str(start)]
    command += ["-i", str(source)]
    if duration is not None:
        command += ["-t", str(duration)]
    command += ["-vn", "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", str(output)]
    subprocess.run(command, check=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("sleep", type=Path)
    parser.add_argument("crying", type=Path)
    parser.add_argument("kiss", type=Path)
    parser.add_argument("vomit", type=Path)
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    extract(args.sleep, OUTPUT / "sleep.wav")
    extract(args.crying, OUTPUT / "crying.wav")
    # Runtime uses video frames 60..220 at 24 fps.
    extract(args.kiss, OUTPUT / "kiss.wav", start=60 / 24, duration=161 / 24)
    extract(args.vomit, OUTPUT / "vomit.wav")
    for path in sorted(OUTPUT.glob("*.wav")):
        print(f"{path.name}: {path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
