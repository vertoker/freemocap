import copy
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from freemocap.core.camera.ffmpeg_capture import build_command, match_dshow_path, max_manual_exposure, resolve_device_path
from freemocap.core.camera.ffmpeg_worker import apply_configuration


class CaptureTests(unittest.TestCase):
    def test_exposure_limit_follows_requested_frame_period(self):
        for fps, limit in ((0, -5), (-1, -5), (15, -4), (30, -5), (60, -6)):
            with self.subTest(fps=fps):
                self.assertEqual(max_manual_exposure(fps), limit)

    def test_command_requests_mjpeg_and_30_fps_at_input(self):
        config = SimpleNamespace(resolution=SimpleNamespace(width=1280, height=720), framerate=0)
        args = build_command('ffmpeg', '@device:pnp:abc', config)
        self.assertLess(args.index('-vcodec'), args.index('-i'))
        self.assertEqual(args[args.index('-vcodec') + 1], 'mjpeg')
        self.assertEqual(args[args.index('-framerate') + 1], '30')
        self.assertEqual(args[args.index('-i') + 1], 'video=@device_pnp_abc')

    def test_device_lookup_uses_id_not_index_or_name(self):
        path = r'\\?\usb#vid_1234&pid_5678#b'
        camera_id = format(int.from_bytes(hashlib.sha256(path.encode()).digest()[:2], 'big'), '04x')
        devices = [SimpleNamespace(path=path, index=2), SimpleNamespace(path='another', index=1)]
        self.assertEqual(resolve_device_path(camera_id, devices), path)
        with self.assertRaises(RuntimeError):
            resolve_device_path('ffff', devices)


class DeviceMappingTests(unittest.TestCase):
    def test_maps_different_windows_interface_guids_by_usb_instance(self):
        msmf = r'\\?\usb#vid_aaaa&pid_bbbb#instance#{msmf}\global'
        dshow = r'\\?\usb#vid_aaaa&pid_bbbb#instance#{dshow}\global'
        other = r'\\?\usb#vid_aaaa&pid_bbbb#other#{dshow}\global'
        self.assertEqual(match_dshow_path(msmf, [SimpleNamespace(path=other), SimpleNamespace(path=dshow)]), dshow)
        with self.assertRaises(RuntimeError):
            match_dshow_path(msmf, [SimpleNamespace(path=dshow), SimpleNamespace(path=dshow)])

class RuntimeSettingsTests(unittest.TestCase):
    def test_long_exposure_is_limited_to_the_active_frame_period(self):
        from skellycam.core.camera.config.camera_config import CameraConfig

        previous = CameraConfig(framerate=0, exposure=-6)
        requested = previous.model_copy(update={'framerate': 15, 'exposure': -4})
        capture = Mock()
        applied = apply_configuration(capture, previous, requested)

        self.assertEqual((applied.exposure, applied.framerate), (-5, 0))
        capture.set_exposure.assert_called_once_with('MANUAL', -5)
        self.assertEqual(requested.exposure, -4)

    def test_reapplying_an_exposure_limited_to_the_current_value_keeps_the_stream(self):
        from skellycam.core.camera.config.camera_config import CameraConfig

        previous = CameraConfig(framerate=30, exposure=-5)
        capture = Mock()
        applied = apply_configuration(capture, previous, previous.model_copy(update={'exposure': -4}))

        self.assertEqual(applied.exposure, -5)
        capture.set_exposure.assert_not_called()

    def test_fixed_frame_dimensions_are_retained_without_crashing(self):
        previous = SimpleNamespace(resolution=(1280, 720), framerate=30, exposure_mode='MANUAL', exposure=-7, rotation=-1)
        requested = copy.copy(previous)
        requested.resolution = (640, 480)
        requested.rotation = 2
        requested.exposure = -8
        capture = Mock()
        result = apply_configuration(capture, previous, requested)
        self.assertEqual(result.resolution, previous.resolution)
        self.assertEqual(result.rotation, 2)
        self.assertEqual(result.exposure, -8)
        capture.set_exposure.assert_called_once_with('MANUAL', -8)


if __name__ == '__main__':
    unittest.main()
