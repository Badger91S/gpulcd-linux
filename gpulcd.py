#!/usr/bin/env python3
"""
gpulcd.py - Linux driver script for the HT "public" digital temperature display
(USB 5131:2007), sold as the GSCOLER ARGB GPU bracket display and under many
other brand names.

Packet format taken from the GSCOLER 1.0.11 Windows app
(resources/app.asar -> src/main/_baseClass/device_hid.js, default branch).
The app writes one 64-byte packet every 200 ms and refreshes the values
once per second. No handshake is needed.

Confirmed on a GSCOLER bracket: framing mode "b" works (the device expects the
packet without the leading 0x01, i.e. starting 00 01 02).
  --cpu-flag 0      show CPU          --cpu-flag 1      show GPU
  --display-mode 2  cycle CPU °C, CPU %, CPU °F, GPU °C + %, GPU °F
  --cycle N         seconds per screen when cycling (app default 5)
  --alternate N     script switches CPU <-> GPU every N seconds (Celsius only)

Usage:
  python3 gpulcd.py --test                  # fixed test numbers (CPU 12, GPU 34)
  python3 gpulcd.py --display-mode 2        # live values, cycling screens
  python3 gpulcd.py --cpu-flag 1            # live values, GPU only
  python3 gpulcd.py --dump                  # print sensors and packet, send nothing
"""
import argparse
import datetime
import glob
import os
import sys
import time

VID, PID = 0x5131, 0x2007
SEND_INTERVAL = 0.2     # app sends every 200 ms
REFRESH_INTERVAL = 1.0  # app refreshes values every 1000 ms


# ---------------------------------------------------------------- device ---

def find_hidraw():
    """Return /dev/hidrawN for the display, found by USB ID (not by number)."""
    for d in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            with open(os.path.join(d, "device", "uevent")) as f:
                for line in f:
                    if line.startswith("HID_ID="):
                        # Example: HID_ID=0003:00005131:00002007
                        _, vid, pid = line.strip().split("=", 1)[1].split(":")
                        if int(vid, 16) == VID and int(pid, 16) == PID:
                            return "/dev/" + os.path.basename(d)
        except (OSError, ValueError):
            continue
    return None


def write_packet(fd, pkt, mode):
    """
    mode 'a': the device receives the 64 bytes exactly as the app builds them
              (01 00 01 02 ...).
    mode 'b': the device receives them with the first byte stripped, as Windows
              would do if it treats byte 0 as a report ID (00 01 02 ...).
    On Linux, a leading 0x00 is treated as "no report ID" and removed by the
    kernel, so for mode b we prefix 0x00.
    """
    data = bytes(b & 0xFF for b in pkt)
    if mode == "a":
        os.write(fd, data)
    else:
        os.write(fd, b"\x00" + data[1:] + b"\x00")


# --------------------------------------------------------------- sensors ---

def read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def read_int(path):
    t = read_text(path)
    try:
        return int(t) if t is not None else None
    except ValueError:
        return None


def hwmons(name):
    out = []
    for h in glob.glob("/sys/class/hwmon/hwmon*"):
        if read_text(os.path.join(h, "name")) == name:
            out.append(h)
    return out


def hwmon_temp(h, labels=()):
    """Temperature in °C from a hwmon folder, preferring the given labels."""
    if not h:
        return None
    for want in labels:
        for lab in glob.glob(os.path.join(h, "temp*_label")):
            if read_text(lab) == want:
                v = read_int(lab.replace("_label", "_input"))
                if v is not None:
                    return v / 1000.0
    v = read_int(os.path.join(h, "temp1_input"))
    return v / 1000.0 if v is not None else None


def pick_discrete_gpu():
    """With two AMD GPUs (RX 9070 XT + Ryzen iGPU), pick the one with most VRAM."""
    best, best_vram = None, -1
    for h in hwmons("amdgpu"):
        vram = read_int(os.path.join(h, "device", "mem_info_vram_total")) or 0
        if vram > best_vram:
            best, best_vram = h, vram
    return best


