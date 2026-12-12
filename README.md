# gpulcd — Linux support for the GSCOLER GPU bracket temperature display

A small Python script that drives the digital temperature display on the
**GSCOLER ARGB GPU support bracket** on Linux. The official app only runs on
Windows. This script reads your CPU and GPU sensors and sends them to the
display in the same format the official app uses.

The display is a generic "reference" design (USB ID **`5131:2007`**) made by
Dongguan Hongtai Technology and sold under many brand names. The official app
lists this same ID for several brands, so the script may also work with other
displays that report `5131:2007`. Only the GSCOLER bracket has been tested.

## What it shows

The display's firmware has two ways of showing data:

| Option | What you see |
|---|---|
| `--display-mode 2` | Full cycle: CPU °C → CPU % → CPU °F → GPU °C + % → GPU °F |
| `--alternate 5` | CPU °C and GPU °C, switching every 5 seconds (no °F, no %) |
| `--cpu-flag 0` / `1` | A single screen: CPU or GPU temperature |

## Requirements

- Linux with Python 3 (no extra Python packages needed)
- The display's USB cable connected to a motherboard USB header
- Tested on CachyOS (Arch-based) with a Ryzen CPU and a Radeon RX 9070 XT

Sensors are read from the standard Linux `hwmon` interface:
- CPU temperature: `k10temp` (AMD Ryzen)
- GPU temperature, usage, power and clock: `amdgpu`

Intel CPUs and NVIDIA GPUs are not supported yet (their sensors have
different names). Pull requests are welcome.

## Install

**1. Copy the script**
```
mkdir -p ~/.local/bin
cp gpulcd.py ~/.local/bin/gpulcd.py
```

**2. Allow your user to talk to the display (no sudo needed afterwards)**
```
sudo cp 70-gpulcd.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger
```

**3. Test it** — the display should show CPU 12°C (press Ctrl+C to stop)
```
python3 ~/.local/bin/gpulcd.py --test
```

**4. Start it automatically at login**
```
mkdir -p ~/.config/systemd/user
cp gpulcd.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now gpulcd.service
```

To change what the display shows, edit the `ExecStart` line in
`~/.config/systemd/user/gpulcd.service`, then run
`systemctl --user daemon-reload && systemctl --user restart gpulcd`.

## Useful commands

```
python3 gpulcd.py --dump          # print sensor readings and the packet, send nothing
python3 gpulcd.py --test          # send fixed test values (CPU 12°C, GPU 34°C)
systemctl --user status gpulcd    # is the service running?
journalctl --user -u gpulcd -f    # live log output
```

## How it works

The display is a vendor-defined USB HID device with 64-byte input and output
reports and no report IDs. The Windows app sends one 64-byte packet every
200 ms and refreshes the values once per second. There is no handshake.

The packet starts with `00 01 02`, followed by CPU temperature, usage, power
and clock, GPU temperature, usage, power and clock, the date and time, RAM
usage, and display settings. See `build_packet()` in `gpulcd.py` for the full
byte layout.

Notes:
- CPU power reads 0 unless the script runs as root (Linux restricts RAPL
  energy readings).
- CPU voltage, fan speeds, memory temperature and memory clock are sent as 0.

## Credits

This project was built with the help of **Claude**, an AI assistant made by
Anthropic. Claude read the official app's code, worked out the USB packet
format, and wrote the script, udev rule and service file.

I (the repository owner) provided the hardware, ran the tests on the real
display, and confirmed which packet framing and display modes actually work.
I'm new to Linux and GitHub, so please be patient with issues and questions.

## Disclaimer

This is an unofficial community project. It is not affiliated with or
endorsed by GSCOLER or Dongguan Hongtai Technology. The packet format was
worked out for interoperability so the display can be used on Linux. No code
from the official app is included. Use at your own risk.
