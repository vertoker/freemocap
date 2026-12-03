"""Install the Windows camera adapter in each spawned SkellyCam worker."""
import copy
import importlib
import inspect
import logging
import subprocess
import sys
import time
from functools import partial
from types import SimpleNamespace

from freemocap.core.camera.directshow_modes import get_directshow_device, get_modes, select_mode
from freemocap.core.camera.ffmpeg_capture import FFmpegCapture, build_command, capture_framerate, max_manual_exposure
from freemocap.core.ffmpeg.check_ffmpeg import find_ffmpeg_tool

logger = logging.getLogger(__name__)
_active_capture = None


def install_windows_camera_backend():
    if sys.platform != 'win32':
        return
    from skellycam.core.camera import camera_worker
    camera_worker.opencv_camera_worker_method = ffmpeg_camera_worker


def ffmpeg_camera_worker(*args, **kwargs):
    # Windows spawn imports this function in the child, so patch the references
    # imported by SkellyCam there, not only in the parent process.
    setup = importlib.import_module('skellycam.core.camera.opencv.opencv_helpers.setup_opencv_camera_loop')
    loop = importlib.import_module('skellycam.core.camera.opencv.opencv_camera_loop')
    updates = importlib.import_module('skellycam.core.camera.opencv.opencv_helpers.check_for_new_config')
    update_checks = importlib.import_module('skellycam.core.camera.opencv.opencv_helpers.camera_loop_update_checks')
    recording_updates = importlib.import_module('skellycam.core.camera.opencv.opencv_helpers.handle_recording_updates')
    worker = importlib.import_module('skellycam.core.camera.opencv.opencv_camera_worker_method')
    from freemocap.core.camera.ffmpeg_video_writer import FFmpegVideoRecorder

    setup.create_cv2_video_capture = create_capture
    loop.create_cv2_video_capture = create_capture
    updates.apply_camera_configuration = apply_configuration
    group_rate = getattr(kwargs.get('ipc'), 'ffmpeg_recording_fps', None)
    recording_updates.VideoRecorder = SimpleNamespace(
        create=partial(FFmpegVideoRecorder.create, group_framerate=group_rate),
    )

    # These pinned SkellyCam functions use the capture interface in Python,
    # but their runtime annotations only accept the native OpenCV class.
    # Apply the adapter at those boundaries inside this camera worker only.
    worker.setup_opencv_camera_loop = inspect.unwrap(setup.setup_opencv_camera_loop)
    worker.run_opencv_camera_loop = inspect.unwrap(loop.run_opencv_camera_loop)
    loop.opencv_get_frame = get_frame
    loop.camera_loop_update_checks = inspect.unwrap(update_checks.camera_loop_update_checks)
    loop.check_framerate_reset = partial(check_framerate_reset, group_framerate=group_rate)
    update_checks.check_for_new_config = inspect.unwrap(updates.check_for_new_config)
    try:
        worker.opencv_camera_worker_method(*args, **kwargs)
    finally:
        if _active_capture is not None:
            _active_capture.release()


def check_framerate_reset(config, cv2_video_capture, frame_rec_array,
                          number_of_frames_outside_acceptable_range, previous_tik, *, group_framerate):
    # SkellyCam grabs in lockstep. Compare against the negotiated group cadence,
    # including valid low-rate modes that would trigger its fixed 30 FPS watchdog.
    expected_fps = min(30, capture_framerate(config.framerate if group_framerate is None else group_framerate))
    if frame_rec_array.frame_metadata.frame_number[0] > 100:
        late = time.perf_counter_ns() - previous_tik > 2e9 / expected_fps
        number_of_frames_outside_acceptable_range = number_of_frames_outside_acceptable_range + 1 if late else 0
        if number_of_frames_outside_acceptable_range > 30:
            logger.warning('Camera %s: capture repeatedly stalled below %.2f FPS; reconnecting',
                           config.camera_id, expected_fps / 2)
            cv2_video_capture.release()
            cv2_video_capture, config = create_capture(config)
            number_of_frames_outside_acceptable_range = 0
    return config, cv2_video_capture, number_of_frames_outside_acceptable_range


def get_frame(cap, frame_rec_array):
    """Store the capture timing in metadata and keep the original image pixels."""
    metadata = frame_rec_array.frame_metadata
    timestamps = metadata.timestamps
    timestamps.pre_frame_grab_ns[0] = time.perf_counter_ns()
    grabbed = cap.grab()
    timestamps.post_frame_grab_ns[0] = time.perf_counter_ns()
    if not grabbed:
        return False, frame_rec_array

    timestamps.pre_frame_retrieve_ns[0] = time.perf_counter_ns()
    retrieved, _ = cap.retrieve(image=frame_rec_array.image[0])
    timestamps.post_frame_retrieve_ns[0] = time.perf_counter_ns()
    if retrieved:
        metadata.frame_number[0] += 1
    return retrieved, frame_rec_array


