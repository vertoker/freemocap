using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using Timer = System.Windows.Forms.Timer;

namespace NativeCameraPreview;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        ApplicationConfiguration.Initialize();
        Application.Run(new PreviewWindow());
    }
}

internal sealed class PreviewWindow : Form
{
    private readonly Dictionary<string, CameraTile> tiles = new(StringComparer.OrdinalIgnoreCase);
    private readonly TableLayoutPanel grid = new() { Dock = DockStyle.Top, ColumnCount = 2, AutoSize = true, Padding = new Padding(12, 0, 12, 12) };
    private readonly Panel viewport = new() { Dock = DockStyle.Fill, AutoScroll = true };
    private readonly Label summary = new() { AutoSize = true, Text = "Поиск камер…", Margin = new Padding(0, 1, 0, 0) };
    private readonly ComboBox mode = new() { DropDownStyle = ComboBoxStyle.DropDownList, Width = 235 };
    private readonly CheckBox autoRefresh = new() { Text = "Автообновление (1 с)", AutoSize = true, Checked = true, Margin = new Padding(9, 8, 3, 3) };
    private readonly Button refresh = new() { Text = "Обновить список", AutoSize = true };
    private readonly Timer statusTimer = new() { Interval = 250 };
    private readonly Timer deviceTimer = new() { Interval = 1000 };
    private CameraDevice[] inventory = [];
    private bool scanning;
    private bool closing;
    private bool canClose;
    private string? scanError;

