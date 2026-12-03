import asyncio
import importlib.util
import json
import logging
import time
from copy import deepcopy
from pathlib import Path

import cv2
import toml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ConfigDict
from skellycam.core.recorders.videos.parse_video_filename import VIDEO_EXTENSIONS
from skellycam.core.recorders.videos.recording_info import RecordingInfo
from skellytracker.core.detectors.keypoint_detectors.charuco import CharucoBoardDefinition

from freemocap.app.freemocap_application import get_freemocap_app
from freemocap.core.tasks.calibration.calibration_task_config import PosthocCalibrationPipelineConfig
from freemocap.core.tasks.calibration.shared.calibration_paths import get_last_successful_calibration_toml_path
from freemocap.core.tasks.calibration.shared.calibration_result import CalibrationResult
from freemocap.core.tasks.calibration.shared.charuco_floor_reference import FloorReference, FLOOR_REFERENCE_FILENAME
from freemocap.core.tasks.calibration.shared.live_floor_alignment import find_live_floor, save_live_floor
from freemocap.pubsub.pubsub_topics import (
    CalibrationRecordingStateMessage,
    CalibrationRecordingStateTopic,
)
from freemocap.system.default_paths import FREEMOCAP_TEST_DATA_PATH
from freemocap.utilities.toml_mixin import numpy_to_python

logger = logging.getLogger(__name__)

calibration_router = APIRouter(prefix="/calibration", tags=["Capture Volume Calibration"])


# ==================== Request/Response Models ====================


class CalibrationConfigRequest(BaseModel):
    config: PosthocCalibrationPipelineConfig


class CalibrationConfigResponse(BaseModel):
    success: bool
    message: str | None = None


def _calibrate_request_schema_extra(schema: dict) -> None:
    schema["examples"] = [CalibrateRecordingRequest.create_test_data_request().model_dump(by_alias=True)]


class CalibrateRecordingRequest(BaseModel):
    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra=_calibrate_request_schema_extra,
    )
    calibration_config: PosthocCalibrationPipelineConfig = Field(
        alias="calibrationTaskConfig",
        default_factory=PosthocCalibrationPipelineConfig,
    )
    calibration_recording_directory: str | None = Field(
        alias="calibrationRecordingDirectory",
        description="Optional directory for calibration recording, if None/null use most recent successful recording", )

    def to_recording_info(self) -> RecordingInfo:
        if self.calibration_recording_directory is None:
            raise RuntimeError("CalibrationConfig.calibration_recording_directory not set")
        recording_dir = Path(self.calibration_recording_directory).expanduser()
        return RecordingInfo(
            recording_directory=str(recording_dir.parent),
            recording_name=recording_dir.stem,
            mic_device_index=-1,
        )

    @classmethod
    def create_test_data_request(cls) -> "CalibrateRecordingRequest":
        config = PosthocCalibrationPipelineConfig()

        config.charuco_board.squares_x = 7
        config.charuco_board.squares_y = 5
        config.charuco_board.square_length_mm = 54
        return cls(calibration_config=config,
                   calibration_recording_directory=FREEMOCAP_TEST_DATA_PATH)


class StopCalibrationRecordingRequest(BaseModel):
    calibration_config: PosthocCalibrationPipelineConfig = Field(alias="calibrationTaskConfig")
    floor_reference: FloorReference | None = Field(default=None, alias="floorReference")


class StartCalibrationRecordingResponse(BaseModel):
    success: bool
    message: str | None = None


class CalibrateRecordingResponse(BaseModel):
    success: bool
    message: str | None = None
    results: dict | None = None
    pipeline_id: str | None = None


class PyceresAvailabilityResponse(BaseModel):
    available: bool
    message: str | None = None


class LiveFloorRequest(BaseModel):
    calibration_path: str
    fallback_board: CharucoBoardDefinition = Field(default_factory=CharucoBoardDefinition.create_letter_size_5x3)


# ==================== Helpers ====================


def _reject_if_recording_directory_not_empty(recording_info: RecordingInfo) -> None:
    """Refuse to start a NEW calibration recording into a directory that already holds videos.

    Starting a recording in a populated `synchronized_videos/` would mix videos from
    different capture sessions (different camera sets / frame counts), which silently breaks
    the posthoc calibration pipeline. Under normal operation the frontend mints a fresh
    timestamped directory, so this only fires on a regression or a misbehaving client.

    Builds the path manually rather than via `RecordingInfo.videos_folder` /
    `full_recording_path`, because those properties `mkdir(...)` as a side effect and a
    refusal must not create empty directories.
    """
    videos_dir = (
        Path(recording_info.recording_directory).expanduser()
        / recording_info.recording_name
        / "synchronized_videos"
    )
    if not videos_dir.is_dir():
        return
    existing_videos = sorted(
        p for p in videos_dir.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    )
    if existing_videos:
        file_list = ", ".join(p.name for p in existing_videos)
        raise HTTPException(
            status_code=409,
            detail=(
                f"Refusing to start a calibration recording in '{videos_dir.parent}': its "
                f"synchronized_videos/ already contains {len(existing_videos)} video file(s) "
                f"({file_list}). Starting a new recording here would mix videos from different "
                f"sessions. Use a fresh recording directory."
            ),
        )


