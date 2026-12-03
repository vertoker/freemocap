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
                                      reference=reference.model_copy(update={'corners': reference.corners[:17]}))


def test_partial_floor_board_uses_detected_ids_and_rejects_bad_geometry():
    from freemocap.core.tasks.calibration.shared.charuco_floor_reference import FloorReference, estimate_floor_from_reference

    board = CharucoBoardDefinition.create_test_data_7x5()
    camera = CameraModel(id='cam', index=0, image_size=(1280, 720),
                         intrinsics=CameraIntrinsics.from_image_size(width=1280, height=720),
                         extrinsics=CameraExtrinsics.from_rodrigues(rvec=np.zeros(3), tvec=np.zeros(3)))
    rvec = np.array([0.6, 0.3, 0.0])
    tvec = np.array([-100.0, -100.0, 900.0])
    pixels, _ = cv2.projectPoints(board.corner_positions_board_frame, rvec, tvec,
                                  camera.intrinsics.to_camera_matrix(), camera.intrinsics.to_dist_coeffs_5())
    ids = [i for i in range(24) if i not in (1, 4, 7, 10, 13, 16)]
    reference = FloorReference(camera_name='cam', frame_index=42, image_size=camera.image_size, board=board,
                               corners=[{'corner_id': i, 'pixel_xy': pixels[i].ravel()} for i in ids])
    ground = estimate_floor_from_reference(cameras=[camera], board=board, reference=reference)
    np.testing.assert_allclose(ground.origin, tvec, atol=1e-4)
    np.testing.assert_allclose(abs(ground.rotation_matrix[:, 2] @ cv2.Rodrigues(rvec)[0][:, 2]), 1, atol=1e-6)
    duplicate = reference.model_copy(update={'corners': reference.corners[:-1] + [reference.corners[0]]})
    with pytest.raises(ValueError):
        estimate_floor_from_reference(cameras=[camera], board=board, reference=duplicate)

    tiny = reference.model_copy(update={'corners': [corner.model_copy(update={'pixel_xy': np.array([640., 360.]) + (corner.pixel_xy - np.array([640., 360.])) * 0.1}) for corner in reference.corners]})
    with pytest.raises(ValueError, match='coverage'):
        estimate_floor_from_reference(cameras=[camera], board=board, reference=tiny)
    bad = reference.model_copy(update={'corners': [corner.model_copy(update={'pixel_xy': corner.pixel_xy + np.array([15., 0.])}) if i == 0 else corner for i, corner in enumerate(reference.corners)]})
    with pytest.raises(ValueError, match='reprojection'):
        estimate_floor_from_reference(cameras=[camera], board=board, reference=bad)

    far_pixels, _ = cv2.projectPoints(board.corner_positions_board_frame, np.array([0.1, 0.0, 0.0]),
                                      np.array([-145., -87., 5000.]), camera.intrinsics.to_camera_matrix(), None)
    ambiguous = reference.model_copy(update={'corners': [corner.model_copy(update={'pixel_xy': far_pixels[corner.corner_id].ravel()}) for corner in reference.corners]})
    with pytest.raises(ValueError, match='ambiguous'):
        estimate_floor_from_reference(cameras=[camera], board=board, reference=ambiguous)
