"""ASS subtitles must survive the trip through ffmpeg's filter parser.

Builds a two-second synthetic clip with audio, hands the renderer a
minimal ASS script, and requires a non-empty output file. Fails loudly
up front when ffmpeg is missing or was built without libass, since either
would make the render meaningless.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")


def require_ass_filter(ffmpeg_path):
    """Return only when this ffmpeg lists the ass filter."""
    listing = subprocess.run(
        [ffmpeg_path, "-hide_banner", "-filters"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) > 1 and fields[1] == "ass":
            return
    raise RuntimeError("FFmpeg must be built with libass support")


def make_source_video(ffmpeg_path, destination):
    """A short vertical test pattern with a steady tone."""
    subprocess.run(
        [
            ffmpeg_path, "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x568:rate=15:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
            "-shortest",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            str(destination),
        ],
        check=True,
    )


ASS_SCRIPT = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,20,20,30,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.20,0:00:01.20,Default,,0,0,0,,ASS filter regression test
"""


def main():
    with tempfile.TemporaryDirectory(prefix="pc-render-") as data_folder:
        os.environ.update(CLIPVAULT_STUDIO_DATA=data_folder, DATABASE_URL="")

        from studio import config, render

        ffmpeg_path = shutil.which("ffmpeg")
        if not ffmpeg_path:
            raise RuntimeError("FFmpeg is required for this rendering test")
        require_ass_filter(ffmpeg_path)

        config.FONTS_DIR.mkdir(parents=True, exist_ok=True)

        root = Path(data_folder)
        source = root / "source.mp4"
        work_folder = root / "work"
        output_folder = root / "clips"
        work_folder.mkdir()
        output_folder.mkdir()

        make_source_video(ffmpeg_path, source)

        result = render._render_in(
            work_folder,
            source,
            output_folder,
            "clip01",
            0.0,
            1.5,
            "crop",
            config.OUT_H,
            ASS_SCRIPT,
            look={},
            cam=None,
            crop="",
            face=None,
            info={"emoji": []},
            extras={},
            meta={},
        )

        rendered = output_folder / result["file"]
        assert rendered.is_file() and rendered.stat().st_size > 0

        print("PASS FFmpeg renders a video with ASS subtitles")
        print(f"Output: {rendered}")


if __name__ == "__main__":
    main()
