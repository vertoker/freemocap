# FFmpeg camera capture and calibration indicators

1. Keep SkellyCam's timestamp synchronization, video recording, and camera settings. On Windows, open DirectShow cameras by device path in FFmpeg and request MJPEG and the configured mode before capture. Apply the saved manual exposure to the same device and preserve the existing rotation path.
2. Port the pair counts and floor indicator into the React calibration module. Count only synchronized frames from the active take and base the floor indicator on a stationary board with common corners in two cameras.
3. Preserve the calibration failure message for disconnected camera groups. Test camera startup, cleanup, settings, and recording with the four physical cameras, then build the Windows distribution and push the verified changes to the fork.
