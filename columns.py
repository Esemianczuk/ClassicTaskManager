"""Shared table fields, sizes and display formats. No display is required."""

from datetime import datetime


def size(n):
    if n is None:
        return "—"
    for unit in ["B", "KB", "MB", "GB", "TB", "PB"]:
        if abs(n) < 1024 or unit == "PB":
            return (f"{n:.0f}" if unit == "B" or n >= 100 else f"{n:.1f}") + " " + unit
        n /= 1024


def duration(seconds):
    total = int(seconds)
    h, rest = divmod(total, 3600)
    return f"{h}:{rest//60:02}:{rest%60:02}"


def fmt(v, kind):
    if v is None:
        return "—" if kind in ("pct", "rate", "kb", "size", "number", "speed") else ""
    if kind == "temperature":
        return f"{v:.1f} °C"
    if kind == "command":
        from winmon import safe_command as _safe_command

        return _safe_command(v)
    if kind == "pct":
        return f"{v:.1f}%" if v >= 0.1 or v == 0 else "<0.1%"
    if kind == "kb":
        return f"{v//1024:,} K"
    if kind == "size":
        return size(v)
    if kind == "rate":
        return size(v) + "/s"
    if kind == "cpu_time":
        return duration(v)
    if kind == "stamp":
        return datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S")
    if kind == "speed":
        return f"{v/1000:g} Gbps" if v >= 1000 else f"{v:g} Mbps"
    if kind == "number":
        return f"{v:,}"
    if kind == "desktop":
        return "All" if v == -1 else str(v + 1)
    return str(v)


# key, caption, width, format. Negative widths denote initially hidden columns.
P_COLUMNS = [
    ("name", "Image Name", 148, ""),
    ("pid", "PID", 73, "id"),
    ("user", "User Name", 93, ""),
    ("cpu", "CPU", 63, "pct"),
    ("rss", "Mem Usage", 102, "kb"),
    ("gpu", "GPU", 63, "pct"),
    ("vram", "GPU Memory", 104, "size"),
    ("status", "Status", 90, ""),
    ("engine", "GPU Engine", -110, ""),
    ("ppid", "Parent PID", -88, "id"),
    ("time", "CPU Time", -96, "cpu_time"),
    ("command", "Command Line", -520, "command"),
    ("exe", "Image Path Name", -350, ""),
    ("threads", "Threads", -78, "number"),
    ("nice", "Nice", -55, "id"),
    ("priority", "Priority", -70, "id"),
    ("read_rate", "I/O Read/s", -100, "rate"),
    ("write_rate", "I/O Write/s", -100, "rate"),
    ("read", "I/O Read Bytes", -118, "size"),
    ("write", "I/O Write Bytes", -118, "size"),
    ("started", "Start Time", -156, "stamp"),
    ("vms", "Virtual Memory", -125, "kb"),
    ("peak", "Peak Mem Usage", -132, "kb"),
    ("shared", "Shared Memory", -126, "kb"),
    ("faults", "Page Faults", -96, "number"),
    ("fds", "Open FDs", -85, "number"),
    ("session", "Session ID", -91, "id"),
    ("uid", "User ID", -78, "id"),
]
G_COLUMNS = [
    ("name", "Image Name", 137, ""),
    ("pid", "PID", 74, "id"),
    ("engine", "Type", 54, ""),
    ("gpu", "GPU", 63, "pct"),
    ("vram", "GPU Memory", 106, "size"),
    ("memory", "Mem I/O", 73, "pct"),
    ("encoder", "Encode", 72, "pct"),
    ("decoder", "Decode", 72, "pct"),
    ("user", "User Name", 82, ""),
    ("cpu", "CPU", -63, "pct"),
    ("rss", "Mem Usage", -102, "kb"),
    ("command", "Command Line", -540, "command"),
    ("status", "Status", -94, ""),
    ("ppid", "Parent PID", -82, "id"),
]
W_COLUMNS = [
    ("title", "Task", 292, ""),
    ("status", "Status", 111, ""),
    ("cpu", "CPU", 68, "pct"),
    ("rss", "Memory", 99, "size"),
    ("gpu", "GPU", 68, "pct"),
    ("vram", "GPU Memory", 113, "size"),
    ("members", "Processes", -93, "number"),
    ("root_pid", "Group PID", -92, "id"),
    ("pid", "PID", -75, "id"),
    ("app", "Application", -130, ""),
    ("desktop", "Desktop", -90, "desktop"),
]
S_COLUMNS = [
    ("name", "Name", 212, ""),
    ("pid", "PID", 76, "id"),
    ("description", "Description", 288, ""),
    ("status", "Status", 100, ""),
    ("scope", "Group", 80, ""),
]
U_COLUMNS = [
    ("name", "User", 146, ""),
    ("sid", "ID", 55, ""),
    ("status", "Status", 82, ""),
    ("client", "Client Name", 117, ""),
    ("kind", "Session", 86, ""),
    ("seat", "Seat", 80, ""),
    ("started", "Logon Time", 155, "stamp"),
    ("leader", "Leader PID", -82, "id"),
]
A_NET_COLUMNS = [
    ("name", "Application", 177, ""),
    ("pid", "PID", 72, "id"),
    ("tx", "Send/s", 94, "rate"),
    ("rx", "Receive/s", 97, "rate"),
    ("total", "Total/s", 98, "rate"),
    ("tcp", "TCP", 55, "number"),
    ("udp", "UDP", 52, "number"),
    ("listeners", "Listening", 75, "number"),
    ("members", "Processes", -86, "number"),
    ("received", "TCP Received", -112, "size"),
    ("sent", "TCP Sent", -112, "size"),
    ("user", "User Name", -103, ""),
]


N_COLUMNS = [
    ("name", "Adapter Name", 178, ""),
    ("usage", "Network Utilization", 133, "pct"),
    ("speed", "Link Speed", 100, "speed"),
    ("status", "State", 104, ""),
    ("tx", "Sent", 100, "rate"),
    ("rx", "Received", 100, "rate"),
    ("ip", "IP Address", -150, ""),
    ("received", "Bytes Received", -110, "size"),
    ("sent", "Bytes Sent", -112, "size"),
    ("errors", "Errors", -70, "number"),
    ("drops", "Dropped", -78, "number"),
]


D_COLUMNS = [
    ("name", "Disk", 67, ""),
    ("model", "Model", 177, ""),
    ("type", "Type", 47, ""),
    ("capacity", "Capacity", 71, "size"),
    ("busy", "Active", 60, "pct"),
    ("read_rate", "Read", 78, "rate"),
    ("write_rate", "Write", 78, "rate"),
    ("iops", "IOPS", 58, "number"),
    ("queue", "Queue", 54, "number"),
    ("latency", "Avg. ms", 64, "number"),
    ("inflight", "In progress", -93, "number"),
    ("reads", "Reads/sec", -90, "number"),
    ("writes", "Writes/sec", -90, "number"),
    ("read_ms", "Read ms", -78, "number"),
    ("write_ms", "Write ms", -78, "number"),
    ("read", "Total Read", -98, "size"),
    ("write", "Total Written", -102, "size"),
]