    public PreviewWindow()
    {
        Text = "Превью камер · DirectShow";
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(1080, 720);
        MinimumSize = new Size(720, 480);
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = new Font("Segoe UI", 10);
        BackColor = Color.FromArgb(17, 22, 27);
        ForeColor = Color.FromArgb(236, 242, 245);

        var top = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, Padding = new Padding(14, 11, 12, 8) };
        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2, Margin = Padding.Empty };
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        mode.Items.AddRange(["1280 × 720 · 30 fps · MJPEG", "640 × 480 · MJPEG", "Авто · режим камеры"]);
        mode.SelectedIndex = 0;
        mode.ForeColor = ForeColor;
        mode.BackColor = Color.FromArgb(36, 46, 56);
        CameraTile.StyleButton(refresh);
        var heading = new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, WrapContents = false, AutoSize = true, Margin = new Padding(0, 0, 18, 3) };
        heading.Controls.Add(new Label { Text = "Превью камер", AutoSize = true, Font = new Font(Font, FontStyle.Bold), Margin = Padding.Empty });
        heading.Controls.Add(summary);
        var modeLabel = new Label { Text = "Режим", AutoSize = true, Margin = new Padding(0, 8, 3, 0) };
        mode.AccessibleName = "Режим захвата";
        top.Controls.AddRange([heading, modeLabel, mode, refresh, autoRefresh]);
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50));
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50));
        viewport.Controls.Add(grid);
        layout.Controls.Add(top, 0, 0);
        layout.Controls.Add(viewport, 0, 1);
        Controls.Add(layout);

        refresh.Click += async (_, _) => await ScanAsync(manual: true);
        autoRefresh.CheckedChanged += async (_, _) =>
        {
            deviceTimer.Enabled = autoRefresh.Checked;
            if (autoRefresh.Checked)
                await ScanAsync();
        };
        viewport.Resize += (_, _) =>
        {
            if (grid.ColumnCount == PreviewColumns())
                ResizeRows();
            else
                ArrangeTiles();
        };
        statusTimer.Tick += (_, _) =>
        {
            foreach (var tile in tiles.Values)
                tile.UpdateStatus();
            UpdateSummary();
        };
        deviceTimer.Tick += async (_, _) => await ScanAsync();
        Shown += async (_, _) =>
        {
            statusTimer.Start();
            deviceTimer.Enabled = autoRefresh.Checked;
            await ScanAsync();
        };
        FormClosing += StopBeforeClose;
    }

    private async Task ScanAsync(bool manual = false)
    {
        if (closing || scanning)
            return;
        scanning = true;
        if (manual)
            refresh.Enabled = false;
        try
        {
            var devices = await CameraDevices.ListAsync();
            if (closing)
                return;
            scanError = null;
            if (devices.SequenceEqual(inventory))
                return;
            var paths = devices.Select(device => device.Path).ToHashSet(StringComparer.OrdinalIgnoreCase);
            foreach (var path in tiles.Keys.Where(path => !paths.Contains(path)).ToArray())
            {
                var tile = tiles[path];
                await tile.StopAsync();
                if (closing)
                    return;
                tiles.Remove(path);
                tile.Dispose();
            }

            var totals = devices.GroupBy(device => device.Name).ToDictionary(group => group.Key, group => group.Count());
            var ordinals = new Dictionary<string, int>();
            foreach (var device in devices)
            {
                var ordinal = ordinals.GetValueOrDefault(device.Name) + 1;
                ordinals[device.Name] = ordinal;
                var title = totals[device.Name] > 1 ? $"{device.Name} №{ordinal}" : device.Name;
                if (device.IsVirtual)
                    title += " · виртуальная";
                if (!tiles.TryGetValue(device.Path, out var tile))
                {
                    tile = new CameraTile(device, () => mode.SelectedIndex switch
                    {
                        0 => CaptureMode.Mjpeg720,
                        1 => CaptureMode.MjpegVga,
                        _ => CaptureMode.DeviceDefault,
                    });
                    tiles.Add(device.Path, tile);
                }
                tile.SetTitle(title);
            }
            inventory = devices;
            ArrangeTiles();
        }
        catch (Exception error)
        {
            scanError = error.Message;
        }
        finally
        {
            scanning = false;
            if (!closing)
            {
                refresh.Enabled = true;
                UpdateSummary();
            }
        }
    }

    private int PreviewColumns()
    {
        var usableWidth = viewport.Width - grid.Padding.Horizontal - SystemInformation.VerticalScrollBarWidth;
        var cardWidth = LogicalToDeviceUnits(310);
        return Math.Clamp(usableWidth / cardWidth, 1, Math.Clamp(inventory.Length, 1, 4));
    }

    private void ArrangeTiles()
    {
        var columns = PreviewColumns();
        grid.SuspendLayout();
        try
        {
            grid.Controls.Clear();
            grid.ColumnStyles.Clear();
            grid.RowStyles.Clear();
            grid.ColumnCount = columns;
            grid.RowCount = Math.Max(1, (inventory.Length + columns - 1) / columns);
            for (var column = 0; column < columns; column++)
                grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100f / columns));
            for (var index = 0; index < inventory.Length; index++)
            {
                if (tiles.TryGetValue(inventory[index].Path, out var tile))
                    grid.Controls.Add(tile, index % columns, index / columns);
            }
            ResizeRows();
        }
        finally
        {
            grid.ResumeLayout();
        }
    }

    private void ResizeRows()
    {
        var height = Math.Max(190, (viewport.ClientSize.Height - grid.Padding.Vertical) / Math.Max(1, grid.RowCount));
        while (grid.RowStyles.Count < grid.RowCount)
            grid.RowStyles.Add(new RowStyle(SizeType.Absolute, height));
        foreach (RowStyle row in grid.RowStyles)
            row.Height = height;
    }

    private void UpdateSummary()
    {
        var text = scanError ?? (tiles.Count == 0
            ? (scanning ? "Поиск камер…" : "Камеры не найдены")
            : $"В кадре {tiles.Values.Count(tile => tile.IsLive)} из {tiles.Count}");
        if (summary.Text != text)
            summary.Text = text;
    }

    private async void StopBeforeClose(object? sender, FormClosingEventArgs args)
    {
        if (canClose)
            return;
        args.Cancel = true;
        if (closing)
            return;
        closing = true;
        Enabled = false;
        statusTimer.Stop();
        deviceTimer.Stop();
        await Task.WhenAll(tiles.Values.Select(tile => tile.StopAsync()));
        statusTimer.Dispose();
        deviceTimer.Dispose();
        canClose = true;
        BeginInvoke(Close);
    }
}

