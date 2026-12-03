import cv2
import numpy as np
import pytest
from scipy.spatial.transform import Rotation
from skellytracker.core.detectors.keypoint_detectors.charuco import CharucoBoardDefinition

from freemocap.core.tasks.calibration.shared.camera_extrinsics import CameraExtrinsics
from freemocap.core.tasks.calibration.shared.camera_intrinsics import CameraIntrinsics
from freemocap.core.tasks.calibration.shared.camera_model import CameraModel
from freemocap.core.tasks.calibration.shared.groundplane_alignment import apply_groundplane_to_cameras


def test_full_board_from_one_camera_sets_floor_without_changing_relative_cameras():
    from freemocap.core.tasks.calibration.shared.charuco_floor_reference import FloorReference, estimate_floor_from_reference

    board = CharucoBoardDefinition.create_test_data_7x5()
    cameras = [
        CameraModel(id=f'cam{i}', index=i, image_size=(1280, 720),
                    intrinsics=CameraIntrinsics.from_image_size(width=1280, height=720),
                    extrinsics=CameraExtrinsics.from_rodrigues(
                        rvec=np.array([0.0, i * 0.1, 0.0]), tvec=np.array([-300.0 * i, 0, 0]),
                    ))
        for i in range(3)
    ]
    camera = cameras[1]
    origin = np.array([0.0, -100.0, 1800.0])
    rotation = Rotation.from_euler('x', 30, degrees=True).as_matrix()
    world_points = board.corner_positions_board_frame @ rotation.T + origin
    pixels, _ = cv2.projectPoints(world_points, camera.extrinsics.rodrigues_vector,
                                  camera.extrinsics.translation, camera.intrinsics.to_camera_matrix(),
                                  camera.intrinsics.to_dist_coeffs_5())
    reference = FloorReference(camera_name=camera.id, frame_index=42, image_size=camera.image_size,
                               board=board, corners=[{'corner_id': i, 'pixel_xy': p.ravel().tolist()}
                                                    for i, p in enumerate(pixels)])
    ground = estimate_floor_from_reference(cameras=cameras, board=board, reference=reference)
    aligned = apply_groundplane_to_cameras(cameras, ground)

    np.testing.assert_allclose(ground.origin, origin, atol=1e-5)
    np.testing.assert_allclose((world_points - ground.origin) @ ground.rotation_matrix[:, 2], 0, atol=1e-5)
    assert [cam.index for cam in aligned] == [0, 1, 2]
    for before, after in zip(cameras, aligned):
        np.testing.assert_allclose(after.extrinsics.rotation_matrix @ ground.rotation_matrix.T,
                                   before.extrinsics.rotation_matrix, atol=1e-8)
        np.testing.assert_allclose(ground.rotation_matrix @ after.extrinsics.world_position + ground.origin,
                                   before.extrinsics.world_position, atol=1e-5)

    with pytest.raises(ValueError, match='all .* corners'):
        estimate_floor_from_reference(cameras=cameras, board=board,
                                      reference=reference.model_copy(update={'corners': reference.corners[:-1]}))
