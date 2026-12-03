using System.ComponentModel;
using System.Diagnostics;
using System.Text;
using System.Text.RegularExpressions;

namespace NativeCameraPreview;

internal sealed record CameraDevice(string Name, string Path)
{
    public bool IsVirtual => Path.StartsWith("@device_sw_", StringComparison.OrdinalIgnoreCase);
}

internal enum CaptureMode
{
    Mjpeg720,
    MjpegVga,
    DeviceDefault,
}

internal static class Dshow
{
    public static Process Start(params string[] args)
    {
        var local = Path.Combine(AppContext.BaseDirectory, "ffmpeg.exe");
        var command = new ProcessStartInfo(File.Exists(local) ? local : "ffmpeg.exe")
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardErrorEncoding = Encoding.UTF8,
        };
        foreach (var arg in args)
            command.ArgumentList.Add(arg);
        try
        {
            return Process.Start(command) ?? throw new InvalidOperationException("Не удалось запустить FFmpeg.");
        }
        catch (Win32Exception error)
        {
            throw new InvalidOperationException("Не удалось запустить ffmpeg.exe. Проверьте PATH или положите FFmpeg рядом с приложением.", error);
        }
    }

    public static void Stop(Process process)
    {
        try
        {
            if (!process.HasExited)
                process.Kill();
        }
        catch (InvalidOperationException) when (process.HasExited) { }
        catch (Win32Exception) when (process.HasExited) { }
    }
}

internal sealed class CameraCapture : IAsyncDisposable
{
    public const int Width = 640;
    public const int Height = 360;
    public const int FrameBytes = Width * Height * 3;

    private readonly Process process;
    private readonly CancellationTokenSource stopping = new();
    private readonly TaskCompletionSource firstFrame = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly object frameLock = new();
    private byte[] latest = new byte[FrameBytes];
    private long framesReceived;

    private CameraCapture(Process process)
    {
        this.process = process;
        Completion = Task.Run(ReadFramesAsync);
    }

    public Task<string?> Completion { get; }
    public long FramesReceived => Interlocked.Read(ref framesReceived);
    public event Action? FrameReady;

    public static CameraCapture Start(CameraDevice device, CaptureMode mode)
    {
        List<string> args = ["-hide_banner", "-nostdin", "-nostats", "-loglevel", "warning", "-filter_threads", "1",
            "-rtbufsize", "64M", "-f", "dshow", "-threads", "1"];
        if (!device.IsVirtual && mode != CaptureMode.DeviceDefault)
        {
            args.AddRange(["-vcodec", "mjpeg", "-video_size", mode == CaptureMode.Mjpeg720 ? "1280x720" : "640x480"]);
            if (mode == CaptureMode.Mjpeg720)
                args.AddRange(["-framerate", "30"]);
        }
        args.AddRange(["-i", $"video={device.Path}", "-an", "-vf",
            $"scale={Width}:{Height}:force_original_aspect_ratio=decrease:flags=fast_bilinear,pad={Width}:{Height}:(ow-iw)/2:(oh-ih)/2",
            "-fps_mode", "passthrough", "-pix_fmt", "bgr24", "-c:v", "rawvideo", "-threads", "1", "-f", "rawvideo", "pipe:1"]);
        return new CameraCapture(Dshow.Start([.. args]));
    }

    public bool CopyFrame(byte[] destination, ref long lastSeen)
    {
        lock (frameLock)
        {
            if (framesReceived == lastSeen)
                return false;
            latest.CopyTo(destination, 0);
            lastSeen = framesReceived;
            return true;
        }
    }

    public async Task WaitForFirstFrameAsync(TimeSpan timeout)
    {
        var finished = await Task.WhenAny(firstFrame.Task, Completion).WaitAsync(timeout);
        if (finished == Completion && !firstFrame.Task.IsCompleted)
            throw new IOException(await Completion ?? "Камера завершила работу до первого кадра.");
    }

    private async Task<string?> ReadFramesAsync()
    {
        using var buffer = process.StandardOutput.BaseStream;
        var diagnostics = ReadDiagnosticsAsync();
        var incoming = new byte[FrameBytes];
        Exception? error = null;
        try
        {
            while (!stopping.IsCancellationRequested)
            {
                await buffer.ReadExactlyAsync(incoming, stopping.Token);
                lock (frameLock)
                {
                    (latest, incoming) = (incoming, latest);
                    Interlocked.Increment(ref framesReceived);
                }
                firstFrame.TrySetResult();
                FrameReady?.Invoke();
            }
        }
        catch (Exception exception) when (exception is IOException or OperationCanceledException)
        {
            error = exception;
        }
        finally
        {
            Dshow.Stop(process);
            await process.WaitForExitAsync();
        }

        var details = await diagnostics;
        if (stopping.IsCancellationRequested)
            return null;
        return details ?? (error is EndOfStreamException
            ? $"FFmpeg перестал отдавать кадры (код {process.ExitCode})."
            : error?.Message ?? "Поток остановился.");
    }

    private async Task<string?> ReadDiagnosticsAsync()
    {
        string? lastError = null;
        while (await process.StandardError.ReadLineAsync() is { } line)
        {
            if (Regex.IsMatch(line, "could not|error|failed|cannot|denied", RegexOptions.IgnoreCase))
                lastError ??= Regex.Replace(line.Trim(), "^\\[[^\\]]+\\]\\s*", "");
        }
        return lastError;
    }

    public async ValueTask DisposeAsync()
    {
        stopping.Cancel();
        try
        {
            Dshow.Stop(process);
            await Completion;
        }
        finally
        {
            process.Dispose();
            stopping.Dispose();
        }
    }
}
