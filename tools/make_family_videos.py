"""Make the Videos tab's clips: the same portraits the clock's screens play.

The display nodes hold 120-pixel frames, which are a blur on a phone. This cuts
the same piece of the original recordings again at 480 pixels, with the same
crop and sepia, as ``<slug>.mp4`` plus a still ``<slug>.jpg``.

    pip install imageio-ffmpeg          # or have ffmpeg on the PATH
    python tools/make_family_videos.py <folder of Name.MOV files> <output folder>

Then copy the output to ``var/family-videos/`` in the clock's checkout on the
Pi. No restart is needed.

These are home videos and this repository is public: never commit either
folder. Sound and metadata (phones record where a video was filmed) are left out.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

SIZE = 480


class Clip(NamedTuple):
    """Which piece of a recording the screens play, in seconds and source pixels."""

    start: float
    seconds: float
    x: int
    y: int
    crop: int
    gamma: float
    brightness: float
    still: float  # seconds into the clip, facing the camera


#: Recovered by matching data/<person>/video.bin against the recordings.
CLIPS = {
    "austin": Clip(0, 56.4, 52, 252, 760, 0.80, -0.08, 8.0),
    "becky": Clip(2, 46, 172, 376, 704, 0.70, -0.06, 19.7),
    "caleb": Clip(38, 38, 152, 232, 704, 0.80, -0.08, 32.5),
    "elijah": Clip(0, 46, 88, 312, 760, 0.80, -0.08, 13.1),
    "evan": Clip(0, 40, 168, 316, 704, 0.80, -0.08, 34.2),
    "micah": Clip(25, 46, 140, 248, 696, 0.75, -0.06, 45.0),
}

SEPIA = "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131"


def find_ffmpeg() -> str:
    """ffmpeg from the PATH, or the one that comes with imageio-ffmpeg."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
    except ImportError:
        sys.exit("ffmpeg is not installed. Try: pip install imageio-ffmpeg")
    return imageio_ffmpeg.get_ffmpeg_exe()


def convert(ffmpeg: str, source: Path, slug: str, out: Path) -> str:
    """Write one person's clip and still."""
    clip = CLIPS[slug]
    look = (
        f"crop={clip.crop}:{clip.crop}:{clip.x}:{clip.y},scale={SIZE}:{SIZE}:flags=area,{SEPIA},"
        f"eq=contrast=0.92:brightness={clip.brightness}:gamma={clip.gamma},"
        # The recordings are HDR. These frames no longer are, so say so, or a
        # browser would brighten them a second time.
        "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
    )
    base = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-threads", "3"]
    video, still = out / f"{slug}.mp4", out / f"{slug}.jpg"
    subprocess.run(
        [*base, "-ss", str(clip.start), "-t", str(clip.seconds), "-i", str(source),
         "-an", "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1", "-vf", look,
         "-c:v", "libx264", "-profile:v", "main", "-preset", "slow", "-crf", "25",
         "-threads", "3", "-movflags", "+faststart", str(video)],
        check=True,
    )
    subprocess.run(
        [*base, "-ss", str(clip.still), "-i", str(video), "-frames:v", "1",
         "-map_metadata", "-1", "-q:v", "4", str(still)],
        check=True,
    )
    return f"{slug}: {video.stat().st_size / 1e6:.1f} MB"


def main() -> int:
    """Convert every recording whose name is a person's."""
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    source, out = Path(sys.argv[1]), Path(sys.argv[2])
    files = {f.stem.lower(): f for f in source.iterdir() if f.stem.lower() in CLIPS}
    if not files:
        sys.exit(f"no recordings named after {', '.join(CLIPS)} in {source}")
    out.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_ffmpeg()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for line in pool.map(lambda item: convert(ffmpeg, item[1], item[0], out), files.items()):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
