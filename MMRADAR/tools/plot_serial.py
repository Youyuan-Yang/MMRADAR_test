#!/usr/bin/env python3
import argparse
import asyncio
import os
import re
import sys
import threading
import time
from collections import deque
from pathlib import Path
from queue import Empty, Queue

os.environ.setdefault(
    "MPLCONFIGDIR",
    str(Path(__file__).resolve().parents[1] / ".matplotlib"),
)

import matplotlib

matplotlib.use("TkAgg")
import matplotlib.animation as animation
import matplotlib.pyplot as plt


BLE_TX_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"
STATUS_PREFIX = "__STATUS__:"
ERROR_PREFIX = "__ERROR__:"

VALUE_RE = re.compile(
    r"^(breath_rate|heart_rate|distance)\s*:?\s*(-?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
PRESENCE_RE = re.compile(r"^presence\s*:?\s*([01])", re.IGNORECASE)

LABELS = {
    "breath_rate": "Breath",
    "heart_rate": "Heart",
    "distance": "Distance",
}
UNITS = {
    "breath_rate": "breaths/min",
    "heart_rate": "bpm",
    "distance": "cm",
}


def put_status(queue, message):
    queue.put((time.time(), f"{STATUS_PREFIX}{message}"))


async def find_ble_device(name, address, timeout):
    try:
        from bleak import BleakScanner
    except ImportError as exc:
        raise RuntimeError("Install BLE dependency first: python3 -m pip install -r requirements.txt") from exc

    if address:
        device = await BleakScanner.find_device_by_address(address, timeout=timeout)
        if device:
            return device
        raise RuntimeError(f"BLE address {address!r} not found")

    devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
    for device, adv in devices.values():
        if name.lower() in {(device.name or "").lower(), (adv.local_name or "").lower()}:
            return device

    seen = ", ".join(sorted({d.name for d, _a in devices.values() if d.name})[:8])
    raise RuntimeError(f"BLE device {name!r} not found. Seen: {seen or 'none'}")


async def ble_loop(args, queue, stop_event):
    try:
        from bleak import BleakClient
    except ImportError as exc:
        raise RuntimeError("Install BLE dependency first: python3 -m pip install -r requirements.txt") from exc

    target = args.ble_address or args.ble_name
    while not stop_event.is_set():
        try:
            put_status(queue, f"Bluetooth connecting: scanning for {target}")
            device = await find_ble_device(args.ble_name, args.ble_address, args.scan_timeout)
            put_status(queue, f"Bluetooth connecting: found {device.name or device.address}")

            buffer = bytearray()

            def on_data(_sender, data):
                nonlocal buffer
                buffer.extend(data)
                while b"\n" in buffer:
                    line, _, buffer = buffer.partition(b"\n")
                    text = line.decode("utf-8", errors="replace").strip()
                    if text:
                        queue.put((time.time(), text))

            def on_disconnect(_client):
                put_status(queue, "Bluetooth disconnected: reconnecting")

            async with BleakClient(device, disconnected_callback=on_disconnect) as client:
                await client.start_notify(BLE_TX_UUID, on_data)
                put_status(queue, f"Bluetooth connected: {device.name or device.address}")
                while client.is_connected and not stop_event.is_set():
                    await asyncio.sleep(0.1)
        except Exception as exc:
            if stop_event.is_set():
                break
            put_status(queue, f"Bluetooth connection failed: {exc}")
            await asyncio.sleep(args.retry_delay)


def ble_thread(args, queue, stop_event):
    try:
        asyncio.run(ble_loop(args, queue, stop_event))
    except Exception as exc:
        queue.put((time.time(), f"{ERROR_PREFIX}{exc}"))


def append_point(timestamp, start_time, times, latest, breath, heart, distance, window):
    elapsed = timestamp - start_time
    times.append(elapsed)
    breath.append(latest["breath_rate"])
    heart.append(latest["heart_rate"])
    distance.append(latest["distance"])

    while times and elapsed - times[0] > window:
        times.popleft()
        breath.popleft()
        heart.popleft()
        distance.popleft()


def format_value(key, value):
    return "--" if value is None else f"{value:.2f} {UNITS[key]}"


def main():
    parser = argparse.ArgumentParser(description="MMRADAR BLE real-time viewer.")
    parser.add_argument("--ble-name", default="MMRADAR", help="BLE device name.")
    parser.add_argument("--ble-address", help="BLE address. Use this if several devices have the same name.")
    parser.add_argument("--scan-timeout", type=float, default=8, help="BLE scan timeout in seconds.")
    parser.add_argument("--retry-delay", type=float, default=2, help="Seconds before reconnecting.")
    parser.add_argument("--window", type=float, default=30, help="Seconds shown on screen.")
    parser.add_argument("--print-values", action="store_true", help="Print received values.")
    args = parser.parse_args()

    queue = Queue()
    stop_event = threading.Event()
    threading.Thread(target=ble_thread, args=(args, queue, stop_event), daemon=True).start()

    start_time = time.time()
    last_data_at = 0
    present = False
    status = "Bluetooth connecting..."
    latest = {"breath_rate": None, "heart_rate": None, "distance": None}
    times, breath, heart, distance = deque(), deque(), deque(), deque()

    plt.style.use("dark_background")
    fig, (ax_vitals, ax_distance) = plt.subplots(
        2,
        1,
        sharex=True,
        figsize=(12, 7),
        gridspec_kw={"height_ratios": [2.2, 1]},
    )
    fig.canvas.manager.set_window_title("MMRADAR BLE Live")
    fig.patch.set_facecolor("#05070a")

    breath_line, = ax_vitals.plot([], [], label="Breath (breaths/min)", color="#00d4ff", linewidth=2.2)
    heart_line, = ax_vitals.plot([], [], label="Heart (bpm)", color="#ff3b5f", linewidth=2.3)
    distance_line, = ax_distance.plot([], [], label="Distance (cm)", color="#34f5a8", linewidth=2.0)

    ax_vitals.set_ylabel("Rate (breaths/min, bpm)")
    ax_distance.set_ylabel("Distance (cm)")
    ax_distance.set_xlabel("Time (s)")
    ax_vitals.set_ylim(0, 140)
    ax_distance.set_ylim(0, 300)
    ax_distance.set_xlim(0, args.window)

    for axis in (ax_vitals, ax_distance):
        axis.set_facecolor("#05070a")
        axis.grid(True, color="#1c3b45", linewidth=0.8, alpha=0.8)
        axis.tick_params(colors="#b9d6dc")
        for spine in axis.spines.values():
            spine.set_color("#2d5963")

    ax_vitals.legend(loc="upper left", frameon=False)
    ax_distance.legend(loc="upper left", frameon=False)
    status_text = fig.text(0.01, 0.01, status, color="#b9d6dc", fontsize=10, ha="left", va="bottom")
    prompt_text = fig.text(
        0.5,
        0.52,
        "Stand in detection area",
        color="#e6fbff",
        fontsize=28,
        fontweight="bold",
        ha="center",
        va="center",
    )

    def update(_frame):
        nonlocal last_data_at, present, status

        try:
            while True:
                timestamp, line = queue.get_nowait()

                if line.startswith(ERROR_PREFIX):
                    status = line.removeprefix(ERROR_PREFIX)
                    stop_event.set()
                    continue

                if line.startswith(STATUS_PREFIX):
                    status = line.removeprefix(STATUS_PREFIX)
                    continue

                presence_match = PRESENCE_RE.match(line)
                if presence_match:
                    present = presence_match.group(1) == "1"
                    status = "Radar ready" if present else "Stand in detection area"
                    continue

                value_match = VALUE_RE.match(line)
                if not value_match:
                    print(line)
                    continue

                key = value_match.group(1).lower()
                value = float(value_match.group(2))

                latest[key] = value
                last_data_at = timestamp
                append_point(timestamp, start_time, times, latest, breath, heart, distance, args.window)
                if args.print_values:
                    print(f"{LABELS[key]}: {value:.2f} {UNITS[key]}")
        except Empty:
            pass

        if present and last_data_at and time.time() - last_data_at > 5:
            status = f"Radar ready, waiting for new values ({time.time() - last_data_at:.0f}s)"

        breath_line.set_data(times, breath)
        heart_line.set_data(times, heart)
        distance_line.set_data(times, distance)

        if times:
            right = max(args.window, times[-1])
            ax_distance.set_xlim(max(0, right - args.window), right)

        ax_vitals.relim()
        ax_vitals.autoscale_view(scalex=False, scaley=True)
        ax_distance.relim()
        ax_distance.autoscale_view(scalex=False, scaley=True)

        fig.suptitle(
            "Breath: {}   Heart: {}   Distance: {}".format(
                format_value("breath_rate", latest["breath_rate"]),
                format_value("heart_rate", latest["heart_rate"]),
                format_value("distance", latest["distance"]),
            ),
            color="#e6fbff",
            fontsize=15,
            fontweight="bold",
        )
        status_text.set_text(status)
        prompt_text.set_visible(not present)
        return breath_line, heart_line, distance_line, status_text, prompt_text

    try:
        live_animation = animation.FuncAnimation(fig, update, interval=120, cache_frame_data=False)
        fig._live_animation = live_animation
        plt.tight_layout()
        fig.subplots_adjust(bottom=0.1)
        plt.show()
    finally:
        stop_event.set()

    return 0


if __name__ == "__main__":
    sys.exit(main())
