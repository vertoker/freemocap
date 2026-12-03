"""Windows camera-group safety around virtual inputs and fixed capture modes.

The SkellyCam manager remains responsible for creating, updating, recording and
closing groups. This layer filters unavailable virtual devices before group
startup and restarts the group when an input mode or membership changes.
"""
import asyncio
import copy
import logging
import sys

logger = logging.getLogger(__name__)


def _requested_modes(configs):
    return {camera_id: (copy.copy(config.resolution), config.framerate)
            for camera_id, config in configs.items()}


def _mode_changed(group, configs):
    previous = getattr(group, '_freemocap_requested_modes', _requested_modes(group.configs))
    if set(previous) != set(configs):
        return True
    for camera_id, config in configs.items():
        old_resolution, old_fps = previous[camera_id]
        if old_resolution != config.resolution:
            return True
        actual_fps = group.configs[camera_id].framerate
        old_effective = old_fps if old_fps > 0 else actual_fps
        new_effective = config.framerate if config.framerate > 0 else actual_fps
        if abs(old_effective - new_effective) >= 0.01:
            return True
    return False


def common_recording_rate(configs):
    return min(config.framerate if config.framerate > 0 else 30.0 for config in configs.values())


def _recording(group):
    orchestrator = group.cameras.orchestrator
    return (orchestrator.first_recording_frame_number.value != -1 or
            any(status.recording_in_progress.value for status in orchestrator.camera_statuses.values()))


def _has_live_pipeline(group):
    from freemocap.app.freemocap_application import get_freemocap_app
    try:
        application = get_freemocap_app()
    except RuntimeError:
        return False
    return any(pipeline.camera_group_id == group.id and pipeline.alive
               for pipeline in application.realtime_pipeline_manager.pipelines.values())


async def apply_camera_group(manager, camera_configs, original_apply, *, is_virtual,
                             probe_virtual, has_live_pipeline=_has_live_pipeline, normalize_config=None):
    existing_ids = {camera_id for group in manager.camera_groups.values() for camera_id in group.configs}
    selected = {}
    for camera_id, config in camera_configs.items():
        # Never try to open an already-streaming virtual device a second time.
        if camera_id not in existing_ids and await asyncio.to_thread(is_virtual, config):
            try:
                available = await asyncio.to_thread(probe_virtual, config)
            except Exception:
                logger.exception('Virtual camera %s probe failed; excluding it', camera_id)
                available = False
            if not available:
                logger.warning('Virtual camera %s produced no frames; excluding it from the group', camera_id)
                continue
        selected[camera_id] = config
    if not selected:
        raise RuntimeError('No selected cameras are available; virtual cameras produced no frames')

    async def normalized(configs):
        if normalize_config is None:
            return configs
        values = await asyncio.gather(*(asyncio.to_thread(normalize_config, config) for config in configs.values()))
        return dict(zip(configs, values))

    groups = list(manager.camera_groups.values())
    if len(groups) > 1:
        raise RuntimeError('Cannot change multiple camera groups at once')
    if groups and _mode_changed(groups[0], selected):
        group = groups[0]
        if _recording(group):
            raise RuntimeError('Stop recording before changing camera resolution, framerate, or selection')
        if has_live_pipeline(group):
            raise RuntimeError('Stop live tracking before changing camera resolution, framerate, or selection')
        manager.closing = True
        try:
            await group.close()
            manager.camera_groups.pop(group.id, None)
            manager.camera_group_framerate_subscriptions.pop(group.id, None)
        finally:
            manager.closing = False
        result = await manager.create_and_start_camera_group(camera_configs=await normalized(selected))
    else:
        result = await original_apply(camera_configs=await normalized(selected) if not groups else selected)
    result._freemocap_requested_modes = _requested_modes(selected)
    return result


def _lock(manager):
    lock = getattr(manager, '_freemocap_camera_group_lock', None)
    if lock is None:
        lock = manager._freemocap_camera_group_lock = asyncio.Lock()
    return lock


def install_camera_group_guard():
    if sys.platform != 'win32':
        return
    from skellycam.core.camera_group.camera_group_manager import CameraGroupManager
    from skellycam.core.camera_group.camera_group import CameraGroup
    from freemocap.core.camera.ffmpeg_worker import is_virtual_camera, probe_virtual_camera, normalize_camera_config
    if getattr(CameraGroupManager, '_freemocap_guard_installed', False):
        return
    original_create = CameraGroup.create
    original_apply = CameraGroupManager.create_or_update_camera_group
    original_start = CameraGroupManager.start_recording_all_groups
    original_stop = CameraGroupManager.stop_recording_all_groups
    original_close = CameraGroupManager.close_all_camera_groups

    def guarded_create(cls, **kwargs):
        group = original_create(**kwargs)
        group.ipc.ffmpeg_recording_fps = common_recording_rate(kwargs['camera_configs'])
        return group

    async def guarded_apply(self, camera_configs):
        async with _lock(self):
            return await apply_camera_group(self, camera_configs,
                                            lambda **kwargs: original_apply(self, **kwargs),
                                            is_virtual=is_virtual_camera, probe_virtual=probe_virtual_camera,
                                            normalize_config=normalize_camera_config)

    async def guarded_start(self, recording_info):
        async with _lock(self):
            return await original_start(self, recording_info)

    async def guarded_stop(self):
        async with _lock(self):
            return await original_stop(self)

    async def guarded_close(self):
        async with _lock(self):
            return await original_close(self)

    CameraGroup.create = classmethod(guarded_create)
    CameraGroupManager.create_or_update_camera_group = guarded_apply
    CameraGroupManager.start_recording_all_groups = guarded_start
    CameraGroupManager.stop_recording_all_groups = guarded_stop
    CameraGroupManager.close_all_camera_groups = guarded_close
    CameraGroupManager._freemocap_guard_installed = True
