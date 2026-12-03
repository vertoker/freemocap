"""Hardware H.264 recording for Windows FFmpeg camera workers."""

import logging
from fractions import Fraction

import av
from skellycam.core.camera.config.camera_config import CameraConfig
from skellycam.core.recorders.videos.fourcc_codec_helpers import WEB_COMPATIBLE_CODECS
from skellycam.core.recorders.videos.pyav_video_writer import PyavVideoWriter
from skellycam.core.recorders.videos.recording_info import RecordingInfo
from skellycam.core.recorders.videos.video_recorder import VideoRecorder

from freemocap.core.camera.ffmpeg_capture import capture_framerate

logger = logging.getLogger(__name__)


class NvencVideoWriter(PyavVideoWriter):
    def __init__(self, path: str, fps: float | int, width: int, height: int) -> None:
        self._container = av.open(path, mode='w')
        try:
            rate = Fraction(capture_framerate(fps)).limit_denominator(1001)
            self._stream = self._container.add_stream('h264_nvenc', rate=rate)
            self._stream.width = width
            self._stream.height = height
            self._stream.pix_fmt = 'yuv420p'
            self._stream.options = {'preset': 'p3', 'tune': 'll', 'rc': 'constqp', 'qp': '18', 'bf': '0'}
            # Detect unavailable drivers or encoder sessions before recording any frames.
            self._stream.codec_context.open()
        except Exception:
            self._container.close()
            raise
        self._frame_count = 0
        self._open = True


class FFmpegVideoRecorder(VideoRecorder):
    @classmethod
    def create(cls, recording_info: RecordingInfo | None, config: CameraConfig,
               framerate: float | None = None, *, group_framerate: float | int | None = None) -> 'FFmpegVideoRecorder':
        # All files in the synchronized group need a common playback time base.
        # The per-camera rolling median is biased by missed frames and delivery jitter.
        if config.writer_fourcc in WEB_COMPATIBLE_CODECS:
            framerate = float(capture_framerate(config.framerate if group_framerate is None else group_framerate))
        return super().create(recording_info=recording_info, config=config, framerate=framerate)

    def _initialize_video_writer(self) -> None:
        if self.writer_fourcc in WEB_COMPATIBLE_CODECS:
            try:
                self.video_writer = NvencVideoWriter(self.video_file_path, self.framerate, *self.video_image_shape)
                logger.info('Camera %s: recording H.264 with NVIDIA NVENC', self.camera_id)
                return
            except (av.error.FFmpegError, OSError, ValueError) as error:
                logger.info('Camera %s: NVENC unavailable, using %s: %s', self.camera_id, self.writer_fourcc, error)
        super()._initialize_video_writer()