internal sealed class CameraTile : Panel
{
    private static readonly Color Muted = Color.FromArgb(177, 198, 208);
    private static readonly Color Live = Color.FromArgb(117, 216, 193);
    private static readonly Color Error = Color.FromArgb(255, 170, 166);
    private readonly CameraDevice device;
    private readonly Func<CaptureMode> selectedMode;
    private readonly Label name = new() { AutoEllipsis = true, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft };
    private readonly Label status = new() { Text = "Выключена", AutoEllipsis = true, Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleLeft };
    private readonly Button toggle = new() { Text = "Включить", AutoSize = true, Dock = DockStyle.Fill };
    private readonly PictureBox picture = new() { Dock = DockStyle.Fill, SizeMode = PictureBoxSizeMode.Zoom, BackColor = Color.FromArgb(7, 10, 13) };
    private readonly ToolTip tooltip = new();
    private byte[]? pixels;
    private CameraCapture? capture;
    private Task stopping = Task.CompletedTask;
    private int renderQueued;
    private long observed;
    private long lastFrameAt;
    private long paintedVersion;
    private long paintedFrames;
    private long sampleAt;
    private long sampleReceived;
    private long samplePainted;

    public CameraTile(CameraDevice device, Func<CaptureMode> selectedMode)
    {
        this.device = device;
        this.selectedMode = selectedMode;
        Dock = DockStyle.Fill;
        Margin = new Padding(5);
        Padding = new Padding(10, 7, 10, 4);
        BackColor = Color.FromArgb(26, 34, 41);
        status.ForeColor = Muted;
        StyleButton(toggle);

        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 3 };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 29));
        layout.Controls.Add(name, 0, 0);
        layout.Controls.Add(toggle, 1, 0);
        layout.Controls.Add(picture, 0, 1);
        layout.SetColumnSpan(picture, 2);
        layout.Controls.Add(status, 0, 2);
        layout.SetColumnSpan(status, 2);
        Controls.Add(layout);
        tooltip.SetToolTip(name, device.Path);
        picture.Paint += (_, _) =>
        {
            if (picture.Image is not null && observed != paintedVersion)
            {
                paintedVersion = observed;
                paintedFrames++;
            }
        };
        toggle.Click += async (_, _) =>
        {
            if (capture is null)
                StartCapture();
            else
                await StopAsync();
        };
    }

    public bool IsLive => capture is not null && observed > 0 && Environment.TickCount64 - lastFrameAt < 2000;

    public static void StyleButton(Button button)
    {
        button.BackColor = Color.FromArgb(37, 51, 61);
        button.ForeColor = Color.FromArgb(236, 242, 245);
        button.FlatStyle = FlatStyle.Flat;
        button.FlatAppearance.BorderColor = Color.FromArgb(85, 110, 125);
        button.Padding = new Padding(6, 3, 6, 3);
    }

    public void SetTitle(string title) => name.Text = title;

    private void SetStatus(string message, Color color, string? detail = null)
    {
        status.Text = message;
        status.ForeColor = color;
        tooltip.SetToolTip(status, detail ?? message);
    }

    private void StartCapture()
    {
        try
        {
            var started = CameraCapture.Start(device, selectedMode());
            capture = started;
            observed = 0;
            paintedVersion = 0;
            paintedFrames = 0;
            sampleAt = 0;
            lastFrameAt = 0;
            pixels ??= new byte[CameraCapture.FrameBytes];
            toggle.Text = "Выключить";
            SetStatus("Ожидание первого кадра…", Muted);
            started.FrameReady += QueueLatestFrame;
            QueueLatestFrame();
            _ = WatchFirstFrameAsync(started);
        }
        catch (InvalidOperationException error)
        {
            SetStatus(error.Message, Error);
        }
    }

    private async Task WatchFirstFrameAsync(CameraCapture started)
    {
        try
        {
            await started.WaitForFirstFrameAsync(TimeSpan.FromSeconds(10));
        }
        catch (Exception error)
        {
            if (ReferenceEquals(capture, started))
                await StopAsync(error is TimeoutException ? "Первый кадр не поступил за 10 секунд." : error.Message);
        }
    }

    private void QueueLatestFrame()
    {
        if (Interlocked.Exchange(ref renderQueued, 1) != 0)
            return;
        try
        {
            BeginInvoke(ApplyLatestFrame);
        }
        catch (InvalidOperationException)
        {
            Interlocked.Exchange(ref renderQueued, 0);
        }
    }

    private void ApplyLatestFrame()
    {
        Interlocked.Exchange(ref renderQueued, 0);
        if (capture is not { } current || pixels is null || !current.CopyFrame(pixels, ref observed))
            return;

        var bitmap = (Bitmap?)picture.Image ?? new Bitmap(CameraCapture.Width, CameraCapture.Height, PixelFormat.Format24bppRgb);
        var rectangle = new Rectangle(0, 0, bitmap.Width, bitmap.Height);
        var data = bitmap.LockBits(rectangle, ImageLockMode.WriteOnly, PixelFormat.Format24bppRgb);
        // 640 pixels × 3 bytes is already aligned to the GDI+ 4-byte row boundary.
        try { Marshal.Copy(pixels, 0, data.Scan0, pixels.Length); }
        finally { bitmap.UnlockBits(data); }
        if (picture.Image is null)
            picture.Image = bitmap;
        else
            picture.Invalidate();
        lastFrameAt = Environment.TickCount64;
    }

    public void UpdateStatus()
    {
        if (capture is not { } current)
            return;
        if (current.Completion.IsCompleted)
        {
            var error = current.Completion.IsCompletedSuccessfully
                ? current.Completion.Result
                : current.Completion.Exception?.GetBaseException().Message;
            _ = StopAsync(error ?? "Поток остановился.");
            return;
        }

        if (observed == 0)
            return;
        var now = Environment.TickCount64;
        if (now - lastFrameAt > 3_000)
        {
            if (status.ForeColor != Error)
                SetStatus("Поток перестал отдавать кадры", Error);
            sampleAt = 0;
            return;
        }

        var received = current.FramesReceived;
        var elapsed = now - sampleAt;
        if (sampleAt == 0)
            SetStatus("Кадры идут", Live);
        else if (elapsed < 1000)
            return;
        else
        {
            var receivedFps = (received - sampleReceived) * 1000d / elapsed;
            var paintedFps = (paintedFrames - samplePainted) * 1000d / elapsed;
            SetStatus($"Захват: {receivedFps:0.#} FPS · Окно: {paintedFps:0.#} FPS", Live);
        }
        sampleAt = now;
        sampleReceived = received;
        samplePainted = paintedFrames;
    }

    public Task StopAsync(string? error = null)
    {
        if (capture is not { } active)
            return stopping;
        capture = null;
        active.FrameReady -= QueueLatestFrame;
        toggle.Enabled = false;
        stopping = FinishAsync(active, error);
        return stopping;
    }

    private async Task FinishAsync(CameraCapture active, string? error)
    {
        try { await active.DisposeAsync(); }
        catch (Exception failure) { error ??= failure.Message; }
        var old = picture.Image;
        picture.Image = null;
        old?.Dispose();
        toggle.Text = "Включить";
        toggle.Enabled = true;
        SetStatus(error ?? "Выключена", error is null ? Muted : Error);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            tooltip.Dispose();
            picture.Image?.Dispose();
        }
        base.Dispose(disposing);
    }
}
