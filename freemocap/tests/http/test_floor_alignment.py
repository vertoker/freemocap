import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import toml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from skellycam.core.types.numpy_record_dtypes import FRAME_METADATA_DTYPE

from freemocap.api.http.calibration import calibration_router as routes
from freemocap.core.tasks.calibration.shared.calibration_result import CalibrationResult


def test_floor_alignment_from_one_live_camera(tmp_path, monkeypatch):
    camera = dict(name='a', size=[640, 480], matrix=[[600, 0, 320], [0, 600, 240], [0, 0, 1]],
                  distortions=[0.0, 0.0, 0.0, 0.0, 0.001], rotation=[0, 0, 0], translation=[0, 0, 0])
    board = dict(squares_x=5, squares_y=3, square_length_mm=50.0, marker_length_mm=32.5)
    original = tmp_path / 'last_successful_camera_calibration.toml'
    original.write_text(toml.dumps(dict(a=camera, b=dict(camera, name='b', translation=[-500, 0, 0]),
                                       metadata={'board': board, 'solver_method': 'anipose'})))
    source_bytes = original.read_bytes()
    grey = np.full((480, 640), 255, np.uint8)
    cv_board = cv2.aruco.CharucoBoard((5, 3), 50.0, 32.5, cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_250))
    grey[102:378, 90:550] = cv_board.generateImage((460, 276))
    frame = np.recarray(1, dtype=[('image', np.uint8, (640, 480, 3)), ('frame_metadata', FRAME_METADATA_DTYPE)])
    frame.image[0] = cv2.cvtColor(cv2.rotate(grey, cv2.ROTATE_90_COUNTERCLOCKWISE), cv2.COLOR_GRAY2BGR)
    frame.frame_metadata.frame_number[0] = 15
    frame.frame_metadata.camera_info.rotation[0] = cv2.ROTATE_90_CLOCKWISE
    frame.frame_metadata.timestamps.post_frame_grab_ns[0] = time.perf_counter_ns()
    group = Mock()
    group.to_state.return_value = SimpleNamespace(alive=True, paused=False, recording_in_progress=False)
    group.get_latest_frames.return_value = {'a': frame}
    app = Mock()
    app.camera_group_manager.camera_groups = {'g': group}
    app.realtime_pipeline_manager.pipelines = {}
    monkeypatch.setattr(routes, 'get_freemocap_app', lambda: app)
    monkeypatch.setattr(routes, 'get_last_successful_calibration_toml_path', lambda: original)
    api = FastAPI()
    api.include_router(routes.calibration_router)
    client = TestClient(api)
    request = {'calibration_path': str(original)}

    frame.frame_metadata.timestamps.post_frame_grab_ns[0] = 1
    stale = client.post('/calibration/floor/preview', json=request)
    assert stale.status_code == 200 and stale.json()['camera_id'] is None, stale.text
    assert client.post('/calibration/floor/apply', json=request).status_code == 409
    assert original.read_bytes() == source_bytes

    frame.frame_metadata.timestamps.post_frame_grab_ns[0] = time.perf_counter_ns()
    preview = client.post('/calibration/floor/preview', json=request)
    assert preview.status_code == 200 and preview.json()['camera_id'] == 'a', preview.text
    response = client.post('/calibration/floor/apply', json=request)
    assert response.status_code == 200, response.text
    paths = response.json()
    assert Path(paths['calibration_path']) == original
    assert Path(paths['original_path']).read_bytes() == source_bytes
    assert Path(paths['saved_path']).read_bytes() == original.read_bytes()

    saved = toml.load(original)
    assert saved['a']['distortions'] == camera['distortions']
    assert saved['a']['matrix'] == camera['matrix']
    assert saved['metadata']['groundplane_camera_id'] == 'a'
    result = CalibrationResult.load_anipose_toml(original)
    centres = [cam.extrinsics.world_position for cam in result.cameras]
    np.testing.assert_allclose(np.linalg.norm(centres[1] - centres[0]), 500, atol=1e-8)
    assert all(centre[2] > 0 for centre in centres)
    app.start_recording_all.assert_not_called()
    app.create_posthoc_calibration_pipeline.assert_not_called()
