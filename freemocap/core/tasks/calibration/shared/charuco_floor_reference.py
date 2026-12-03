"""Estimate a floor transform from the live board view selected by the user."""

import cv2
import numpy as np
from skellytracker.core.detectors.keypoint_detectors.charuco import CharucoBoardDefinition

from freemocap.core.tasks.calibration.charuco_board.charuco_corners import CharucoCornersObservation
from freemocap.core.tasks.calibration.shared.camera_model import CameraModel
from freemocap.core.tasks.calibration.shared.groundplane_alignment import GroundPlaneResult
from freemocap.core.tasks.calibration.shared.groundplane_math import orient_up_toward_cameras

FLOOR_REFERENCE_FILENAME = 'charuco_floor_reference.json'


class FloorReference(CharucoCornersObservation):
    board: CharucoBoardDefinition
    image_size: tuple[int, int]


def estimate_floor_from_reference(
    *, cameras: list[CameraModel], board: CharucoBoardDefinition, reference: FloorReference,
    distortion: np.ndarray | None = None,
) -> GroundPlaneResult:
    if reference.board != board:
        raise ValueError('Floor reference was captured with a different ChArUco board definition')
    camera = next((cam for cam in cameras if cam.id == reference.camera_name), None)
    if camera is None or camera.image_size != reference.image_size:
        raise ValueError(f'Floor reference does not match calibrated camera {reference.camera_name} and its image size')
    corners = sorted(reference.corners, key=lambda corner: corner.corner_id)
    if board.n_corners < 4 or [corner.corner_id for corner in corners] != list(range(board.n_corners)):
        raise ValueError(f'Floor reference must contain all {board.n_corners} board corners')

    object_points = board.corner_positions_board_frame
    image_points = np.stack([corner.pixel_xy for corner in corners])
    if (not np.isfinite(image_points).all() or np.any(image_points < 0)
            or np.any(image_points >= camera.image_size)
            or np.linalg.matrix_rank(image_points - image_points.mean(axis=0)) < 2):
        raise ValueError('Floor reference has invalid image points')
    matrix = camera.intrinsics.to_camera_matrix()
    if distortion is None:
        distortion = camera.intrinsics.to_dist_coeffs_5()
    ok, rvec, tvec = cv2.solvePnP(object_points, image_points, matrix, distortion, flags=cv2.SOLVEPNP_IPPE)
    if not ok or not np.isfinite(rvec).all() or not np.isfinite(tvec).all():
        raise ValueError('Could not estimate the floor board pose')

    board_to_camera = cv2.Rodrigues(rvec)[0]
    if np.any((object_points @ board_to_camera.T + tvec.ravel())[:, 2] <= 0):
        raise ValueError('Estimated floor board is behind the camera')
    projected, _ = cv2.projectPoints(object_points, rvec, tvec, matrix, distortion)
    rms_error = float(np.sqrt(np.mean(np.sum((projected[:, 0] - image_points) ** 2, axis=1))))
    if not np.isfinite(rms_error) or rms_error > 3.0:
        raise ValueError(f'Floor reference reprojection error is too high ({rms_error:.2f} px)')

    camera_to_world = camera.extrinsics.world_orientation
    origin = camera_to_world @ tvec.ravel() + camera.extrinsics.world_position
    rotation = orient_up_toward_cameras(camera_to_world @ board_to_camera, origin,
                                       np.stack([cam.extrinsics.world_position for cam in cameras]))
    return GroundPlaneResult(origin=origin, rotation_matrix=rotation, method='charuco_clicked')
