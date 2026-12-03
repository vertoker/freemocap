# Windows camera capture

FreeMoCap installs its FFmpeg DirectShow adapter at backend startup on Windows. The
adapter runs inside each existing SkellyCam camera worker; SkellyCam still manages
frame synchronization, rotation, shared memory, preview, and recording. Other
platforms continue using the upstream capture backend. The hook targets the
SkellyCam version pinned in `uv.lock`; changes to its worker imports should be
checked when upgrading that dependency.

FFmpeg must be available on PATH or bundled inside the PyInstaller application.
To bundle it for a Windows build, set `FREEMOCAP_FFMPEG_DIR` to the directory
containing `ffmpeg.exe` and `ffprobe.exe` before running PyInstaller.
The selected camera is resolved from the path-based
SkellyCam camera ID, then mapped to the matching DirectShow USB instance; duplicate
or missing matches cause startup to fail rather than opening a different camera.
The adapter requests MJPEG at the selected resolution and frame rate, defaulting
to 30 fps when the configured rate is automatic. Cameras must support the requested
mode. DirectShow IAMCameraControl sets exposure on that device, including later
manual or automatic exposure changes. Resolution or frame rate changes require a
camera-group restart because the group's frame buffers have fixed dimensions.

FFmpeg decodes frames before they reach SkellyCam's grab timestamp. As with other
software synchronization, that timestamp is an approximation and its latency and
accuracy should be checked for the hardware in use.
