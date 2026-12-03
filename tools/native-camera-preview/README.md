# Native camera preview

Use this Windows Forms tool to test camera devices independently of FreeMoCap.
It uses FFmpeg DirectShow with the device's unique path. Camera streams start
when selected in the window.

With the .NET 9 SDK and FFmpeg on PATH, run:

```powershell
dotnet run --project tools/native-camera-preview/NativeCameraPreview.csproj
```
