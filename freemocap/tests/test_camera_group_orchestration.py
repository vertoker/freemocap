import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from freemocap.core.camera import group_orchestration as orchestration


def config(width=1280, fps=30):
    return SimpleNamespace(resolution=SimpleNamespace(width=width, height=720), framerate=fps)


def group(configs, recording=False):
    flag = SimpleNamespace(value=recording)
    orchestrator = SimpleNamespace(camera_statuses={'a': SimpleNamespace(recording_in_progress=flag)},
                                   first_recording_frame_number=SimpleNamespace(value=-1),
                                   last_recording_frame_number=SimpleNamespace(value=-1))
    return SimpleNamespace(id='old', configs=configs, cameras=SimpleNamespace(orchestrator=orchestrator), close=AsyncMock())


def manager(existing=None):
    obj = SimpleNamespace(camera_groups={} if existing is None else {'old': existing},
                          camera_group_framerate_subscriptions={'old': object()}, closing=False)
    obj.create_and_start_camera_group = AsyncMock(return_value=SimpleNamespace(id='new'))
    return obj


def invoke(manager, configs, original, is_virtual, probe, pipeline=lambda group: False):
    return asyncio.run(orchestration.apply_camera_group(manager, configs, original,
                       is_virtual=is_virtual, probe_virtual=probe, has_live_pipeline=pipeline))


def test_failed_virtual_does_not_prevent_physical_group_start():
    obj = manager()
    physical, virtual = config(), config()
    opened = SimpleNamespace(id='opened')
    original = AsyncMock(return_value=opened)
    result = invoke(obj, {'physical': physical, 'virtual': virtual}, original,
                    lambda c: c is virtual, lambda c: False)
    assert result is opened
    assert original.await_args.kwargs['camera_configs'] == {'physical': physical}


def test_working_selected_virtual_is_kept():
    obj = manager()
    virtual = config()
    opened = SimpleNamespace(id='opened')
    original = AsyncMock(return_value=opened)
    invoke(obj, {'virtual': virtual}, original, lambda c: True, lambda c: True)
    assert original.await_args.kwargs['camera_configs'] == {'virtual': virtual}


def test_changing_mode_restarts_entire_existing_group():
    existing = group({'a': config(), 'b': config()})
    obj = manager(existing)
    changed = {'a': config(width=640), 'b': config()}
    result = invoke(obj, changed, AsyncMock(), lambda c: False, lambda c: False)
    assert result.id == 'new'
    existing.close.assert_awaited_once()
    obj.create_and_start_camera_group.assert_awaited_once_with(camera_configs=changed)
    assert 'old' not in obj.camera_groups
    assert 'old' not in obj.camera_group_framerate_subscriptions


def test_recording_is_not_interrupted_by_mode_change():
    existing = group({'a': config()}, recording=True)
    obj = manager(existing)
    with pytest.raises(RuntimeError, match='recording'):
        invoke(obj, {'a': config(width=640)}, AsyncMock(), lambda c: False, lambda c: False)
    existing.close.assert_not_awaited()


def test_active_virtual_is_not_reprobed_and_live_settings_update_normally():
    virtual = config()
    existing = group({'v': virtual})
    obj = manager(existing)
    original = AsyncMock(return_value=existing)
    probe = lambda c: pytest.fail('active device must not be opened a second time')
    assert invoke(obj, {'v': virtual}, original, lambda c: True, probe) is existing



def test_fps_default_matches_running_camera_without_restart():
    previous = config(fps=30)
    existing = group({'a': previous})
    existing._freemocap_requested_modes = {'a': (previous.resolution, 0)}
    obj = manager(existing)
    original = AsyncMock(return_value=existing)
    assert invoke(obj, {'a': config(fps=0)}, original, lambda c: False, lambda c: False) is existing
    existing.close.assert_not_awaited()


def test_realtime_tracking_blocks_restart():
    existing = group({'a': config()})
    obj = manager(existing)
    with pytest.raises(RuntimeError, match='tracking'):
        invoke(obj, {'a': config(width=640)}, AsyncMock(), lambda c: False, lambda c: False, lambda _: True)
    existing.close.assert_not_awaited()


def test_common_recording_rate_uses_slowest_negotiated_camera():
    assert orchestration.common_recording_rate({'a': config(fps=59.94), 'b': config(fps=29.97)}) == 29.97
    assert orchestration.common_recording_rate({'a': config(fps=0), 'b': config(fps=60)}) == 30


def test_fresh_group_uses_normalized_modes_for_worker_creation():
    obj = manager()
    requested = config(fps=0)
    normalized = config(fps=30)
    opened = SimpleNamespace(id='opened')
    original = AsyncMock(return_value=opened)
    result = asyncio.run(orchestration.apply_camera_group(obj, {'a': requested}, original,
                         is_virtual=lambda c: False, probe_virtual=lambda c: False,
                         has_live_pipeline=lambda g: False, normalize_config=lambda c: normalized))
    assert result is opened
    assert original.await_args.kwargs['camera_configs'] == {'a': normalized}
    assert result._freemocap_requested_modes['a'][1] == 0


def test_all_failed_virtual_devices_do_not_close_existing_group():
    existing = group({'a': config()})
    obj = manager(existing)
    with pytest.raises(RuntimeError, match='No selected cameras'):
        invoke(obj, {'v': config()}, AsyncMock(), lambda c: True, lambda c: False)
    existing.close.assert_not_awaited()


def test_guard_passes_common_rate_to_camera_ipc_before_spawn(monkeypatch):
    from skellycam.core.camera_group.camera_group import CameraGroup
    from skellycam.core.camera_group.camera_group_manager import CameraGroupManager
    from freemocap.core.camera import ffmpeg_worker

    monkeypatch.setattr(ffmpeg_worker, 'is_virtual_camera', lambda config: False, raising=False)
    monkeypatch.setattr(ffmpeg_worker, 'probe_virtual_camera', lambda config: True, raising=False)
    monkeypatch.setattr(ffmpeg_worker, 'normalize_camera_config', lambda config: config, raising=False)
    made = SimpleNamespace(ipc=SimpleNamespace())
    monkeypatch.setattr(CameraGroup, 'create', classmethod(lambda cls, **kwargs: made))
    for name in ('create_or_update_camera_group', 'start_recording_all_groups',
                 'stop_recording_all_groups', 'close_all_camera_groups'):
        monkeypatch.setattr(CameraGroupManager, name, getattr(CameraGroupManager, name))
    monkeypatch.setattr(CameraGroupManager, '_freemocap_guard_installed', False, raising=False)
    monkeypatch.setattr(orchestration.sys, 'platform', 'win32')
    orchestration.install_camera_group_guard()
    result = CameraGroup.create(camera_configs={'a': config(fps=59.94), 'b': config(fps=29.97)})
    assert result.ipc.ffmpeg_recording_fps == 29.97


def test_adding_camera_restarts_group_with_both_selected():
    existing = group({'a': config()})
    obj = manager(existing)
    selected = {'a': config(), 'b': config()}
    invoke(obj, selected, AsyncMock(), lambda c: False, lambda c: False)
    existing.close.assert_awaited_once()
    obj.create_and_start_camera_group.assert_awaited_once_with(camera_configs=selected)


def test_virtual_probe_error_keeps_physical_camera():
    obj = manager()
    physical, virtual = config(), config()
    original = AsyncMock(return_value=SimpleNamespace(id='opened'))
    def fail(_):
        raise OSError('device offline')
    invoke(obj, {'a': physical, 'v': virtual}, original, lambda c: c is virtual, fail)
    assert original.await_args.kwargs['camera_configs'] == {'a': physical}
