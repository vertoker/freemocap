"""Estimate a floor transform from the live board view selected by the user."""

import math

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
    ids = [corner.corner_id for corner in corners]
    minimum = board.n_corners if board.n_corners < 12 else math.ceil(board.n_corners * 0.75)
    if board.n_corners < 4 or len(ids) < minimum or len(set(ids)) != len(ids) or any(i < 0 or i >= board.n_corners for i in ids):
        raise ValueError(f'Floor reference must contain all required corners (at least {minimum} unique board corners)')

    partial = len(ids) != board.n_corners
    object_points = board.corner_positions_board_frame[ids]
    image_points = np.stack([corner.pixel_xy for corner in corners])
    if (not np.isfinite(image_points).all() or np.any(image_points < 0)
            or np.any(image_points >= camera.image_size)
            or np.linalg.matrix_rank(image_points - image_points.mean(axis=0)) < 2):
        raise ValueError('Floor reference has invalid image points')
    if partial:
        full_points = board.corner_positions_board_frame[:, :2].astype(np.float32)
        board_area = cv2.contourArea(cv2.convexHull(full_points))
        covered_area = cv2.contourArea(cv2.convexHull(object_points[:, :2].astype(np.float32)))
        pixel_area = cv2.contourArea(cv2.convexHull(image_points.astype(np.float32)))
        if board_area <= 0 or covered_area < 0.6 * board_area or pixel_area < 2500:
            raise ValueError('Partial floor reference has insufficient board or image coverage')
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
    if not np.isfinite(rms_error) or rms_error > (1.0 if partial else 3.0):
        raise ValueError(f'Floor reference reprojection error is too high ({rms_error:.2f} px)')

    if partial:
        count, rotations, translations, _ = cv2.solvePnPGeneric(
            object_points, image_points, matrix, distortion, flags=cv2.SOLVEPNP_IPPE)
        if count > 1:
            alt_projected, _ = cv2.projectPoints(object_points, rotations[1], translations[1], matrix, distortion)
            alt_rms = float(np.sqrt(np.mean(np.sum((alt_projected[:, 0] - image_points) ** 2, axis=1))))
            alt_normal = cv2.Rodrigues(rotations[1])[0][:, 2]
            normal_angle = np.degrees(np.arccos(np.clip(board_to_camera[:, 2] @ alt_normal, -1.0, 1.0)))
            if alt_rms - rms_error < 0.15 and normal_angle > 10:
                raise ValueError('Partial floor reference has an ambiguous board pose')

    camera_to_world = camera.extrinsics.world_orientation
    origin = camera_to_world @ tvec.ravel() + camera.extrinsics.world_position
    rotation = orient_up_toward_cameras(camera_to_world @ board_to_camera, origin,
                                       np.stack([cam.extrinsics.world_position for cam in cameras]))
    return GroundPlaneResult(origin=origin, rotation_matrix=rotation, method='charuco_clicked')
