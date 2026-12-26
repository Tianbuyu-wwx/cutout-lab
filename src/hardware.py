"""Read the Windows video-memory budgets used to choose a DirectML adapter."""

import atexit
import ctypes as c
import os
import re
from collections import Counter
from dataclasses import dataclass, replace
from functools import cache
from uuid import UUID


MIB = 1024 * 1024
NVIDIA_VENDOR = 0x10DE
GPU_COUNTER_INSTANCE = re.compile(r"luid_0x([0-9a-f]+)_0x([0-9a-f]+)_phys_(\d+)(?:#\d+)?", re.I)


@dataclass(frozen=True)
class Adapter:
    index: int
    name: str
    dedicated_mib: int
    budget_mib: int
    local_mib: int
    shared_mib: int | None
    luid: tuple[int, int] | None = None
    device_free_mib: int | None = None
    pci_id: tuple[int, int, int] | None = None

    @property
    def process_free_mib(self):
        return max(0, self.budget_mib - self.local_mib)

    @property
    def free_mib(self):
        if self.device_free_mib is None:
            return None
        return min(self.dedicated_mib, self.process_free_mib, self.device_free_mib)


class AdapterDesc(c.Structure):
    _fields_ = [("description", c.c_wchar * 128), ("hardware_id", c.c_uint * 4),
                ("dedicated", c.c_size_t), ("system", c.c_size_t),
                ("shared", c.c_size_t), ("luid", c.c_int32 * 2)]


class MemoryInfo(c.Structure):
    _fields_ = [("budget", c.c_uint64), ("usage", c.c_uint64),
                ("available_for_reservation", c.c_uint64), ("reservation", c.c_uint64)]


class CounterValue(c.Structure):
    _fields_ = [("status", c.c_uint32), ("large", c.c_int64)]


class CounterInfoPrefix(c.Structure):
    _fields_ = [("length", c.c_uint32), ("type", c.c_uint32), ("status", c.c_uint32),
                ("scale", c.c_int32), ("default_scale", c.c_int32),
                ("user_data", c.c_size_t), ("query_data", c.c_size_t), ("full_path", c.c_wchar_p)]


class NvmlPciInfo(c.Structure):
    _fields_ = [("legacy_bus_id", c.c_char * 16), ("domain", c.c_uint), ("bus", c.c_uint),
                ("device", c.c_uint), ("device_id", c.c_uint), ("subsystem", c.c_uint),
                ("bus_id", c.c_char * 32)]


class NvmlMemory(c.Structure):
    _fields_ = [("total", c.c_ulonglong), ("free", c.c_ulonglong), ("used", c.c_ulonglong)]


