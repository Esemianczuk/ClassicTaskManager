"""Read-only NVIDIA telemetry. Call sample and close on the sampler thread.

All memory values are bytes, PCIe rates bytes/s, clocks MHz, power watts.
An absent utilization reading is distinct from a measured zero. No CUDA
context or nvidia-smi subprocess is created by this module.
"""

import ctypes as C
import time


_U32, _U64 = C.c_uint, C.c_ulonglong
_INSUFFICIENT_SIZE, _NOT_FOUND, _NOT_SUPPORTED = 7, 6, 3


class _Pci(C.Structure):
    _fields_ = [("legacy", C.c_char * 16), ("ids", _U32 * 5), ("bus", C.c_char * 32)]


class _Memory(C.Structure):
    _fields_ = [("total", _U64), ("free", _U64), ("used", _U64)]


class _MemoryV2(C.Structure):
    _fields_ = [("version", _U32), ("total", _U64), ("reserved", _U64), ("free", _U64), ("used", _U64)]


class _Utilization(C.Structure):
    _fields_ = [("gpu", _U32), ("memory", _U32)]


class _Process(C.Structure):
    _fields_ = [("pid", _U32), ("used", _U64), ("instance", _U32), ("compute", _U32)]


class _ProcessV1(C.Structure):
    _fields_ = [("pid", _U32), ("used", _U64)]


class _Usage(C.Structure):
    _fields_ = [
        ("pid", _U32),
        ("timestamp", _U64),
        ("gpu", _U32),
        ("memory", _U32),
        ("encoder", _U32),
        ("decoder", _U32),
    ]


def _read_array(record, query):
    """Handle the NVML size negotiation race when clients start or exit."""
    capacity = 32
    for _ in range(4):
        data = (record * capacity)()
        count = _U32(capacity)
        code = query(data, C.byref(count))
        if code == 0 and count.value <= capacity:
            return data[: count.value], 0
        if code not in (0, _INSUFFICIENT_SIZE):
            return [], code
        capacity = max(capacity * 2, count.value + 16)
        if capacity > 1_000_000:
            break
    return [], _INSUFFICIENT_SIZE


def _name(pid):
    try:
        with open(f"/proc/{pid}/comm", "rb") as handle:
            return handle.read().decode("utf-8", "replace").rstrip("\n")
    except OSError:
        return f"PID {pid}"


def _clients(contexts, utilization):
    by_pid = {}
    for kind, entries in contexts:
        for entry in entries:
            if not entry.pid:
                continue
            item = by_pid.get(entry.pid)
            if item is None:
                item = by_pid[entry.pid] = dict(
                    type=kind,
                    name=_name(entry.pid),
                    used=None,
                    gpu=None,
                    memory=None,
                    encoder=None,
                    decoder=None,
                )
            elif item["type"] != kind:
                item["type"] = "C+G"
            # A mixed process appears in both lists. Each list reports
            # its whole allocation, so summing would double count VRAM.
            if entry.used != _U64(-1).value:
                item["used"] = max(item["used"] or 0, entry.used)
    # Only report current contexts. Samples can outlive a process.
    for sample in sorted(utilization, key=lambda s: s.timestamp):
        item = by_pid.get(sample.pid)
        if item is not None:
            for metric in ("gpu", "memory", "encoder", "decoder"):
                value = getattr(sample, metric)
                item[metric] = value if value <= 100 else None
    return by_pid


