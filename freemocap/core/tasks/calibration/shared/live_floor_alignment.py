"""Align an existing camera rig using a fresh ChArUco image."""

import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

import cv2
import numpy as np
import toml

from freemocap.core.tasks.calibration.shared.calibration_result import CalibrationResult
from freemocap.core.tasks.calibration.shared.charuco_floor_reference import FloorReference, estimate_floor_from_reference
from freemocap.core.tasks.calibration.shared.groundplane_alignment import GroundPlaneResult, apply_groundplane_to_cameras
from freemocap.utilities.toml_mixin import numpy_to_python

logger = logging.getLogger(__name__)


def find_live_floor(
    calibration: CalibrationResult, camera_tables: dict, frames: dict[str, np.recarray],
) -> tuple[FloorReference, GroundPlaneResult] | None:
    if not frames:
        return None
    board = calibration.board
    detector = cv2.aruco.CharucoDetector(cv2.aruco.CharucoBoard(
        (board.squares_x, board.squares_y), board.square_length_mm,
        board.aruco_marker_length_mm, board.aruco_dictionary,
    ))
    for camera in calibration.cameras:
        frame = frames.get(camera.id)
        if frame is None:
            continue
        image = frame.image[0]
        rotation = int(frame.frame_metadata.camera_info.rotation[0])
        if rotation != -1:
            image = cv2.rotate(image, rotation)
        if image.shape[1::-1] != camera.image_size:
            continue

        corners, ids, _, _ = detector.detectBoard(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
        if ids is None or len(ids) != board.n_corners:
            continue
        reference = FloorReference(
            board=board, camera_name=camera.id, image_size=camera.image_size,
            frame_index=int(frame.frame_metadata.frame_number[0]),
            corners=[{'corner_id': int(i), 'pixel_xy': pixel} for i, pixel in zip(ids.ravel(), corners.reshape(-1, 2))],
        )
        distortion = np.asarray(camera_tables[camera.id]['distortions'], dtype=np.float64)
        try:
            ground = estimate_floor_from_reference(
                cameras=calibration.cameras, board=board, reference=reference, distortion=distortion,
            )
        except (ValueError, cv2.error) as error:
            logger.debug('Camera %s: unusable floor reference: %s', camera.id, error)
            continue
        return reference, ground
    return None


def _replace_file(path: Path, contents: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(contents)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def save_live_floor(
    *, source: Path, active: Path, source_bytes: bytes, data: dict, camera_tables: dict,
    calibration: CalibrationResult, reference: FloorReference, ground: GroundPlaneResult,
) -> tuple[Path, Path]:
    """Publish the aligned copy and preserve the original, including unmodeled TOML data."""
    for camera in apply_groundplane_to_cameras(calibration.cameras, ground):
        pose = camera.extrinsics
        camera_tables[camera.id].update(
            rotation=pose.rodrigues_vector.tolist(), translation=pose.translation.tolist(),
            world_position=pose.world_position.tolist(), world_orientation=pose.world_orientation.tolist(),
        )
    metadata = data['metadata']
    metadata.pop('groundplane_recording_id', None)
    metadata.update(
        groundplane_applied=True, groundplane_method=ground.method,
        groundplane_camera_id=reference.camera_name, groundplane_frame_number=reference.frame_index,
        groundplane_result=numpy_to_python(ground.to_dict()),
    )
    active.parent.mkdir(parents=True, exist_ok=True)
    suffix = uuid4().hex[:8]
    saved = active.parent / f'{source.stem}_floor_{suffix}.toml'
    original = source
    if source == active:
        original = active.parent / f'calibration_before_floor_{suffix}.toml'
        original.write_bytes(source_bytes)
    metadata['groundplane_source_calibration'] = str(original)
    contents = toml.dumps(data).encode('utf-8')
    saved.write_bytes(contents)
    _replace_file(active, contents)
    return saved, original
