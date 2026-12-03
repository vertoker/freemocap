import copy
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from freemocap.core.camera.ffmpeg_capture import FFmpegCapture, build_command, match_dshow_path, max_manual_exposure, resolve_device_path
from freemocap.core.camera.ffmpeg_worker import apply_configuration, check_framerate_reset


class CaptureTests(unittest.TestCase):
    def test_watchdog_uses_negotiated_slow_group_rate(self):
        config = SimpleNamespace(camera_id='test', framerate=30)
        capture = Mock()
        frame = SimpleNamespace(frame_metadata=SimpleNamespace(frame_number=[150]))
        with unittest.mock.patch('freemocap.core.camera.ffmpeg_worker.time.perf_counter_ns', return_value=100_000_000):
            result = check_framerate_reset(config, capture, frame, 30, 0, group_framerate=10)
        self.assertEqual(result, (config, capture, 0))
        capture.release.assert_not_called()

    def test_driver_rejection_disables_exposure_control_without_closing_capture(self):
        capture = FFmpegCapture.__new__(FFmpegCapture)
        capture._config = SimpleNamespace(camera_id='osmo')
        exposure = Mock()
        exposure.set_exposure.side_effect = OSError('Set exposure failed (HRESULT 0x80070490)')
        capture._exposure = exposure
        capture._closed = False
        capture._process = Mock()
        capture._process.poll.return_value = None

        self.assertFalse(capture.set_exposure('MANUAL', -7))
        exposure.close.assert_called_once()
        self.assertFalse(capture.exposure_supported)
        self.assertTrue(capture.isOpened())

    def test_ffmpeg_retrieval_keeps_pixels_and_frame_metadata(self):
        from skellycam.core.types.numpy_record_dtypes import FRAME_METADATA_DTYPE
        from freemocap.core.camera.ffmpeg_worker import get_frame

        frame = np.recarray(1, dtype=[('image', np.uint8, (64, 320, 3)),
                                     ('frame_metadata', FRAME_METADATA_DTYPE)])
        frame.frame_metadata.frame_number[0] = 8
        cap = Mock()
        cap.retrieve.side_effect = lambda image: (True, image.fill(127))

        success, result = get_frame(cap, frame)

        self.assertTrue(success)
        self.assertIs(result, frame)
        self.assertTrue(np.all(frame.image == 127))
        self.assertEqual(frame.frame_metadata.frame_number[0], 9)
        timestamps = frame.frame_metadata.timestamps
        self.assertGreater(timestamps.post_frame_retrieve_ns[0], timestamps.pre_frame_grab_ns[0])

    def test_nvenc_writer_produces_playable_h264(self):
        import av
        from freemocap.core.camera.ffmpeg_video_writer import NvencVideoWriter

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'capture.mp4'
            try:
                writer = NvencVideoWriter(str(path), 30, 320, 240)
            except (av.error.FFmpegError, OSError, ValueError) as error:
                self.skipTest(f'NVENC unavailable: {error}')
            for value in (32, 96, 160, 224):
                writer.write(np.full((240, 320, 3), value, dtype=np.uint8))
            writer.release()
            with av.open(path) as container:
                self.assertEqual(container.streams.video[0].codec_context.name, 'h264')
                averages = [frame.to_ndarray(format='bgr24').mean()
                            for frame in container.decode(video=0)]
            np.testing.assert_allclose(averages, [32, 96, 160, 224], atol=5)

    def test_ffmpeg_recorder_uses_group_rate_for_synchronized_video(self):
        import av
        from skellycam.core.camera.config.camera_config import CameraConfig
        from skellycam.core.recorders.videos.recording_info import RecordingInfo
        from freemocap.core.camera.ffmpeg_video_writer import FFmpegVideoRecorder

        with tempfile.TemporaryDirectory() as folder:
            recorder = FFmpegVideoRecorder.create(
                recording_info=RecordingInfo(recording_directory=folder, recording_name='test'),
                config=CameraConfig(framerate=60, writer_fourcc='X264'),
                framerate=34.8,
                group_framerate=30,
            )
            width, height = recorder.video_image_shape
            recorder.video_writer.write(np.zeros((height, width, 3), dtype=np.uint8))
            recorder.close()
            with av.open(recorder.video_file_path) as container:
                self.assertEqual(container.streams.video[0].average_rate, 30)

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
