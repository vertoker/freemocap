from unittest.mock import patch, MagicMock, AsyncMock
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from skellycam.core.recorders.videos.recording_info import RecordingInfo

from freemocap.api.http.calibration.calibration_router import calibration_router
from freemocap.core.tasks.calibration.shared.charuco_floor_reference import FloorReference, FLOOR_REFERENCE_FILENAME
from freemocap.pubsub.pubsub_topics import (
    CalibrationRecordingStateMessage,
    CalibrationRecordingStateTopic,
)


@pytest.fixture
def mock_app():
    """Mock FreemocapApplication with a realtime pipeline that has pubsub."""
    app = MagicMock()
    app.start_recording_all = AsyncMock()
    app.stop_recording_all = AsyncMock(return_value=RecordingInfo(
        recording_directory="/tmp/test",
        recording_name="test_recording",
    ))
    app.create_posthoc_calibration_pipeline = AsyncMock(return_value=MagicMock(id="pipe_123"))

    # Mock realtime pipeline manager with one alive pipeline
    mock_pipeline = MagicMock()
    mock_pipeline.alive = True
    mock_pipeline.pubsub = MagicMock()
    mock_pipeline.pubsub.publish = MagicMock()

    app.realtime_pipeline_manager = MagicMock()
    app.realtime_pipeline_manager.pipelines = {"pipe_1": mock_pipeline}

    return app


@pytest.fixture
def client(mock_app):
    from fastapi import FastAPI
    test_app = FastAPI()
    test_app.include_router(calibration_router)

    with patch(
        "freemocap.api.http.calibration.calibration_router.get_freemocap_app",
        return_value=mock_app,
    ):
        with patch(
            "freemocap.api.http.calibration.calibration_router._reject_if_recording_directory_not_empty",
            return_value=None,
        ):
            yield TestClient(test_app)


class TestCalibrationRecordingStatePublishing:
    def test_selected_floor_reference_is_available_when_the_solver_starts(self, client, mock_app, tmp_path):
        recording_info = RecordingInfo(recording_directory=str(tmp_path), recording_name='floor-reference')
        mock_app.stop_recording_all.return_value = recording_info
        board = {'squares_x': 5, 'squares_y': 3, 'square_length_mm': 55}
        reference = {
            'camera_name': 'e2ef', 'frame_index': 512, 'image_size': [720, 1280], 'board': board,
            'corners': [{'corner_id': i, 'pixel_xy': [100 + 50 * (i % 4), 400 + 60 * (i // 4)]} for i in range(8)],
        }

        async def create_pipeline(**kwargs):
            path = Path(kwargs['recording_info'].full_recording_path) / FLOOR_REFERENCE_FILENAME
            saved = FloorReference.model_validate_json(path.read_text(encoding='utf-8'))
            assert saved.camera_name == 'e2ef'
            assert saved.frame_index == 512
            assert saved.image_size == (720, 1280)
            assert saved.corner_ids == list(range(8))
            return MagicMock(id='floor-pipeline')

        mock_app.create_posthoc_calibration_pipeline.side_effect = create_pipeline
        response = client.post('/calibration/recording/stop', json={
            'calibrationTaskConfig': {'charucoBoard': board}, 'floorReference': reference,
        })
        assert response.status_code == 200, response.text
        assert response.json()['pipeline_id'] == 'floor-pipeline'

    def test_start_publishes_recording_state(self, client, mock_app):
        """POST /calibration/recording/start publishes is_active=True."""
        response = client.post("/calibration/recording/start", json={
            "calibrationTaskConfig": {
                "charucoBoard": {
                    "squares_x": 7,
                    "squares_y": 5,
                    "square_length_mm": 54,
                    "marker_length_ratio": 0.8,
                    "aruco_dictionary_enum": 10,  # cv2.aruco.DICT_4X4_250
                }
            },
            "calibrationRecordingDirectory": "/tmp/test",
        })
        assert response.status_code == 200
        preview_call = mock_app.realtime_pipeline_manager.start_calibration_previews.call_args
        assert preview_call.kwargs["board"].squares_x == 7
        assert preview_call.kwargs["board"].squares_y == 5

        # Verify publish was called on each alive pipeline
        for pipeline in mock_app.realtime_pipeline_manager.pipelines.values():
            pipeline.pubsub.publish.assert_called()
            call_args = pipeline.pubsub.publish.call_args
            # topic_type should be CalibrationRecordingStateTopic
            assert call_args[0][0] is CalibrationRecordingStateTopic
            # message should be CalibrationRecordingStateMessage(is_active=True)
            assert isinstance(call_args[0][1], CalibrationRecordingStateMessage)
            assert call_args[0][1].is_active is True

    def test_stop_publishes_recording_state(self, client, mock_app):
        """POST /calibration/recording/stop publishes is_active=False."""
        response = client.post("/calibration/recording/stop", json={
            "calibrationTaskConfig": {
                "charucoBoard": {
                    "squares_x": 7,
                    "squares_y": 5,
                    "square_length_mm": 54,
                    "marker_length_ratio": 0.8,
                    "aruco_dictionary_enum": 10,  # cv2.aruco.DICT_4X4_250
                }
            },
        })
        assert response.status_code == 200
        mock_app.realtime_pipeline_manager.stop_calibration_previews.assert_called_once_with()

        # Verify publish was called on each alive pipeline
        for pipeline in mock_app.realtime_pipeline_manager.pipelines.values():
            pipeline.pubsub.publish.assert_called()
            call_args = pipeline.pubsub.publish.call_args
            assert call_args[0][0] is CalibrationRecordingStateTopic
            assert isinstance(call_args[0][1], CalibrationRecordingStateMessage)
            assert call_args[0][1].is_active is False
