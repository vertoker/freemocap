from types import SimpleNamespace
from unittest.mock import Mock

from freemocap.app.freemocap_application import FreemocapApplication


def camera_group(group_id, frame_number):
    group = SimpleNamespace(
        id=group_id,
        shm=SimpleNamespace(valid=True, latest_multiframe_number=frame_number),
        get_latest_frontend_payload=Mock(return_value=(frame_number, 123.0, bytearray(b"preview"))),
    )
    return group


def test_camera_preview_encodes_only_new_frames_per_group():
    stale = camera_group("old-group", 238)
    fresh = camera_group("new-group", 0)
    app = SimpleNamespace(
        realtime_pipeline_manager=SimpleNamespace(pipelines={}),
        posthoc_pipeline_manager=SimpleNamespace(get_progress_updates=list, evict_completed=list),
        sync_job_manager=SimpleNamespace(get_progress_updates=list),
        camera_group_manager=SimpleNamespace(closing=False, camera_groups={stale.id: stale, fresh.id: fresh}),
    )

    packets, _ = FreemocapApplication.get_latest_frontend_payloads(
        app,
        last_camera_preview_frames={stale.id: 238},
    )

    assert [(packet.camera_group_id, packet.frame_number) for packet in packets] == [(fresh.id, 0)]
    stale.get_latest_frontend_payload.assert_not_called()
    fresh.get_latest_frontend_payload.assert_called_once()


def test_camera_preview_does_not_wait_for_tracking_metadata():
    group = camera_group("tracking-group", 42)
    app = SimpleNamespace(
        realtime_pipeline_manager=SimpleNamespace(pipelines={"pipeline": SimpleNamespace(alive=True, camera_group=group)}),
        posthoc_pipeline_manager=SimpleNamespace(get_progress_updates=list, evict_completed=list),
        sync_job_manager=SimpleNamespace(get_progress_updates=list),
        camera_group_manager=SimpleNamespace(closing=False, camera_groups={group.id: group}),
    )

    packets, _ = FreemocapApplication.get_latest_frontend_payloads(app, last_camera_preview_frames={})

    packet, = packets
    assert (packet.camera_group_id, packet.frame_number) == (group.id, 42)
    assert packet.frontend_payload is None