class GpuMonitor:
    def __init__(self, pcie_rates=False):
        self._lib = None
        self._retry = 0
        self._max_clocks = {}
        # Each throughput call blocks for a 20 ms driver sampling period.
        self.pcie_rates = pcie_rates
        self.error = ""

    def close(self):
        if self._lib is not None:
            self._lib.nvmlShutdown()
            self._lib = None
        self._max_clocks.clear()

    def _call(self, name, *args):
        fn = getattr(self._lib, "nvml" + name, None)
        return fn(*args) if fn is not None else _NOT_SUPPORTED

    def _reason(self, code):
        error = self._lib.nvmlErrorString(code)
        return error.decode("utf-8", "replace") if error else f"Error {code}"

    def _connect(self):
        try:
            lib = C.CDLL("libnvidia-ml.so.1")
            lib.nvmlErrorString.restype = C.c_char_p
            code = lib.nvmlInit_v2()
        except (OSError, AttributeError) as exc:
            self.error = f"NVIDIA driver unavailable. {exc}"
            return False
        self._lib = lib
        if code:
            self.error = "NVIDIA driver unavailable. " + self._reason(code)
            self._lib = None
            return False
        return True

    def _string(self, fn, *args):
        buf = C.create_string_buffer(256)
        if self._call(fn, *args, buf, len(buf)) == 0:
            return buf.value.decode("utf-8", "replace")
        return ""

    def _memory(self, dev):
        mem = _MemoryV2(C.sizeof(_MemoryV2) | (2 << 24))
        if self._call("DeviceGetMemoryInfo_v2", dev, C.byref(mem)) != 0:
            mem = _Memory()
            if self._call("DeviceGetMemoryInfo", dev, C.byref(mem)) != 0:
                return dict(total=None, free=None, used=None, reserved=None)
        return dict(
            total=mem.total, free=mem.free, used=mem.used, reserved=getattr(mem, "reserved", None)
        )

    def _processes(self, dev, errors):
        contexts = []
        for kind, query in (("C", "Compute"), ("G", "Graphics")):
            for suffix, record in (("_v3", _Process), ("_v2", _Process), ("", _ProcessV1)):
                fn = getattr(self._lib, f"nvmlDeviceGet{query}RunningProcesses{suffix}", None)
                if fn is not None:
                    entries, code = _read_array(record, lambda arr, n: fn(dev, n, arr))
                    if code:
                        errors.append(query + " processes unavailable. " + self._reason(code))
                    contexts.append((kind, entries))
                    break
            else:
                errors.append(query + " process enumeration unavailable.")
        # Query the most recent second on every poll, independent of the UI
        # update interval. A paused view must not replay stale activity.
        since = _U64(time.time_ns() // 1000 - 1_000_000)
        samples, code = _read_array(
            _Usage, lambda arr, n: self._call("DeviceGetProcessUtilization", dev, arr, n, since)
        )
        if code not in (0, _NOT_FOUND, _NOT_SUPPORTED):
            errors.append("Process utilization unavailable. " + self._reason(code))
        return _clients(contexts, samples)

    def _device(self, dev, index, driver, errors):
        def read(metric, *args, scale=1):
            value = _U32()
            if self._call("DeviceGet" + metric, dev, *args, C.byref(value)) == 0:
                if value.value != _U32(-1).value:
                    return value.value * scale
            return None

        def codec(metric):
            value, period = _U32(), _U32()
            if (
                self._call("DeviceGet" + metric + "Utilization", dev, C.byref(value), C.byref(period))
                == 0
                and value.value <= 100
            ):
                return value.value
            return None

        pci = _Pci()
        self._call("DeviceGetPciInfo_v3", dev, C.byref(pci))
        rates = _Utilization()
        valid = self._call("DeviceGetUtilizationRates", dev, C.byref(rates)) == 0
        state = read("PerformanceState")
        temperature = read("Temperature", 0)
        limit = read("EnforcedPowerLimit", scale=0.001)
        if limit is None:
            limit = read("PowerManagementLimit", scale=0.001)
        uuid = self._string("DeviceGetUUID", dev)
        key = uuid or index
        if key not in self._max_clocks:
            self._max_clocks[key] = read("MaxClockInfo", 0), read("MaxClockInfo", 2)
        max_core, max_memory = self._max_clocks[key]
        return dict(
            index=index,
            driver=driver,
            name=self._string("DeviceGetName", dev) or f"NVIDIA GPU {index}",
            uuid=uuid,
            bus=(pci.bus or pci.legacy).decode("ascii", "replace"),
            **self._memory(dev),
            gpu=rates.gpu if valid and rates.gpu <= 100 else None,
            memory=rates.memory if valid and rates.memory <= 100 else None,
            encoder=codec("Encoder"),
            decoder=codec("Decoder"),
            temp=temperature if temperature is not None and 0 < temperature <= 150 else None,
            fan=read("FanSpeed"),
            watts=read("PowerUsage", scale=0.001),
            limit=limit,
            pstate=state if state is not None and state < 16 else None,
            core_clock=read("ClockInfo", 0),
            mem_clock=read("ClockInfo", 2),
            max_core_clock=max_core,
            max_mem_clock=max_memory,
            pcie_gen=read("CurrPcieLinkGeneration"),
            pcie_width=read("CurrPcieLinkWidth"),
            pcie_tx=read("PcieThroughput", 0, scale=1024) if self.pcie_rates else None,
            pcie_rx=read("PcieThroughput", 1, scale=1024) if self.pcie_rates else None,
            processes=self._processes(dev, errors),
        )

    def sample(self):
        if self._lib is None:
            if time.monotonic() < self._retry:
                return []
            if not self._connect():
                self._retry = time.monotonic() + 10
                return []
        count = _U32()
        code = self._call("DeviceGetCount_v2", C.byref(count))
        if code or count.value == 0:
            self.error = self._reason(code) if code else "No NVIDIA devices found."
            self.close()
            self._retry = time.monotonic() + 10
            return []

        devices, errors = [], []
        driver = self._string("SystemGetDriverVersion")
        for index in range(count.value):
            dev = C.c_void_p()
            code = self._call("DeviceGetHandleByIndex_v2", index, C.byref(dev))
            if code:
                errors.append(f"GPU {index} unavailable. " + self._reason(code))
                continue
            devices.append(self._device(dev, index, driver, errors))
        self.error = " ".join(errors)
        return devices
