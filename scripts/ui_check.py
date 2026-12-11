#!/usr/bin/env python3
"""Automated UI checks for Sonder on the CI emulator.

Runs on the GitHub Actions runner, drives the emulator through
`docker exec android adb ...`. Produces screenshots and a swipe
recording into the evidence directory given as argv[1].
No real accounts are used; the app PIN is the local test PIN.
"""
import os
import re
import subprocess
import sys
import time

PKG = "com.yulan.sonder"
PIN = "123456"
OUT = sys.argv[1] if len(sys.argv) > 1 else "evidence"
os.makedirs(OUT, exist_ok=True)


def adb(*args, check=False):
    cmd = ["docker", "exec", "android", "adb"] + list(args)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {r.stderr}")
    return r.stdout


def shot(name):
    adb("shell", "screencap", "-p", f"/sdcard/{name}.png")
    subprocess.run(
        ["docker", "cp", f"android:/sdcard/{name}.png", os.path.join(OUT, f"{name}.png")],
        check=False,
    )
    print(f"screenshot {name}")


def screen_size():
    out = adb("shell", "wm", "size")
    m = re.search(r"(\d+)x(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else (1080, 2280)


def tap(x, y, wait=1.2):
    adb("shell", "input", "tap", str(int(x)), str(int(y)))
    time.sleep(wait)


def dump_bounds_for_text(text):
    adb("shell", "uiautomator", "dump", "/sdcard/ui.xml")
    xml = adb("shell", "cat", "/sdcard/ui.xml")
    for m in re.finditer(r'text="([^"]*)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml):
        if m.group(1).strip() == text:
            x = (int(m.group(2)) + int(m.group(4))) // 2
            y = (int(m.group(3)) + int(m.group(5))) // 2
            return x, y
    return None


def unlock_pin(w, h):
    """Tap the PIN digits. Prefer accessibility bounds; fall back to a
    standard 3x4 keypad grid in the lower half of the screen."""
    for digit in PIN:
        pos = dump_bounds_for_text(digit)
        if pos:
            print(f"PIN digit {digit} via bounds {pos}")
            tap(*pos, wait=0.7)
        else:
            print(f"PIN digit {digit}: no bounds, using keypad grid fallback")
            grid = {
                "1": (0.25, 0.58), "2": (0.50, 0.58), "3": (0.75, 0.58),
                "4": (0.25, 0.66), "5": (0.50, 0.66), "6": (0.75, 0.66),
                "7": (0.25, 0.74), "8": (0.50, 0.74), "9": (0.75, 0.74),
                "0": (0.50, 0.82),
            }
            fx, fy = grid[digit]
            tap(w * fx, h * fy, wait=0.7)
    time.sleep(2.5)


def main():
    w, h = screen_size()
    print(f"screen {w}x{h}")
    adb("shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1")
    time.sleep(6)
    shot("01-launch")
    unlock_pin(w, h)
    shot("02-after-pin")
    # Swipe recording on the main list (scroll transparency / jank check)
    rec = subprocess.Popen(
        ["docker", "exec", "android", "adb", "shell", "screenrecord",
         "--time-limit", "18", "/sdcard/swipe.mp4"]
    )
    time.sleep(2)
    for i in range(3):
        adb("shell", "input", "swipe", str(w // 2), str(int(h * 0.75)),
            str(w // 2), str(int(h * 0.30)), "450")
        time.sleep(1.2)
    for i in range(2):
        adb("shell", "input", "swipe", str(w // 2), str(int(h * 0.30)),
            str(w // 2), str(int(h * 0.75)), "450")
        time.sleep(1.2)
    shot("03-after-swipes")
    rec.wait(timeout=40)
    subprocess.run(["docker", "cp", "android:/sdcard/swipe.mp4",
                    os.path.join(OUT, "swipe.mp4")], check=False)
    # Bottom dock sweep: tap across the dock area, screenshot each stop
    for i, fx in enumerate([0.12, 0.32, 0.52, 0.72, 0.90], start=4):
        tap(w * fx, h * 0.955, wait=2.0)
        shot(f"{i:02d}-dock-{i-3}")
    # Logcat tail for crash check
    log = adb("logcat", "-d", "-t", "400")
    with open(os.path.join(OUT, "logcat-tail.txt"), "w") as f:
        f.write(log)
    crashes = [ln for ln in log.splitlines()
               if "FATAL EXCEPTION" in ln or "SIGSEGV" in ln]
    with open(os.path.join(OUT, "summary.txt"), "w") as f:
        f.write(f"screen={w}x{h}\npackage={PKG}\n")
        f.write(f"crash_markers={len(crashes)}\n")
        for ln in crashes[:20]:
            f.write(ln + "\n")
    print("ui checks done")


if __name__ == "__main__":
    main()