def _dedicated_usage():
    """Read cross-process dedicated usage keyed by DXGI adapter LUID."""
    pdh = c.WinDLL("pdh")
    handle, uint, size = c.c_void_p, c.c_uint32, c.c_size_t
    for name, args in (
        ("PdhOpenQueryW", (c.c_wchar_p, size, c.POINTER(handle))),
        ("PdhAddEnglishCounterW", (handle, c.c_wchar_p, size, c.POINTER(handle))),
        ("PdhGetCounterInfoW", (handle, c.c_int, c.POINTER(uint), handle)),
        ("PdhExpandWildCardPathW", (c.c_wchar_p, c.c_wchar_p, handle, c.POINTER(uint), uint)),
        ("PdhAddCounterW", (handle, c.c_wchar_p, size, c.POINTER(handle))),
        ("PdhRemoveCounter", (handle,)),
        ("PdhCollectQueryData", (handle,)),
        ("PdhGetFormattedCounterValue", (handle, uint, c.POINTER(uint), c.POINTER(CounterValue))),
        ("PdhCloseQuery", (handle,)),
    ):
        function = getattr(pdh, name)
        function.argtypes, function.restype = args, uint
    query, counter = handle(), handle()
    if pdh.PdhOpenQueryW(None, 0, c.byref(query)):
        return {}
    try:
        if pdh.PdhAddEnglishCounterW(query, r"\GPU Adapter Memory(*)\Dedicated Usage", 0, c.byref(counter)):
            return {}
        length = uint()
        # The English entry localizes the object and counter but does not expand instances.
        if pdh.PdhGetCounterInfoW(counter, 0, c.byref(length), None) != 0x800007D2:  # PDH_MORE_DATA
            return {}
        info = c.create_string_buffer(length.value)
        if pdh.PdhGetCounterInfoW(counter, 0, c.byref(length), info):
            return {}
        path = c.cast(info, c.POINTER(CounterInfoPrefix)).contents.full_path
        pdh.PdhRemoveCounter(counter)
        length = uint()
        if pdh.PdhExpandWildCardPathW(None, path, None, c.byref(length), 0) != 0x800007D2:
            return {}
        expanded = c.create_unicode_buffer(length.value)
        if pdh.PdhExpandWildCardPathW(None, path, expanded, c.byref(length), 0):
            return {}
        counters = []
        invalid = set()
        for exact in expanded[:].split("\0"):
            parent = exact.rsplit("\\", 1)[0]
            match = GPU_COUNTER_INSTANCE.fullmatch(parent.rpartition("(")[2].removesuffix(")"))
            if not match:
                continue
            high, low, physical = (int(v, base) for v, base in zip(match.groups(), (16, 16, 10)))
            counter = handle()
            if pdh.PdhAddCounterW(query, exact, 0, c.byref(counter)):
                invalid.add((low, high))
                continue
            counters.append(((low, high, physical), counter))
        if pdh.PdhCollectQueryData(query):
            return {}
        by_physical = {}
        for key, counter in counters:
            value = CounterValue()
            ok = pdh.PdhGetFormattedCounterValue(counter, 0x400, None, c.byref(value)) == 0
            if not ok or value.status not in (0, 1) or value.large < 0:
                invalid.add(key[:2])
            else:
                by_physical[key] = max(value.large, by_physical.get(key, 0))
        usage = Counter()
        for (low, high, _), value in by_physical.items():
            if (low, high) not in invalid:
                usage[low, high] += value
        return dict(usage)
    finally:
        pdh.PdhCloseQuery(query)


@cache
def _nvml():
    nvml = c.CDLL("nvml.dll")
    shutdown = nvml.nvmlShutdown
    if nvml.nvmlInit_v2():
        return None
    atexit.register(shutdown)
    return nvml


