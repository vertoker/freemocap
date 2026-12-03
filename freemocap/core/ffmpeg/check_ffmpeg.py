import logging
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)


@dataclass
class FfmpegAvailability:
    found: bool
    ffmpeg_path: str | None
    ffprobe_path: str | None
    message: str


def bundled_ffmpeg_dir() -> Path | None:
    bundle_root = getattr(sys, "_MEIPASS", None)
    if sys.platform == "win32" and bundle_root:
        directory = Path(bundle_root) / "ffmpeg"
        if directory.is_dir():
            return directory
    return None


def configure_bundled_ffmpeg() -> None:
    directory = bundled_ffmpeg_dir()
    if directory is not None:
        path = os.environ.get("PATH")
        os.environ["PATH"] = str(directory) + (os.pathsep + path if path else "")


def find_ffmpeg_tool(name: Literal["ffmpeg", "ffprobe"]) -> str | None:
    directory = bundled_ffmpeg_dir()
    if directory is not None:
        executable = directory / f"{name}.exe"
        if executable.is_file():
            return str(executable)
    return shutil.which(name)


def check_ffmpeg_available() -> FfmpegAvailability:
    """Check for the bundled or system FFmpeg tools.

    Video synchronization (skelly_synchronize) shells out to both binaries, so
    a missing install only surfaces as a `FileNotFoundError` once a sync job is
    already running - this lets the UI warn the user up front instead.
    """
    ffmpeg_path = find_ffmpeg_tool("ffmpeg")
    ffprobe_path = find_ffmpeg_tool("ffprobe")

    if ffmpeg_path and ffprobe_path:
        return FfmpegAvailability(
            found=True,
            ffmpeg_path=ffmpeg_path,
            ffprobe_path=ffprobe_path,
            message=f"Found ffmpeg at: {ffmpeg_path}",
        )

    missing = [name for name, path in (("ffmpeg", ffmpeg_path), ("ffprobe", ffprobe_path)) if not path]
    message = f"Could not find {' and '.join(missing)} on your system PATH - install ffmpeg to enable video synchronization"
    logger.warning(message)
    return FfmpegAvailability(
        found=False,
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
        message=message,
    )
