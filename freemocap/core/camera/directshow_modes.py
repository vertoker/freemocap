"""DirectShow device identity and supported modes as reported by FFmpeg."""

import logging
import re
import subprocess
import time
from dataclasses import dataclass
from functools import lru_cache
from math import log

from freemocap.core.camera.ffmpeg_capture import match_dshow_path, resolve_device_path
from freemocap.core.ffmpeg.check_ffmpeg import find_ffmpeg_tool

logger = logging.getLogger(__name__)

_MODE = re.compile(
    r"(vcodec|pixel_format)=(\w+)\s+min s=(\d+)x(\d+) fps=(\d+(?:\.\d+)?)\s+"
    r"max s=(\d+)x(\d+) fps=(\d+(?:\.\d+)?)"
)
_FOURCC_FORMAT = {"MJPG": "mjpeg", "H264": "h264", "X264": "h264", "YUYV": "yuyv422"}


@dataclass(frozen=True)
class DirectShowDevice:
    selector: str
    path: str | None

    @property
    def is_virtual(self) -> bool:
        return self.path is None


@dataclass(frozen=True)
class CaptureMode:
    width: int
    height: int
    min_fps: float
    max_fps: float
    format: str
    raw: bool


def resolve_directshow_device(camera_id, devices, *, name=None, other_devices=()):
    try:
        path = resolve_device_path(camera_id, [*devices, *other_devices])
    except RuntimeError:
        # Virtual drivers don't report a USB device path. SkellyCam uses their
        # transient camera index, so a saved request can only use an exact name.
        if name is None:
            matches = [device for device in devices if not device.path and format(device.index, "04x") == camera_id]
            if len(matches) == 1:
                name = matches[0].name
        matches = [device for device in devices if device.name == name]
        if len(matches) == 1 and not matches[0].path:
            return DirectShowDevice(selector=matches[0].name, path=None)
        raise
    dshow_path = match_dshow_path(path, devices)
    return DirectShowDevice(selector="@device_pnp_" + dshow_path, path=dshow_path)


def get_directshow_device(camera_id, name=None):
    import cv2
    from cv2_enumerate_cameras import enumerate_cameras

    devices = list(enumerate_cameras(apiPreference=cv2.CAP_DSHOW))
    try:
        return resolve_directshow_device(camera_id, devices, name=name)
    except RuntimeError:
        other = list(enumerate_cameras(apiPreference=cv2.CAP_MSMF))
        return resolve_directshow_device(camera_id, devices, name=name, other_devices=other)


def parse_modes(output):
    modes = {}
    for kind, fmt, min_w, min_h, min_fps, max_w, max_h, max_fps in _MODE.findall(output):
        low, high = float(min_fps), float(max_fps)
        if low <= 0 or high < low:
            continue
        for width, height in dict.fromkeys([(int(min_w), int(min_h)), (int(max_w), int(max_h))]):
            if width > 0 and height > 0:
                mode = CaptureMode(width, height, low, high, fmt, kind == "pixel_format")
                modes[mode] = None
    return list(modes)


@lru_cache(maxsize=32)
def _query_modes(ffmpeg, selector, _cache_window):
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostdin", "-list_options", "true", "-f", "dshow", "-i", "video=" + selector],
            capture_output=True, timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.debug("DirectShow mode query failed for %s: %s", selector, error)
        return ()
    return tuple(parse_modes(result.stderr.decode(errors="replace")))


def get_modes(device):
    ffmpeg = find_ffmpeg_tool("ffmpeg")
    return _query_modes(ffmpeg, device.selector, int(time.monotonic() / 10)) if ffmpeg else ()


def mode_framerate(mode, preferred_fps):
    fps = max(mode.min_fps, min(preferred_fps, mode.max_fps))
    nominal = round(fps)
    if nominal in (24, 30, 60, 120) and 0 < nominal - mode.max_fps < 0.001 and nominal - fps < 0.001:
        # Some UVC drivers report truncated high-rate endpoints such as 59.9999
        # but accept the NTSC interval where the rounded integer is rejected.
        ntsc = nominal * 1000 / 1001
        if mode.min_fps <= ntsc:
            return ntsc
    return fps


def select_mode(modes, width, height, framerate, fourcc):
    if not modes:
        return None, framerate if framerate > 0 else 30
    target = framerate if framerate > 0 else 30
    preferred = _FOURCC_FORMAT.get(fourcc, "mjpeg")

    def cost(mode):
        different_orientation = (width > height) != (mode.width > mode.height)
        size_error = abs(log(mode.width / width)) + abs(log(mode.height / height))
        speed_error = abs(mode_framerate(mode, target) - target)
        return different_orientation, size_error, speed_error, mode.format != preferred, mode.raw

    selected = min(modes, key=cost)
    return selected, mode_framerate(selected, target)
