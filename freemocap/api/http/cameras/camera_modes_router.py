import sys
from dataclasses import asdict

from fastapi import APIRouter

from freemocap.core.camera.directshow_modes import get_directshow_device, get_modes, mode_framerate

camera_modes_router = APIRouter(prefix="/camera", tags=["Cameras"])


@camera_modes_router.get("/{camera_id}/modes")
def camera_modes(camera_id: str):
    if sys.platform != "win32":
        return {"modes": []}
    try:
        device = get_directshow_device(camera_id)
    except RuntimeError:
        return {"modes": []}
    return {"modes": [
        {**asdict(mode), "max_fps": mode_framerate(mode, mode.max_fps)}
        for mode in get_modes(device)
    ]}
