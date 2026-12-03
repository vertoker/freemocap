import json
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest


export_module = import_module("freemocap.core.blender.export_to_blender")


@pytest.mark.parametrize(("auto_open", "returncode"), [(False, 0), (True, 0), (True, 1)])
def test_rtmpose_export_publishes_files_before_opening(tmp_path, monkeypatch, auto_open, returncode):
    recording = tmp_path / "recording"
    output = recording / "output_data"
    output.mkdir(parents=True)
    for aspect in ("body", "left_hand", "right_hand", "face"):
        (output / f"rtmpose_{aspect}_3d_xyz.npy").touch()
    blender = tmp_path / "blender.exe"
    blender.touch()
    scene = recording / "recording.blend"
    scene.write_bytes(b"old scene")

    def run_blender(command):
        assert "--python-exit-code" in command
        assert Path(command[command.index("--python") + 1]).name == "run_rtmpose_export.py"
        staged_path, config_json = command[command.index("--") + 1:]
        config = json.loads(config_json)
        assert config["fps"] == 29.97
        assert len(config["tracked_points"]["face"]) == 68
        assert config["formats"] == ["fbx"]
        assert scene.read_bytes() == b"old scene"
        staged = Path(staged_path)
        staged.write_bytes(b"new scene")
        model_folder = staged.parent / "3d_models"
        model_folder.mkdir()
        (model_folder / "recording.fbx").write_bytes(b"new model")
        return Mock(returncode=returncode, communicate=Mock(return_value=(b"", None)))

    def open_blender(command, **_):
        assert command == [str(blender), str(scene)]
        assert scene.read_bytes() == b"new scene"
        assert (recording / "3d_models/recording.fbx").read_bytes() == b"new model"

    monkeypatch.setattr(export_module, "get_recording_framerate", lambda _: 29.97)
    monkeypatch.setattr(export_module, "run_subprocess", run_blender)
    launch = Mock(side_effect=open_blender)
    monkeypatch.setattr(export_module.subprocess, "Popen", launch)

    def export():
        export_module.export_to_blender(
            recording_folder_path=recording,
            detector="rtmpose",
            blender_exe_path=blender,
            open_file_on_completion=auto_open,
            blender_export_config={"formats": ["fbx", "fbx"]},
        )

    if returncode:
        with pytest.raises(RuntimeError, match="Blender RTMPose export failed"):
            export()
        assert scene.read_bytes() == b"old scene"
        assert not (recording / "3d_models").exists()
        launch.assert_not_called()
        return

    export()
    assert scene.read_bytes() == b"new scene"
    assert launch.call_count == int(auto_open)