def _nvml_free():
    """Read device-wide free memory, omitting ambiguous identical PCI IDs."""
    nvml = _nvml()
    count = c.c_uint()
    if nvml is None or nvml.nvmlDeviceGetCount_v2(c.byref(count)):
        return {}
    matches = []
    for index in range(count.value):
        device, pci, memory = c.c_void_p(), NvmlPciInfo(), NvmlMemory()
        if nvml.nvmlDeviceGetHandleByIndex_v2(index, c.byref(device)):
            return {}  # An unreadable NVIDIA device could share a PCI ID.
        if nvml.nvmlDeviceGetPciInfo_v3(device, c.byref(pci)):
            return {}
        key = (pci.device_id & 0xFFFF, pci.device_id >> 16, pci.subsystem)
        ok = nvml.nvmlDeviceGetMemoryInfo(device, c.byref(memory)) == 0 and memory.total > 0
        matches.append((key, memory.free // MIB if ok else None))
    counts = Counter(key for key, _ in matches)
    return {key: free for key, free in matches if free is not None and counts[key] == 1}


def _with_device_memory(adapters, usage, nvml_free):
    ids = Counter(a.pci_id for a in adapters)
    updated = []
    for adapter in adapters:
        luid = tuple(part & 0xFFFFFFFF for part in adapter.luid) if adapter.luid else None
        free_readings = []
        if luid in usage:
            free_readings.append(max(0, adapter.dedicated_mib - (usage[luid] + MIB - 1) // MIB))
        if ids[adapter.pci_id] == 1 and adapter.pci_id in nvml_free:
            free_readings.append(nvml_free[adapter.pci_id])
        updated.append(replace(adapter, device_free_mib=min(free_readings, default=None)))
    return updated


def process_peak_mib():
    """Peak working set in the current process only. Optional on older systems."""
    if os.name != "nt":
        return None

    class Counters(c.Structure):
        _fields_ = [("cb", c.c_uint32), ("faults", c.c_uint32),
                    ("peak_working_set", c.c_size_t), ("remaining", c.c_size_t * 7)]

    try:
        row = Counters(c.sizeof(Counters))
        query = c.WinDLL("psapi").GetProcessMemoryInfo
        query.argtypes = (c.c_void_p, c.POINTER(Counters), c.c_uint32)
        query.restype = c.c_int
        if query(c.c_void_p(-1), c.byref(row), row.cb):
            return round(row.peak_working_set / MIB, 1)
    except (AttributeError, OSError):
        pass
    return None


def available_ram_mib():
    if os.name != "nt":
        return None

    class MemoryStatus(c.Structure):
        _fields_ = [("length", c.c_uint32), ("load", c.c_uint32),
                    ("physical", c.c_uint64), ("available", c.c_uint64), ("other", c.c_uint64 * 5)]

    status = MemoryStatus(c.sizeof(MemoryStatus))
    try:
        query = c.WinDLL("kernel32").GlobalMemoryStatusEx
    except (AttributeError, OSError):
        return None
    query.argtypes = (c.POINTER(MemoryStatus),)
    query.restype = c.c_int
    return status.available // MIB if query(c.byref(status)) else None


def _guid(value):
    return (c.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le)


def _method(obj, index, returns, *args):
    vtable = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p)))[0]
    return c.WINFUNCTYPE(returns, c.c_void_p, *args)(vtable[index])


def _adapter_budget(adapter, index):
    desc = AdapterDesc()
    if _method(adapter, 8, c.c_long, c.c_void_p)(adapter, c.byref(desc)) < 0:
        return None
    modern = c.c_void_p()
    iid = _guid("645967A4-1392-4310-A798-8053CE3E93FD")  # IDXGIAdapter3
    if _method(adapter, 0, c.c_long, c.c_void_p, c.c_void_p)(adapter, iid, c.byref(modern)) < 0:
        return None
    try:
        local, shared = MemoryInfo(), MemoryInfo()
        query = _method(modern, 14, c.c_long, c.c_uint, c.c_uint, c.c_void_p)
        if query(modern, 0, 0, c.byref(local)) < 0 or not local.budget:
            return None
        shared_mib = shared.usage // MIB if query(modern, 0, 1, c.byref(shared)) >= 0 else None
        return Adapter(index, desc.description.rstrip(), desc.dedicated // MIB,
                       local.budget // MIB, local.usage // MIB, shared_mib, tuple(desc.luid),
                       pci_id=tuple(desc.hardware_id)[:3])
    finally:
        _method(modern, 2, c.c_ulong)(modern)


def video_adapters():
    if os.name != "nt":
        return []
    try:
        create = c.WinDLL("dxgi").CreateDXGIFactory1
    except (AttributeError, OSError):
        return []
    create.argtypes = (c.c_void_p, c.c_void_p)
    create.restype = c.c_long
    factory = c.c_void_p()
    iid = _guid("770AAE78-F26F-4DBA-A829-253C83D1B387")  # IDXGIFactory1
    if create(iid, c.byref(factory)) < 0:
        return []
    adapters = []
    try:
        # DirectML's device_id uses the DXGI EnumAdapters index.
        enum = _method(factory, 7, c.c_long, c.c_uint, c.c_void_p)
        for index in range(32):
            adapter = c.c_void_p()
            if enum(factory, index, c.byref(adapter)) < 0:
                break
            try:
                info = _adapter_budget(adapter, index)
                if info:
                    adapters.append(info)
            finally:
                _method(adapter, 2, c.c_ulong)(adapter)
    finally:
        _method(factory, 2, c.c_ulong)(factory)
    if not adapters:
        return adapters
    try:
        nvml_free = _nvml_free() if any(a.pci_id and a.pci_id[0] == NVIDIA_VENDOR for a in adapters) else {}
    except (AttributeError, OSError):
        nvml_free = {}
    ids = Counter(a.pci_id for a in adapters)
    try:
        usage = _dedicated_usage() if any(
            a.dedicated_mib >= 2048 and (a.pci_id not in nvml_free or ids[a.pci_id] != 1)
            for a in adapters
        ) else {}
    except (AttributeError, OSError):
        usage = {}
    return _with_device_memory(adapters, usage, nvml_free)