# ==================== Endpoints ====================


async def _live_floor(request: LiveFloorRequest, *, apply: bool) -> dict:
    app = get_freemocap_app()
    groups = list(app.camera_group_manager.camera_groups.values())
    source = Path(request.calibration_path).expanduser().resolve()
    if source.suffix.lower() != '.toml' or not source.is_file():
        raise HTTPException(404, 'The selected calibration TOML could not be found.')
    try:
        source_bytes = source.read_bytes()
        data = toml.loads(source_bytes.decode('utf-8-sig'))
        metadata = data.setdefault('metadata', {})
        board = metadata.get('board', {})
        if not {'squares_x', 'squares_y', 'square_length_mm'} <= board.keys():
            metadata['board'] = {**request.fallback_board.model_dump(round_trip=True), **board}
        calibration = CalibrationResult.from_anipose_data(data)
    except (OSError, ValueError, TypeError, KeyError, cv2.error) as error:
        raise HTTPException(422, f'Could not read the selected calibration: {error}') from error

    frames = {}
    for group in groups:
        state = group.to_state()
        if state.recording_in_progress:
            raise HTTPException(409, 'Set the floor when the cameras are idle.')
        if not state.alive or state.paused:
            continue
        try:
            latest = group.get_latest_frames() or {}
        except (ValueError, IndexError):
            continue
        # SkellyCam reuses these buffers for the video preview on this event loop.
        for camera_id in calibration.camera_ids:
            frame = latest.get(camera_id)
            if frame is not None and 0 <= time.perf_counter_ns() - int(
                frame.frame_metadata.timestamps.post_frame_grab_ns[0]
            ) <= 1_000_000_000:
                frames[camera_id] = frame.copy()

    camera_tables = {table.get('id', table['name']): table for key, table in data.items() if key != 'metadata'}
    try:
        detection = await asyncio.to_thread(find_live_floor, calibration, camera_tables, frames)
    except (ValueError, cv2.error) as error:
        raise HTTPException(422, f'Could not detect the ChArUco board: {error}') from error
    if not apply:
        return {'camera_id': detection[0].camera_name if detection else None}
    if detection is None:
        raise HTTPException(409, 'No calibrated camera has a fresh view of the complete board.')
    if any(group.to_state().recording_in_progress for group in app.camera_group_manager.camera_groups.values()):
        raise HTTPException(409, 'Set the floor when the cameras are idle.')

    reference, ground = detection
    active = get_last_successful_calibration_toml_path().resolve()
    try:
        if source.read_bytes() != source_bytes:
            raise HTTPException(409, 'The calibration changed. Check the board again and retry.')
        saved, original = save_live_floor(source=source, active=active, source_bytes=source_bytes, data=data,
                                          camera_tables=camera_tables, calibration=calibration,
                                          reference=reference, ground=ground)
    except OSError as error:
        raise HTTPException(500, f'Could not save the floor calibration: {error}') from error

    manager = app.realtime_pipeline_manager
    for pipeline in manager.pipelines.values():
        config = pipeline.config
        aggregator = config.aggregator_config
        configured_path = aggregator.calibration_toml_path
        if configured_path and Path(configured_path).resolve() == source and source != active:
            manager.update_pipeline_config(pipeline_id=pipeline.id, new_config=config.model_copy(update={
                'aggregator_config': aggregator.model_copy(update={'calibration_toml_path': str(active)}),
            }))

    return {'calibration_path': str(active), 'saved_path': str(saved), 'original_path': str(original),
            'camera_id': reference.camera_name}


@calibration_router.post('/floor/preview')
async def preview_live_floor(request: LiveFloorRequest) -> dict:
    return await _live_floor(request, apply=False)


@calibration_router.post('/floor/apply')
async def apply_live_floor(request: LiveFloorRequest) -> dict:
    return await _live_floor(request, apply=True)


