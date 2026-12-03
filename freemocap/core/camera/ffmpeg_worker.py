"""Install the Windows camera adapter in each spawned SkellyCam worker."""
import copy
import importlib
import inspect
import logging
import sys
import time

from freemocap.core.camera.ffmpeg_capture import max_manual_exposure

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
    recording_updates.VideoRecorder = FFmpegVideoRecorder

    # These pinned SkellyCam functions use the capture interface in Python,
    # but their runtime annotations only accept the native OpenCV class.
    # Apply the adapter at those boundaries inside this camera worker only.
    worker.setup_opencv_camera_loop = inspect.unwrap(setup.setup_opencv_camera_loop)
    worker.run_opencv_camera_loop = inspect.unwrap(loop.run_opencv_camera_loop)
    loop.opencv_get_frame = get_frame
    loop.camera_loop_update_checks = inspect.unwrap(update_checks.camera_loop_update_checks)
    loop.check_framerate_reset = inspect.unwrap(loop.check_framerate_reset)
    update_checks.check_for_new_config = inspect.unwrap(updates.check_for_new_config)
    try:
        worker.opencv_camera_worker_method(*args, **kwargs)
    finally:
        if _active_capture is not None:
            _active_capture.release()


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


def create_capture(config, retry_count=5):
    import cv2
    from cv2_enumerate_cameras import enumerate_cameras

    from freemocap.core.camera.ffmpeg_capture import FFmpegCapture, match_dshow_path, resolve_device_path
    dshow_devices = list(enumerate_cameras(apiPreference=cv2.CAP_DSHOW))
    try:
        path = resolve_device_path(config.camera_id, dshow_devices)
    except RuntimeError:
        msmf_devices = list(enumerate_cameras(apiPreference=cv2.CAP_MSMF))
        path = resolve_device_path(config.camera_id, dshow_devices + msmf_devices)
    dshow_path = match_dshow_path(path, dshow_devices)
    global _active_capture
    config = limit_manual_exposure(config)
    capture = FFmpegCapture(dshow_path, config)
    _active_capture = capture
    if config.exposure_mode == 'RECOMMEND':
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