def _select_camera_mode(config, device):
    mode, framerate = select_mode(
        get_modes(device), config.resolution.width, config.resolution.height,
        config.framerate, config.capture_fourcc,
    )
    updates = {'framerate': framerate}
    if mode is not None:
        updates['resolution'] = config.resolution.model_copy(update={'width': mode.width, 'height': mode.height})
        fourccs = {'mjpeg': 'MJPG', 'h264': 'H264', 'yuyv422': 'YUYV'}
        if mode.format in fourccs:
            updates['capture_fourcc'] = fourccs[mode.format]
    return config.model_copy(update=updates), mode


def normalize_camera_config(config):
    device = get_directshow_device(config.camera_id, config.camera_name)
    return _select_camera_mode(config, device)[0]


def is_virtual_camera(config):
    try:
        return get_directshow_device(config.camera_id, config.camera_name).is_virtual
    except RuntimeError:
        return 'virtual' in config.camera_name.casefold()


def probe_virtual_camera(config):
    device = get_directshow_device(config.camera_id, config.camera_name)
    config, mode = _select_camera_mode(config, device)
    ffmpeg = find_ffmpeg_tool('ffmpeg')
    if not ffmpeg:
        return False
    command = build_command(ffmpeg, device.selector, config, mode=mode)
    try:
        result = subprocess.run(
            [*command[:command.index('-i') + 2], '-an', '-frames:v', '1',
             '-vf', 'scale=2:2', '-pix_fmt', 'bgr24', '-c:v', 'rawvideo', '-threads', '1', '-f', 'rawvideo', 'pipe:1'],
            capture_output=True, timeout=4, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.info('Camera %s: virtual first-frame probe failed: %s', config.camera_name, error)
        return False
    return result.returncode == 0 and len(result.stdout) == 12


def create_capture(config, retry_count=5):
    device = get_directshow_device(config.camera_id, config.camera_name)
    config, mode = _select_camera_mode(config, device)
    logger.info('Camera %s (%s): opening %dx%d at %.3f FPS (%s)', config.camera_id, config.camera_name,
                config.resolution.width, config.resolution.height, config.framerate,
                mode.format if mode is not None else 'mjpeg')
    global _active_capture
    config = limit_manual_exposure(config)
    capture = FFmpegCapture(device.path, config, selector=device.selector, mode=mode)
    _active_capture = capture
    if not capture.exposure_supported:
        config = config.model_copy(update={'exposure_mode': 'AUTO'})
    elif config.exposure_mode == 'RECOMMEND':
        config = configure_exposure(capture, config)
    return capture, config


def limit_manual_exposure(config):
    limit = max_manual_exposure(config.framerate)
    if config.exposure_mode == 'AUTO' or config.exposure <= limit:
        return config
    logger.info('Camera %s: limiting exposure from %d to %d for the capture rate',
                config.camera_id, config.exposure, limit)
    return config.model_copy(update={'exposure': limit})


def configure_exposure(capture, config):
    if getattr(capture, 'exposure_supported', True) is False:
        return config.model_copy(update={'exposure_mode': 'AUTO'})
    if config.exposure_mode == 'RECOMMEND':
        recommend = importlib.import_module(
            'skellycam.core.camera.opencv.opencv_helpers.recommend_camera_exposure_setting'
        )
        recommend.capture_frame_with_exposure = inspect.unwrap(recommend.capture_frame_with_exposure)
        limit = max_manual_exposure(config.framerate)
        highest = min(recommend.MAX_EXPOSURE, limit)
        candidates = list(range(min(recommend.MIN_EXPOSURE, highest), highest + 1))
        best = inspect.unwrap(recommend.find_optimal_exposure_setting)(capture, candidates)
        # If the brightest usable candidate was still closest, use it at the frame-rate limit.
        exposure = best if best == limit else best - 1
        config = config.model_copy(update={'exposure_mode': 'MANUAL', 'exposure': exposure})
    capture.set_exposure(config.exposure_mode, config.exposure)
    if getattr(capture, 'exposure_supported', True) is False:
        return config.model_copy(update={'exposure_mode': 'AUTO'})
    return config


def apply_configuration(cv2_vid_capture, prior_config, config):
    if config.resolution != prior_config.resolution or config.framerate != prior_config.framerate:
        logger.warning('Camera resolution or framerate change requires restarting the camera group')
        config = copy.copy(config)
        config.resolution = prior_config.resolution
        config.framerate = prior_config.framerate
    config = limit_manual_exposure(config)
    if config.exposure_mode != prior_config.exposure_mode or config.exposure != prior_config.exposure:
        config = configure_exposure(cv2_vid_capture, config)
    return config