@calibration_router.post("/recording/start")
async def start_calibration_recording(
        request: CalibrateRecordingRequest,
) -> StartCalibrationRecordingResponse:
    """Start calibration recording with given config."""
    try:
        recording_info = request.to_recording_info()
        _reject_if_recording_directory_not_empty(recording_info)
        app = get_freemocap_app()
        preview_ids = app.realtime_pipeline_manager.start_calibration_previews(
            camera_groups=list(app.camera_group_manager.camera_groups.values()),
            board=request.calibration_config.charuco_board,
        )
        try:
            await app.start_recording_all(recording_info=recording_info)
        except Exception:
            app.realtime_pipeline_manager.stop_calibration_previews(preview_ids)
            raise
        logger.info(f"Starting calibration recording: {recording_info}")

        # Notify realtime pipelines that a calibration recording has started
        # so the CharucoRecorderNode can begin buffering observations.
        for pipeline in app.realtime_pipeline_manager.pipelines.values():
            if pipeline.alive:
                pipeline.pubsub.publish(
                    CalibrationRecordingStateTopic,
                    CalibrationRecordingStateMessage(
                        recording_info=recording_info,
                        is_active=True,
                    ),
                )
                logger.debug(
                    f"Published CalibrationRecordingState(is_active=True) "
                    f"to pipeline [{pipeline.id}]"
                )
                # Pause skeleton inference so the realtime pipeline keeps up and
                # caches as many Charuco observations as possible. Best-effort —
                # a failure here must NOT abort the calibration recording, since
                # posthoc calibration re-detects any frame the cache lacks.
                try:
                    pipeline.enter_calibration_charuco_only_mode(board=request.calibration_config.charuco_board)
                except Exception:
                    logger.exception(
                        f"Failed to enter Charuco-only mode for pipeline "
                        f"[{pipeline.id}] — continuing with its existing tracker settings"
                    )

        return StartCalibrationRecordingResponse(success=True, message="Recording started")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error starting calibration recording: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@calibration_router.post("/recording/stop")
async def stop_calibration_recording(
        request: StopCalibrationRecordingRequest,
) -> dict:
    """Stop current calibration recording and launch posthoc calibration pipeline."""
    app = get_freemocap_app()
    try:
        recording_info = await app.stop_recording_all()
        if recording_info is None:
            app.realtime_pipeline_manager.stop_calibration_previews()
            logger.warning("No active recording to stop")
            return {"success": True}

        # Notify realtime pipelines that calibration recording has stopped
        # so the CharucoRecorderNode flushes its buffer to the cache file.
        for pipeline in app.realtime_pipeline_manager.pipelines.values():
            if pipeline.alive:
                pipeline.pubsub.publish(
                    CalibrationRecordingStateTopic,
                    CalibrationRecordingStateMessage(
                        recording_info=recording_info,
                        is_active=False,
                    ),
                )
                logger.debug(
                    f"Published CalibrationRecordingState(is_active=False) "
                    f"to pipeline [{pipeline.id}]"
                )
                # Restore skeleton inference paused at recording start.
                try:
                    pipeline.exit_calibration_charuco_only_mode()
                except Exception:
                    logger.exception(
                        f"Failed to restore skeleton inference for pipeline "
                        f"[{pipeline.id}]"
                    )

        app.realtime_pipeline_manager.stop_calibration_previews()
        logger.info(f"Recording stopped - saved to: {recording_info.full_recording_path}")
        if request.floor_reference is not None:
            reference_path = Path(recording_info.full_recording_path) / FLOOR_REFERENCE_FILENAME
            reference = request.floor_reference.model_dump(round_trip=True)
            reference_path.write_text(json.dumps(numpy_to_python(reference), indent=2), encoding='utf-8')
        pipeline = await app.create_posthoc_calibration_pipeline(
            recording_info=recording_info,
            calibration_config=request.calibration_config,
        )
        logger.info("Calibration recording stopped, posthoc calibration pipeline launched")
        return {
            "success": True,
            "pipeline_id": pipeline.id,
            "recording_name": recording_info.recording_name,
            "recording_path": str(recording_info.full_recording_path),
        }
    except Exception as e:
        logger.exception(f"Error stopping calibration recording: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@calibration_router.get("/solver-methods/pyceres-availability")
def get_pyceres_availability() -> PyceresAvailabilityResponse:
    """Check whether the optional `pyceres` package (required by the 'Accurate' solver) is installed."""
    if importlib.util.find_spec("pyceres") is not None:
        return PyceresAvailabilityResponse(available=True)
    return PyceresAvailabilityResponse(
        available=False,
        message="The 'pyceres' package is not installed in this environment.",
    )


@calibration_router.post("/recording/calibrate")
async def calibrate_recording(request: CalibrateRecordingRequest) -> CalibrateRecordingResponse:
    """Process and calibrate a previously recorded session."""
    app = get_freemocap_app()
    try:

        recording_info = request.to_recording_info()
        pipeline = await app.create_posthoc_calibration_pipeline(
            recording_info=recording_info,
            calibration_config=request.calibration_config,
        )
        logger.info(f"Calibrating recording at: {recording_info.full_recording_path} with calibration config:\n {request.calibration_config.model_dump_json(indent=2)}")
        return CalibrateRecordingResponse(
            success=True,
            message="Calibration pipeline launched",
            results={},
            pipeline_id=pipeline.id,
        )
    except Exception as e:
        logger.exception(f"Error calibrating recording: {e}")
        raise HTTPException(status_code=500, detail=str(e))
