"""Select a discrete DirectML device in DXGI's original enumeration order."""
import sys


def choose():
    """Return (device_id, description, dedicated MiB, available budget MiB).

    Available budget is local to this process. Older drivers may report
    only the adapter description, in which case the last field is None.
    """
    if sys.platform != 'win32':
        return None
    try:
        return _enumerate()
    except Exception:
        # The rest of the assistant can always use its CPU runtime.
        return None


def _discrete(name, vendor):
    import re
    if vendor not in (0x10de, 0x1002, 0x8086):
        return False
    if re.search(r'virtual|remote|basic render|software|miracast|integrated|\bigpu\b', name, re.I):
        return False
    # Firmware can reserve several GiB of system RAM for a laptop iGPU.
    if vendor == 0x8086:
        return bool(re.search(r'\bArc\b.*\b(?:Pro\s*)?[AB]\d{2,3}', name, re.I))
    if vendor == 0x1002:
        return bool(re.search(r'\b(?:RX|Pro|Instinct|FirePro|Vega\s+(?:56|64))\b', name, re.I))
    return True


def _enumerate():
    import ctypes as c
    import uuid
    ptr, uint = c.c_void_p, c.c_uint32
    mib = 1 << 20

    class Description(c.Structure):
        _fields_ = [('name', c.c_wchar * 128), ('vendor', uint), ('device', uint),
                    ('subsystem', uint), ('revision', uint), ('dedicated', c.c_size_t),
                    ('system', c.c_size_t), ('shared', c.c_size_t), ('luid', uint * 2),
                    ('flags', uint)]

    class Memory(c.Structure):
        _fields_ = [('budget', c.c_uint64), ('usage', c.c_uint64),
                    ('available_reservation', c.c_uint64), ('reservation', c.c_uint64)]

    def method(obj, index, *args):
        table = c.cast(obj, c.POINTER(c.POINTER(ptr))).contents
        return c.WINFUNCTYPE(c.c_int32, ptr, *args)(table[index])

    def release(obj):
        method(obj, 2)(obj)  # IUnknown::Release

    def available(adapter):
        iid = uuid.UUID('645967a4-1392-4310-a798-8053ce3e93fd').bytes_le
        newer = ptr()
        if method(adapter, 0, ptr, c.POINTER(ptr))(adapter, iid, c.byref(newer)) < 0 or not newer:
            return None
        try:
            info = Memory()
            # IDXGIAdapter3::QueryVideoMemoryInfo, node zero, LOCAL segment.
            query = method(newer, 14, uint, uint, c.POINTER(Memory))
            if query(newer, 0, 0, c.byref(info)) >= 0:
                return max(0, info.budget - info.usage) // mib
        finally:
            release(newer)

    dxgi = c.WinDLL('dxgi.dll', winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    create = dxgi.CreateDXGIFactory1
    create.argtypes = [ptr, c.POINTER(ptr)]
    create.restype = c.c_int32
    iid = uuid.UUID('770aae78-f26f-4dba-a829-253c83d1b387').bytes_le
    factory = ptr()
    if create(iid, c.byref(factory)) < 0 or not factory:
        return None
    try:
        enum = method(factory, 12, uint, c.POINTER(ptr))  # IDXGIFactory1::EnumAdapters1
        best = None
        for index in range(64):
            adapter = ptr()
            status = enum(factory, index, c.byref(adapter))
            if status & 0xffffffff == 0x887a0002:  # DXGI_ERROR_NOT_FOUND
                break
            if status < 0 or not adapter:
                return None
            try:
                desc = Description()
                if method(adapter, 10, c.POINTER(Description))(adapter, c.byref(desc)) < 0:
                    continue
                size = desc.dedicated // mib
                if desc.flags & 3 or size < 2048 or not _discrete(desc.name, desc.vendor):
                    continue
                # Strict comparison retains the first ordinal for duplicate entries.
                if best is None or size > best[2]:
                    best = (index, desc.name, size, available(adapter))
            finally:
                release(adapter)
        return best
    finally:
        release(factory)