class Sensors:
    def __init__(self):
        cpu = hwmons("k10temp")
        self.cpu_hw = cpu[0] if cpu else None
        self.gpu_hw = pick_discrete_gpu()
        self._stat_prev = self._read_stat()
        self._rapl_path = "/sys/class/powercap/intel-rapl:0/energy_uj"
        self._rapl_prev = self._read_rapl()

    # CPU usage from /proc/stat deltas
    @staticmethod
    def _read_stat():
        try:
            with open("/proc/stat") as f:
                v = [int(x) for x in f.readline().split()[1:]]
            return v[3] + v[4], sum(v)  # idle + iowait, total
        except (OSError, ValueError, IndexError):
            return None

    def cpu_usage(self):
        cur = self._read_stat()
        prev, self._stat_prev = self._stat_prev, cur
        if not cur or not prev or cur[1] <= prev[1]:
            return 0.0
        return 100.0 * (1 - (cur[0] - prev[0]) / (cur[1] - prev[1]))

    # CPU package power from RAPL (usually root-only; returns 0 otherwise)
    def _read_rapl(self):
        v = read_int(self._rapl_path)
        return (v, time.monotonic()) if v is not None else None

    def cpu_power(self):
        cur = self._read_rapl()
        prev, self._rapl_prev = self._rapl_prev, cur
        if not cur or not prev or cur[0] < prev[0] or cur[1] <= prev[1]:
            return 0.0
        return (cur[0] - prev[0]) / 1e6 / (cur[1] - prev[1])

    @staticmethod
    def cpu_clock():
        freqs = [read_int(p) for p in
                 glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq")]
        freqs = [f for f in freqs if f]
        return max(freqs) / 1000.0 if freqs else 0.0  # kHz -> MHz

    @staticmethod
    def mem_usage():
        info = {}
        try:
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    info[k] = int(v.split()[0])
            return 100.0 * (1 - info["MemAvailable"] / info["MemTotal"])
        except (OSError, KeyError, ValueError, ZeroDivisionError):
            return 0.0

    def read(self):
        g = self.gpu_hw
        gpu_power_uw = None
        if g:
            gpu_power_uw = read_int(os.path.join(g, "power1_average"))
            if gpu_power_uw is None:
                gpu_power_uw = read_int(os.path.join(g, "power1_input"))
        gpu_clock_hz = read_int(os.path.join(g, "freq1_input")) if g else None
        return {
            "cpu_temp": hwmon_temp(self.cpu_hw, ("Tctl", "Tdie")) or 0.0,
            "cpu_usage": self.cpu_usage(),
            "cpu_power": self.cpu_power(),
            "cpu_clock": self.cpu_clock(),
            "gpu_temp": hwmon_temp(g, ("edge",)) or 0.0,
            "gpu_usage": float(read_int(os.path.join(g, "device", "gpu_busy_percent")) or 0) if g else 0.0,
            "gpu_power": (gpu_power_uw or 0) / 1e6,
            "gpu_clock": (gpu_clock_hz or 0) / 1e6,
            "mem_usage": self.mem_usage(),
        }


# ---------------------------------------------------------------- packet ---

def int_dec(x):
    """Whole number and two-digit decimal part, like the app does."""
    x = max(0.0, float(x or 0))
    i = int(x)
    return i, int((x - i) * 100)


def hund_rem(x):
    """Split e.g. 5432 MHz into 54 and 32, like the app does."""
    v = int(max(0.0, float(x or 0)))
    return v // 100, v % 100


def build_packet(s, fahrenheit=False, display_mode=0, cycle=5, cpu_flag=0,
                 now=None):
    now = now or datetime.datetime.now()
    conv = (lambda c: c * 9 / 5 + 32) if fahrenheit else (lambda c: c)
    unit = 1 if fahrenheit else 0

    ct_i, ct_d = int_dec(min(conv(s["cpu_temp"]), 999))
    gt_i, gt_d = int_dec(min(conv(s["gpu_temp"]), 999))
    cu_i, cu_d = int_dec(s["cpu_usage"])
    gu_i, gu_d = int_dec(s["gpu_usage"])
    mu_i, mu_d = int_dec(s["mem_usage"])
    cp_i, cp_d = int_dec(s["cpu_power"])
    gp_i, _ = int_dec(s["gpu_power"])
    cc_h, cc_r = hund_rem(s["cpu_clock"])
    gc_h, gc_r = hund_rem(s["gpu_clock"])

    p = [0] * 64
    p[0:4] = [0x01, 0x00, 0x01, 0x02]
    p[4], p[5] = ct_i, ct_d          # CPU temperature
    p[6] = unit
    p[7] = cu_i                      # CPU usage
    p[8], p[9] = cp_i % 100, cp_d    # CPU power (last two digits), decimals
    p[10], p[11] = cc_h, cc_r        # CPU clock
    p[12], p[13] = 0, 0              # CPU voltage (not read)
    p[14], p[15] = gt_i, gt_d        # GPU temperature
    p[16] = unit
    p[17] = gu_i                     # GPU usage
    p[18], p[19] = gp_i % 100, 0     # GPU power (app always sends 0 decimals)
    p[20], p[21] = gc_h, gc_r        # GPU clock
    p[22:26] = [0, 0, 0, 0]          # fan speeds (not read)
    p[26] = now.year // 100
    p[27] = now.year % 100
    p[28], p[29] = now.month, now.day
    p[30], p[31], p[32] = now.hour, now.minute, now.second
    p[33] = (now.weekday() + 1) % 7  # JavaScript getDay(): Sunday = 0
    p[34] = mu_i                     # RAM usage
    p[35] = cp_i // 100              # CPU power hundreds
    p[36] = gp_i // 100              # GPU power hundreds
    p[37] = display_mode
    p[38] = cycle
    p[39] = cpu_flag
    p[41] = p[42] = display_mode
    p[43], p[44] = 0, 0              # memory temperature (not read)
    p[45] = unit
    p[46], p[47] = 0, 0              # memory clock (not read)
    p[48] = display_mode
    p[49], p[50], p[51] = cu_d, gu_d, mu_d
    return [b & 0xFF for b in p]


TEST_VALUES = {
    "cpu_temp": 12.0, "cpu_usage": 56.0, "cpu_power": 78.0, "cpu_clock": 4500.0,
    "gpu_temp": 34.0, "gpu_usage": 90.0, "gpu_power": 210.0, "gpu_clock": 2500.0,
    "mem_usage": 42.0,
}


# ------------------------------------------------------------------ main ---

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["a", "b"], default="b",
                    help="packet framing to use (see write_packet)")
    ap.add_argument("--test", action="store_true",
                    help="send fixed test values (CPU 12, GPU 34) instead of sensors")
    ap.add_argument("--dump", action="store_true",
                    help="print sensor readings and the packet once, send nothing")
    ap.add_argument("--fahrenheit", action="store_true")
    ap.add_argument("--display-mode", type=int, default=0)
    ap.add_argument("--cycle", type=int, default=5,
                    help="seconds between screens if the display cycles (app default 5)")
    ap.add_argument("--cpu-flag", type=int, default=0)
    ap.add_argument("--alternate", type=float, default=0, metavar="SECONDS",
                    help="switch between CPU and GPU every SECONDS (Celsius only; "
                         "use with display mode 0)")
    args = ap.parse_args()

    sensors = None if args.test else Sensors()

    def current_values():
        return TEST_VALUES if args.test else sensors.read()

    def cpu_flag():
        if args.alternate > 0:
            return int(time.monotonic() // args.alternate) % 2
        return args.cpu_flag

    def packet():
        return build_packet(current_values(), args.fahrenheit,
                            args.display_mode, args.cycle, cpu_flag())

    if args.dump:
        if sensors:
            print("CPU sensor folder:", sensors.cpu_hw)
            print("GPU sensor folder:", sensors.gpu_hw)
            time.sleep(1)  # let CPU usage / power deltas build up
        for k, v in current_values().items():
            print(f"  {k:10s} {v:8.1f}")
        print("Packet:", " ".join(f"{b:02x}" for b in packet()))
        return

    dev = find_hidraw()
    if not dev:
        sys.exit("Display (USB 5131:2007) not found. Is its USB cable connected?")
    try:
        fd = os.open(dev, os.O_WRONLY)
    except PermissionError:
        sys.exit(f"No permission to write {dev}. Run with sudo, or install the udev rule.")

    print(f"Sending to {dev}, mode {args.mode}"
          f"{' (TEST: CPU 12, GPU 34)' if args.test else ''}. Ctrl+C to stop.")
    pkt = packet()
    last_refresh = time.monotonic()
    try:
        while True:
            if time.monotonic() - last_refresh >= REFRESH_INTERVAL:
                pkt = packet()
                last_refresh = time.monotonic()
            try:
                write_packet(fd, pkt, args.mode)
            except OSError as e:
                print("write error:", e)
                time.sleep(1)
                new_dev = find_hidraw()
                if new_dev:
                    os.close(fd)
                    fd = os.open(new_dev, os.O_WRONLY)
            time.sleep(SEND_INTERVAL)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
