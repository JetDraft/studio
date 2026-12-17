import os
import shutil
from pathlib import Path


def read_number(path):
    try:
        return int(path.read_text(encoding='ascii').strip())
    except (OSError, ValueError):
        return None


def memory_usage():
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ('length', wintypes.DWORD), ('load', wintypes.DWORD),
                ('total', ctypes.c_ulonglong), ('available', ctypes.c_ulonglong),
                ('page_file', ctypes.c_ulonglong), ('available_page_file', ctypes.c_ulonglong),
                ('virtual', ctypes.c_ulonglong), ('available_virtual', ctypes.c_ulonglong),
                ('extended_virtual', ctypes.c_ulonglong),
            ]

        info = MemoryStatus()
        info.length = ctypes.sizeof(info)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)) and info.total:
            return dict(total=info.total, available=info.available, limited=False)
        return None

    try:
        info = {}
        for line in Path('/proc/meminfo').read_text(encoding='ascii').splitlines():
            name, value = line.split(':', 1)
            if name in ('MemTotal', 'MemAvailable'):
                info[name] = int(value.split()[0]) * 1024
        total, available = info['MemTotal'], info['MemAvailable']
    except (OSError, KeyError, ValueError):
        return None
    cgroup = Path('/sys/fs/cgroup')
    for limit_path, used_path in (
        ('memory.max', 'memory.current'),
        ('memory/memory.limit_in_bytes', 'memory/memory.usage_in_bytes'),
    ):
        limit, used = read_number(cgroup / limit_path), read_number(cgroup / used_path)
        if limit is not None and 0 < limit < total and used is not None:
            return dict(total=limit, available=max(0, limit - used), limited=True)
    return dict(total=total, available=min(total, available), limited=False)


def temperature_celsius():
    sys = Path('/sys/class')
    sensors = list(sys.glob('thermal/thermal_zone*/temp'))
    for device in sys.glob('hwmon/hwmon*'):
        try:
            kind = (device / 'name').read_text(encoding='ascii').strip()
        except OSError:
            continue
        if kind in ('coretemp', 'k10temp', 'cpu_thermal'):
            sensors.extend(device.glob('temp*_input'))
    values = [value for path in sensors if (value := read_number(path)) is not None and -50000 < value < 200000]
    return round(max(values) / 1000, 1) if values else None


def resources(data):
    disk = shutil.disk_usage(data)
    return dict(memory=memory_usage(), disk=dict(total=disk.total, available=disk.free),
                temperature=temperature_celsius())
