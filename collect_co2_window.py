"""Transport only. This is the ONLY module that opens the serial port.

Callbacks receive (kind, payload, UTC ISO timestamp, analysis clock seconds).
No background work occurs merely by importing this module.
"""
import csv
import math
import time
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def parse_line(line):
    line = line.strip()
    if not line or line.startswith("elapsed_s,"):
        return None
    if line == "# BOOT":
        return "boot", {}
    if line.startswith(("#WINDOW,", "#WINDOW_INIT,")):
        kind, elapsed, state = line.split(",")
        elapsed, state = float(elapsed), int(state)
        if not math.isfinite(elapsed) or elapsed < 0 or state not in (0, 1):
            raise ValueError("invalid window packet")
        return "window", {"elapsed_s": elapsed, "window_open": state,
                          "actual_event": kind == "#WINDOW"}
    if line.startswith("#"):
        return "log", {"message": line}
    parts = line.split(",")
    if len(parts) != 5:
        raise ValueError("expected five measurement columns")
    elapsed, co2, temp, humidity = map(float, parts[:4])
    state = int(parts[4])
    if not all(math.isfinite(x) for x in (elapsed, co2, temp, humidity)):
        raise ValueError("non-finite measurement")
    if elapsed < 0 or co2 <= 0 or state not in (0, 1):
        raise ValueError("invalid measurement")
    return "sample", dict(elapsed_s=elapsed, co2_ppm=co2,
                          temperature_c=temp, humidity_pct=humidity, window_open=state)


def run_serial(stop, emit, port="COM5", baud=115200):
    import serial  # Replay does not need a serial driver or a connected ESP32.
    with serial.Serial(port, baud, timeout=0.5) as device:
        device.reset_input_buffer()
        # Opening can reset ESP32; initial packets are handled by the service.
        emit("connected", {"port": port}, utc_now(), time.monotonic())
        pending = b""
        while not stop.is_set():
            chunk = device.read_until(b"\n")
            if not chunk:
                emit("tick", {}, utc_now(), time.monotonic())
                continue
            pending += chunk
            if len(pending) > 4096:
                pending = b""
                emit("log", {"message": "Serial data is too long; skipped."}, utc_now(), time.monotonic())
                continue
            if not pending.endswith(b"\n"):
                continue
            line = pending.decode("utf-8", errors="replace").strip()
            pending = b""
            try:
                packet = parse_line(line)
            except (ValueError, OverflowError):
                emit("log", {"message": "Skipped invalid packet: " + line[:160]}, utc_now(), time.monotonic())
                continue
            if packet:
                emit(*packet, utc_now(), time.monotonic())


def load_replay(csv_path, event_path=None):
    """Read an explicitly chosen CSV. Never infer window states from CO2."""
    packets = []
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"timestamp", "elapsed_s", "co2_ppm", "temperature_c", "humidity_pct", "window_open"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Replay CSV must have a window_open column; plot old four-column files with plot_three_signals.py instead.")
        for row in reader:
            stamp = datetime.fromisoformat(row["timestamp"])
            if stamp.tzinfo is None:
                raise ValueError("CSV timestamp must include a timezone")
            packet = parse_line(",".join(row[k] for k in (
                "elapsed_s", "co2_ppm", "temperature_c", "humidity_pct", "window_open")))
            packets.append((stamp.timestamp(), 1, packet[0], packet[1], row["timestamp"]))
    if event_path and Path(event_path).exists():
        with Path(event_path).open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                name = row["event"]
                stamp = datetime.fromisoformat(row["timestamp"]).timestamp()
                if name in ("boot", "device_time_reset"):
                    packets.append((stamp, 0, "boot", {}, row["timestamp"]))
                elif name in ("opened", "closed", "initial_state", "first_sample_state"):
                    payload = dict(window_open=int(row["window_open"]),
                                   elapsed_s=float(row["elapsed_s"]),
                                   actual_event=name in ("opened", "closed"))
                    packets.append((stamp, 0, "window", payload, row["timestamp"]))
    if not packets:
        raise ValueError("Replay CSV contains no data.")
    return sorted(packets, key=lambda x: (x[0], x[1]))


def run_replay(stop, emit, csv_path, speed=60, event_path=None):
    packets = load_replay(csv_path, event_path)
    origin = packets[0][0]
    wall_start = time.monotonic()
    emit("connected", {"source": str(csv_path)}, packets[0][4], 0)
    for stamp, _, kind, payload, text_stamp in packets:
        target = stamp - origin
        while True:
            remaining = target / speed - (time.monotonic() - wall_start)
            if remaining <= 0:
                break
            if stop.wait(min(0.2, remaining)):
                return
            virtual_now = min(target, (time.monotonic() - wall_start) * speed)
            iso = datetime.fromtimestamp(origin + virtual_now, timezone.utc).isoformat()
            emit("tick", {}, iso, virtual_now)
        if stop.is_set():
            return
        emit(kind, payload, text_stamp, target)
    emit("finished", {}, packets[-1][4], packets[-1][0] - origin)
