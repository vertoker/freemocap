"""Windows FFmpeg DirectShow capture used by the SkellyCam worker."""
import hashlib
import logging
import math
import subprocess
import threading
import time
from fractions import Fraction

logger = logging.getLogger(__name__)


def resolve_device_path(camera_id, devices):
    matches = {d.path for d in devices if d.path and format(int.from_bytes(
        hashlib.sha256(d.path.encode()).digest()[:2], 'big'), '04x') == camera_id}
    if len(matches) != 1:
        raise RuntimeError(f'Camera {camera_id} is missing or its ID is ambiguous; detect cameras again')
    return matches.pop()


def match_dshow_path(path, devices):
    # MSMF and DirectShow use different interface GUIDs, but share the USB instance.
    key = path.lower().rsplit('#{', 1)[0]
    matches = [d.path for d in devices if d.path and d.path.lower().rsplit('#{', 1)[0] == key]
    if len(matches) != 1:
        raise RuntimeError(f'Could not uniquely map camera {path} to a DirectShow device')
    return matches[0]


def capture_framerate(framerate):
    return framerate if framerate > 0 else 30


def max_manual_exposure(framerate):
    # DirectShow exposure is 2**value seconds. Keep it within one frame period.
    return -math.ceil(math.log2(capture_framerate(framerate)))


def build_command(ffmpeg, path, config, *, mode=None):
    fps = capture_framerate(config.framerate)
    # Keep exact NTSC rates and round the display precision of DirectShow's
    # integer frame intervals when passing them back to its option parser.
    ntsc = round(fps * 1001 / 1000)
    if ntsc in (24, 30, 60, 120) and abs(fps - ntsc * 1000 / 1001) < 0.0005:
        rate = str(Fraction(ntsc * 1000, 1001))
    else:
        rate = str(fps).removesuffix('.0')
    if mode is not None and mode.raw:
        input_format = ['-pixel_format', mode.format]
    else:
        input_format = ['-vcodec', mode.format if mode is not None else 'mjpeg']
    selector = path.replace(':', '_') if path.startswith('@device:') else path
    size = f'{config.resolution.width}x{config.resolution.height}'
    return [str(ffmpeg), '-hide_banner', '-nostdin', '-nostats', '-loglevel', 'warning',
            '-filter_threads', '1', '-rtbufsize', '64M', '-f', 'dshow', '-threads', '1',
            *input_format, '-video_size', size, '-framerate', rate, '-i', 'video=' + selector, '-an',
            '-fps_mode', 'passthrough', '-s:v', size, '-pix_fmt', 'bgr24', '-c:v', 'rawvideo',
            '-threads', '1', '-f', 'rawvideo', 'pipe:1']


class FFmpegCapture:
    def __init__(self, path, config, *, selector, mode=None):
        import numpy as np
        from freemocap.core.ffmpeg.check_ffmpeg import find_ffmpeg_tool
        self._np = np
        self._config = config
        self._size = config.resolution.width * config.resolution.height * 3
        self._condition = threading.Condition()
        self._frame = None
        self._grabbed = None
        self._sequence = 0
        self._seen = 0
        self._closed = False
        self._errors = []
        self._exposure = None
        self._exposure_value = config.exposure
        ffmpeg = find_ffmpeg_tool('ffmpeg')
        if not ffmpeg:
            raise RuntimeError('FFmpeg was not found; install it or bundle ffmpeg.exe')
        if path is not None:
            from freemocap.core.camera.directshow_exposure import ExposureControl

            try:
                self._exposure = ExposureControl(path)
            except OSError as error:
                logger.info('Camera %s: exposure control unavailable: %s', config.camera_id, error)
            exposure_mode = 'MANUAL' if config.exposure_mode == 'RECOMMEND' else config.exposure_mode
            self.set_exposure(exposure_mode, config.exposure)
        try:
            self._process = subprocess.Popen(
                build_command(ffmpeg, selector, config, mode=mode),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        except Exception:
            self._close_exposure()
            raise
        threading.Thread(target=self._read_errors, daemon=True).start()
        threading.Thread(target=self._read_frames, daemon=True).start()
        if not self.grab():
            self.release()
            raise RuntimeError(f'FFmpeg camera {config.camera_name} failed to start: {self.diagnostics}')

    @property
    def diagnostics(self):
        return ' '.join(self._errors[-5:]) or 'no frame received'

    def _read_errors(self):
        for line in iter(self._process.stderr.readline, b''):
            message = line.decode('utf-8', errors='replace').strip()
            self._errors.append(message)
            if len(self._errors) > 20:
                del self._errors[:-20]
            logger.debug('FFmpeg camera: %s', message)

    def _read_frames(self):
        try:
            while not self._closed:
                data = bytearray(self._size)
                buffer = memoryview(data)
                offset = 0
                while offset < self._size:
                    count = self._process.stdout.readinto(buffer[offset:])
                    if not count:
                        return
                    offset += count
                with self._condition:
                    self._frame = data
                    self._sequence += 1
                    self._condition.notify_all()
        finally:
            with self._condition:
                self._closed = True
                self._condition.notify_all()

    def isOpened(self):
        return not self._closed and self._process.poll() is None

    def grab(self):
        deadline = time.monotonic() + 10
        with self._condition:
            while self._sequence == self._seen and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            if self._closed:
                return False
            self._seen = self._sequence
            self._grabbed = self._frame
            return True

    def retrieve(self, image=None):
        if self._grabbed is None:
            return False, image
        frame = self._np.frombuffer(self._grabbed, dtype=self._np.uint8).reshape(
            self._config.resolution.height, self._config.resolution.width, 3)
        if image is not None:
            self._np.copyto(image, frame)
            return True, image
        return True, frame.copy()

    def read(self):
        return self.retrieve() if self.grab() else (False, None)

    @property
    def exposure_supported(self):
        return self._exposure is not None

    def set_exposure(self, mode, value):
        if self._exposure is None:
            return False
        try:
            self._exposure.set_exposure(mode, value)
        except OSError as error:
            logger.info('Camera %s: driver rejected exposure control: %s', self._config.camera_id, error)
            self._close_exposure()
            return False
        self._exposure_value = value
        return True

    def set(self, property_id, value):
        # SkellyCam's exposure recommendation samples frames through this API.
        import cv2
        if property_id == cv2.CAP_PROP_AUTO_EXPOSURE:
            return self.set_exposure('AUTO' if value == 0.75 else 'MANUAL', self._exposure_value)
        if property_id == cv2.CAP_PROP_EXPOSURE:
            return self.set_exposure('MANUAL', value)
        return False

    def _close_exposure(self):
        if self._exposure is not None:
            self._exposure.close()
            self._exposure = None

    def release(self):
        self._closed = True
        if self._process.poll() is None:
            self._process.kill()
        self._process.wait(timeout=5)
        self._close_exposure()
        with self._condition:
            self._condition.notify_all()
