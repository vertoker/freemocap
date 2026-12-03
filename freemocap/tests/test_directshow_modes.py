from types import SimpleNamespace

import pytest

from freemocap.core.camera.directshow_modes import parse_modes, select_mode, resolve_directshow_device
from freemocap.core.camera.ffmpeg_capture import build_command


DSHOW_OPTIONS = """
    vcodec=mjpeg  min s=1280x720 fps=25 max s=1280x720 fps=30
    vcodec=mjpeg  min s=1920x1080 fps=24 max s=1920x1080 fps=30
    vcodec=mjpeg  min s=3840x2160 fps=24 max s=3840x2160 fps=30
    vcodec=h264  min s=3840x2160 fps=24 max s=3840x2160 fps=59.9999
    pixel_format=nv12  min s=1920x1080 fps=60.0002 max s=1920x1080 fps=60.0002
    pixel_format=nv12  min s=1920x1080 fps=60.0002 max s=1920x1080 fps=60.0002
"""


def test_selects_fps_range_and_codec_independently_per_resolution():
    modes = parse_modes(DSHOW_OPTIONS)
    assert len(modes) == 5
    assert select_mode(modes, 1280, 720, 0, 'MJPG')[1] == 30
    selected, fps = select_mode(modes, 3840, 2160, 60, 'MJPG')
    assert selected.format == 'h264'
    assert fps == pytest.approx(60000 / 1001)
    config = SimpleNamespace(resolution=SimpleNamespace(width=selected.width, height=selected.height), framerate=fps)
    cmd = build_command('ffmpeg', '@device_pnp_test', config, mode=selected)
    assert cmd[cmd.index('-framerate') + 1] == '60000/1001'


def test_raw_virtual_camera_uses_its_only_supported_video_mode():
    mode, fps = select_mode(parse_modes(DSHOW_OPTIONS.splitlines()[-1]), 1280, 720, 30, 'MJPG')
    config = SimpleNamespace(resolution=SimpleNamespace(width=mode.width, height=mode.height), framerate=fps)
    cmd = build_command('ffmpeg', 'OBS Virtual Camera', config, mode=mode)
    assert cmd[cmd.index('-i') + 1] == 'video=OBS Virtual Camera'
    assert cmd[cmd.index('-pixel_format') + 1] == 'nv12'
    assert cmd[cmd.index('-video_size') + 1] == '1920x1080'
    assert cmd[cmd.index('-framerate') + 1] == '60.0002'
    assert '-vcodec' not in cmd


def test_pathless_device_can_be_resolved_by_exact_unique_name_without_reusing_index():
    virtual = SimpleNamespace(index=4, path='', name='OBS Virtual Camera')
    physical = SimpleNamespace(index=3, path='some physical camera', name='Real camera')
    resolved = resolve_directshow_device('0003', [physical, virtual], name='OBS Virtual Camera')
    assert resolved.is_virtual
    assert resolved.selector == 'OBS Virtual Camera'
    assert resolve_directshow_device('0004', [physical, virtual]) == resolved
