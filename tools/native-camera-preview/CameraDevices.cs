using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

namespace NativeCameraPreview;

internal static class CameraDevices
{
    private static readonly Guid SystemDeviceEnumerator = new("62BE5D10-60EB-11D0-BD3B-00A0C911CE86");
    private static readonly Guid VideoInputCategory = new("860BB310-5D01-11D0-BD3B-00A0C911CE86");

    public static Task<CameraDevice[]> ListAsync() => Task.Run(List);

    private static CameraDevice[] List()
    {
        var type = Type.GetTypeFromCLSID(SystemDeviceEnumerator, throwOnError: true)!;
        var system = (ICreateDevEnum)Activator.CreateInstance(type)!;
        IEnumMoniker? devices = null;
        IBindCtx? context = null;
        try
        {
            var category = VideoInputCategory;
            var result = system.CreateClassEnumerator(ref category, out devices, 0);
            Marshal.ThrowExceptionForHR(result);
            if (devices is null)
                return [];

            Marshal.ThrowExceptionForHR(CreateBindCtx(0, out context));
            var slot = new IMoniker[1];
            var found = new Dictionary<string, CameraDevice>(StringComparer.OrdinalIgnoreCase);
            while (devices.Next(1, slot, IntPtr.Zero) == 0)
            {
                var moniker = slot[0];
                try
                {
                    moniker.GetDisplayName(context, null!, out var identifier);
                    // FFmpeg uses colons to separate input selections.
                    var path = identifier.Replace(':', '_');
                    var name = ReadName(context, moniker);
                    found.TryAdd(path, new CameraDevice(name, path));
                }
                catch (COMException)
                {
                    // A device can disappear between enumeration and property lookup.
                }
                finally
                {
                    Release(moniker);
                }
            }
            return found.Values.ToArray();
        }
        finally
        {
            Release(context);
            Release(devices);
            Release(system);
        }
    }

    private static string ReadName(IBindCtx context, IMoniker moniker)
    {
        var interfaceId = typeof(IPropertyBag).GUID;
        moniker.BindToStorage(context, null!, ref interfaceId, out var storage);
        try
        {
            var bag = (IPropertyBag)storage;
            object? value = null;
            return bag.Read("FriendlyName", ref value, IntPtr.Zero) == 0 && value is string { Length: > 0 } name
                ? name : "Камера Windows";
        }
        finally
        {
            Release(storage);
        }
    }

    private static void Release(object? instance)
    {
        if (instance is not null)
            Marshal.ReleaseComObject(instance);
    }

    [DllImport("ole32.dll", ExactSpelling = true)]
    private static extern int CreateBindCtx(uint reserved, out IBindCtx context);

    [ComImport, Guid("29840822-5B84-11D0-BD3B-00A0C911CE86"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface ICreateDevEnum
    {
        [PreserveSig]
        int CreateClassEnumerator(ref Guid category, out IEnumMoniker? devices, int flags);
    }

    [ComImport, Guid("55272A00-42CB-11CE-8135-00AA004BB851"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IPropertyBag
    {
        [PreserveSig]
        int Read([MarshalAs(UnmanagedType.LPWStr)] string name, [In, Out, MarshalAs(UnmanagedType.Struct)] ref object? value,
            IntPtr errorLog);
    }
}
