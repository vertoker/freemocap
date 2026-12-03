"""DirectShow IAMCameraControl exposure on the same physical camera."""
import ctypes
from ctypes import wintypes
from uuid import UUID


class GUID(ctypes.Structure):
    _fields_ = [('data', ctypes.c_ubyte * 16)]

    def __init__(self, value):
        super().__init__((ctypes.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le))


def _method(ptr, index, result, *args):
    table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *args)(table[index])


def _check(hr, action):
    if hr < 0:
        raise OSError(f'{action} failed (HRESULT 0x{hr & 0xffffffff:08x})')


class ExposureControl:
    def __init__(self, device_path):
        self._ole = ctypes.OleDLL('ole32')
        self._control = ctypes.c_void_p()
        self._context = ctypes.c_void_p()
        self._moniker = ctypes.c_void_p()
        self._filter = ctypes.c_void_p()
        self._initialized = False
        hr = self._ole.CoInitializeEx(None, 0)
        _check(hr, 'CoInitializeEx')
        self._initialized = True
        try:
            _check(self._ole.CreateBindCtx(0, ctypes.byref(self._context)), 'CreateBindCtx')
            eaten = wintypes.ULONG()
            name = '@device:pnp:' + device_path
            _check(self._ole.MkParseDisplayName(self._context, ctypes.c_wchar_p(name),
                                                ctypes.byref(eaten), ctypes.byref(self._moniker)), 'MkParseDisplayName')
            iid_filter = GUID('56a86895-0ad4-11ce-b03a-0020af0ba770')
            bind = _method(self._moniker, 8, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p,
                           ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
            _check(bind(self._moniker, self._context, None, ctypes.byref(iid_filter), ctypes.byref(self._filter)),
                   'BindToObject')
            iid_control = GUID('c6e13370-30ac-11d0-a18c-00a0c9118956')
            query = _method(self._filter, 0, ctypes.c_long, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
            _check(query(self._filter, ctypes.byref(iid_control), ctypes.byref(self._control)), 'IAMCameraControl')
        except Exception:
            self.close()
            raise

    def set_exposure(self, mode, value):
        if mode not in ('AUTO', 'MANUAL'):
            raise ValueError(f'Unsupported exposure mode {mode}')
        setter = _method(self._control, 4, ctypes.c_long, ctypes.c_long, ctypes.c_long, ctypes.c_long)
        _check(setter(self._control, 4, int(value), 1 if mode == 'AUTO' else 2), 'Set exposure')

    def close(self):
        for name in ('_control', '_filter', '_moniker', '_context'):
            ptr = getattr(self, name)
            if ptr.value:
                _method(ptr, 2, wintypes.ULONG)(ptr)
                ptr.value = None
        if self._initialized:
            self._ole.CoUninitialize()
            self._initialized = False
