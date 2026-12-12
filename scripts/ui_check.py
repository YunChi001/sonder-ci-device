#!/usr/bin/env python3
"""Automated UI checks for Sonder on the CI emulator.

Runs on the GitHub Actions runner, drives the emulator through
`docker exec android adb ...`.

Coverage (round-2 D group): the WHOLE walk is video-recorded in
segments (screenrecord caps at 180s, so one long take would silently
truncate the tail):
  seg1 01-launch-pin   cold launch (entrance animation) -> PIN unlock
  seg2 02-chat-search  chat list, list swipes, search page, back
  seg3 03-tabs-pages   dock tabs 星尘集/发现/我的, 发现->动态 (moments),
                       我的->设置, backs
Recording is 720px wide (native 1440x3040 fails codec config on the
emulator). Segment stop/start gaps are ~2-3s; a screenshot is taken
on both sides of every gap so no state is unobserved.

Coordinates: semantics bounds first (uiautomator content-desc/text +
bounds, parsed from the live tree). Fixed fallback coordinates are
only used where a measured basis exists, and every tap logs whether
it went through bounds or the fallback:
  - PIN keypad fallback: run2 PIN page bounds (1440x3040) key centers
    x=300/720/1140, y=1692/2044/2396/2748.
  - Dock fallback: run5 review — four tabs, item centers
    x=.125/.375/.625/.875, dock center y=.937 (y=.955 is the dock
    bottom edge and taps miss; run5 dock-5 same-MD5 root cause).
    Semantics dock nodes (run2 ui.xml) sit at y 2780-2932/3040,
    center y=.939, consistent with the fallback.
  - Search entry fallback: run2 ui.xml bounds [64,408][1376,576]
    on 1440x3040, center (.500,.162).
  - 动态 / 设置 entries: label-only, no invented coordinates; if the
    label is not in the semantics tree the step is noted and skipped
    (no blind tap, no fake pass).

Evidence retrieval notes (run 48827259113 post-mortem):
- /sdcard lives on the EMULATOR filesystem, not the container's.
  `docker cp android:/sdcard/x.png` therefore always fails.
  Screenshots use `adb exec-out screencap -p` streamed straight to
  the runner; recordings use `adb pull` into the container /tmp
  first, then `docker cp` from there.
- screenrecord must be SIGINTed (or hit its time limit) so the mp4
  finalises before pulling; judge by the pulled file, not the
  wrapper's exit.

Hard judgement lines (DS selfcheck standard): screenshot <20KB,
two consecutive page screenshots with identical MD5 (navigation
did not happen), recording segment missing/<50KB, FATAL EXCEPTION /
ANR / SIGSEGV in this package's logcat -> FAIL, exit 1. Logcat is
filtered by this package's pid so emulator boot noise is not blamed
on the app. Missing expected semantics text is a note, not a fail
(semantics can lag mid-transition); screenshot MD5 + process
liveness + logcat carry the hard judgement.
"""
import hashlib
import os
import re
import subprocess
import sys
import time

PKG = "com.yulan.sonder"
PIN = "123456"
OUT = sys.argv[1] if len(sys.argv) > 1 else "evidence"
os.makedirs(OUT, exist_ok=True)

FAILURES = []
NOTES = []
SHOTS = []     # (name, path, md5, size)
SEGMENTS = []  # (name, path, md5, size)
TAPS = []      # (label, via, x, y)


def fail(msg):
    FAILURES.append(msg)
    print(f"FAIL: {msg}")


def note(msg):
    NOTES.append(msg)
    print(f"note: {msg}")


def adb(*args, check=False):
    cmd = ["docker", "exec", "android", "adb"] + list(args)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {r.stderr}")
    return r.stdout


def adb_binary(*args):
    cmd = ["docker", "exec", "android", "adb"] + list(args)
    r = subprocess.run(cmd, capture_output=True)
    return r.returncode, r.stdout, r.stderr


def verify_file(path, min_bytes, label):
    if not os.path.isfile(path):
        fail(f"{label}: file missing ({path})")
        return 0
    size = os.path.getsize(path)
    print(f"{label}: {path} {size} bytes")
    if size < min_bytes:
        fail(f"{label}: {size} bytes < {min_bytes} minimum")
    return size


def md5_of(path):
    return hashlib.md5(open(path, "rb").read()).hexdigest()


def shot(name):
    """Stream PNG straight from the emulator to the runner."""
    path = os.path.join(OUT, f"{name}.png")
    rc, data, err = adb_binary("exec-out", "screencap", "-p")
    if rc != 0 or not data.startswith(b"\x89PNG"):
        # Fallback: screencap on device, adb pull to container /tmp,
        # then docker cp from the container filesystem.
        print(f"exec-out screencap failed rc={rc} err={err[:200]!r}; trying pull path")
        adb("shell", "screencap", "-p", f"/sdcard/{name}.png")
        adb("pull", f"/sdcard/{name}.png", f"/tmp/{name}.png")
        subprocess.run(["docker", "cp", f"android:/tmp/{name}.png", path],
                       check=False)
    else:
        with open(path, "wb") as f:
            f.write(data)
    size = verify_file(path, 20 * 1024, f"screenshot {name}")
    md5 = ""
    if size:
        md5 = md5_of(path)
        if SHOTS and SHOTS[-1][2] == md5:
            fail(f"screenshot {name} MD5 identical to {SHOTS[-1][0]} "
                 f"(navigation/action had no effect)")
    SHOTS.append((name, path, md5, size))
    return path


# ---------------------------------------------------------------- UI tree

def ui_dump():
    """Return (xml, [(label, cx, cy), ...]) from the semantics tree.

    Flutter semantics surface as content-desc; text= stays empty
    (run2: every page had rich content-desc, zero text). Check both.
    uiautomator can fail mid-animation ('could not get idle state')
    and leave a stale/empty dump; retry once after a short wait.
    """
    xml = ""
    for attempt in range(3):
        adb("shell", "uiautomator", "dump", "/sdcard/ui.xml")
        xml = adb("shell", "cat", "/sdcard/ui.xml")
        # A dump with bounds but zero labelled nodes is a flaky
        # mid-transition capture (mirror run2: 01/02 empty, 设置
        # missed while the page xml taken seconds later had it).
        if 'content-desc="' in xml and any(
                t.strip() for t in re.findall(r'content-desc="([^"]*)"', xml)):
            break
        time.sleep(1.5)
    # Parse per <node> chunk, attrs independently: a single regex
    # spanning attrs breaks if any attr value contains '>' (the
    # stored run2 evidence has password="<redacted>" after
    # content-desc, which silently killed the old bounds regex and
    # forced every PIN tap onto the fallback grid).
    nodes = []
    for chunk in xml.split("<node ")[1:]:
        b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', chunk)
        if not b:
            continue
        cx = (int(b.group(1)) + int(b.group(3))) // 2
        cy = (int(b.group(2)) + int(b.group(4))) // 2
        for attr in ("content-desc", "text"):
            m = re.search(attr + r'="([^"]*)"', chunk)
            if m and m.group(1).strip():
                label = m.group(1).replace("&#10;", "\n").strip()
                nodes.append((label, cx, cy))
                break
    return xml, nodes


def ui_texts():
    xml, nodes = ui_dump()
    return xml, [n[0] for n in nodes]


def expect_text(page, needles):
    xml, texts = ui_texts()
    with open(os.path.join(OUT, f"{page}-ui.xml"), "w") as f:
        f.write(xml)
    if not texts:
        note(f"{page}: UI tree has no text/content-desc (semantics off?)")
        return
    for needle in needles:
        if not any(needle in t for t in texts):
            note(f"{page}: expected {needle!r} not in content-desc "
                 f"(saw: {[t[:24] for t in texts[:12]]})")
        else:
            print(f"{page}: expected {needle!r} present in content-desc")


def screen_size():
    out = adb("shell", "wm", "size")
    m = re.search(r"(\d+)x(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else (1080, 2280)


def tap(x, y, wait=1.2):
    adb("shell", "input", "tap", str(int(x)), str(int(y)))
    time.sleep(wait)


def find_label(nodes, label, match="exact", prefer_bottom=False):
    """Pick a semantics node for label.

    match: exact | startswith | contains | line (label equals one
    newline-separated line of a merged semantics node, e.g. the
    discover 动态 entry surfaces as "动\n动态\n2 条"). prefer_bottom picks the
    lowest node (dock entries share their label with page titles,
    e.g. 星尘集 title at top vs dock item at y~.94h).
    """
    hits = []
    for text, cx, cy in nodes:
        if match == "exact" and text == label:
            hits.append((cx, cy))
        elif match == "startswith" and text.startswith(label):
            hits.append((cx, cy))
        elif match == "contains" and label in text:
            hits.append((cx, cy))
        elif match == "line" and label in [ln.strip() for ln in text.split("\n")]:
            hits.append((cx, cy))
    if not hits:
        return None
    return max(hits, key=lambda p: p[1]) if prefer_bottom else hits[0]


def tap_label(label, w, h, fallback=None, match="exact",
              prefer_bottom=False, wait=1.6):
    """Tap by semantics bounds; measured fallback only if given.

    Returns True if a tap was issued. Every tap is logged with its
    route (bounds/fallback + coordinates) for report.md.
    """
    _, nodes = ui_dump()
    pos = find_label(nodes, label, match=match, prefer_bottom=prefer_bottom)
    if not pos:  # one re-dump: semantics trees arrive late/flaky
        time.sleep(1.5)
        _, nodes = ui_dump()
        pos = find_label(nodes, label, match=match, prefer_bottom=prefer_bottom)
    if pos:
        print(f"tap {label!r} via semantics bounds {pos}")
        TAPS.append((label, "bounds", pos[0], pos[1]))
        tap(*pos, wait=wait)
        return True
    if fallback is not None:
        fx, fy = fallback
        x, y = int(w * fx), int(h * fy)
        print(f"tap {label!r}: no bounds, measured fallback ({fx},{fy}) -> ({x},{y})")
        note(f"tap {label!r} used fallback coordinates ({fx},{fy})")
        TAPS.append((label, "fallback", x, y))
        tap(x, y, wait=wait)
        return True
    note(f"tap {label!r}: label not in semantics tree and no measured "
         f"fallback; step skipped (no blind tap)")
    TAPS.append((label, "skipped", -1, -1))
    return False


# ---------------------------------------------------------------- recording

class Recorder:
    """One screenrecord segment at 720px wide."""

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.proc = None
        self.name = None

    def start(self, name, time_limit=170):
        rec_w = 720
        rec_h = max(2, int(self.h * rec_w / self.w) // 2 * 2)  # even for codec
        self.name = name
        print(f"recording segment {name} at {rec_w}x{rec_h} (limit {time_limit}s)")
        self.proc = subprocess.Popen(
            ["docker", "exec", "android", "adb", "shell", "screenrecord",
             "--size", f"{rec_w}x{rec_h}", "--bit-rate", "4000000",
             "--time-limit", str(time_limit), f"/sdcard/{name}.mp4"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(1.5)  # let the encoder come up before acting

    def stop(self):
        if not self.proc:
            return
        name, proc = self.name, self.proc
        self.proc, self.name = None, None
        # SIGINT on device so the mp4 finalises; the docker/adb
        # wrapper may then exit or hang — judge by the pulled file.
        adb("shell", "pkill", "-INT", "screenrecord")
        try:
            out, _ = proc.communicate(timeout=20)
            if out.strip():
                print(f"screenrecord {name} output: {out.strip()[:300]}")
        except subprocess.TimeoutExpired:
            print(f"screenrecord {name} wrapper timed out; killing wrapper")
            proc.kill()
            note(f"segment {name}: screenrecord wrapper timed out; "
                 f"judged by pulled file")
        time.sleep(1)
        ls = adb("shell", "ls", "-l", f"/sdcard/{name}.mp4")
        print(f"on-device {name}.mp4: {ls.strip()}")
        adb("pull", f"/sdcard/{name}.mp4", f"/tmp/{name}.mp4")
        path = os.path.join(OUT, f"{name}.mp4")
        subprocess.run(["docker", "cp", f"android:/tmp/{name}.mp4", path],
                       check=False)
        size = verify_file(path, 50 * 1024, f"recording segment {name}")
        SEGMENTS.append((name, path, md5_of(path) if size else "", size))


# ---------------------------------------------------------------- steps

# Dock: four tabs (chat/stardust/discover/mine). Fallback centers from
# the run5 review; semantics bounds are tried first (prefer_bottom so
# the dock item wins over the same-labelled page title).
DOCK = [
    ("聊天", "startswith", 0.125),   # dock desc is "聊天\n3" (badge)
    ("星尘集", "exact", 0.375),
    ("发现", "exact", 0.625),
    ("我的", "exact", 0.875),
]
DOCK_Y = 0.937


def tap_dock(label, w, h, wait=2.0):
    match, fx = next((m, x) for name, m, x in DOCK if name == label)
    return tap_label(label, w, h, fallback=(fx, DOCK_Y), match=match,
                     prefer_bottom=True, wait=wait)


def unlock_pin(w, h):
    for _ in range(20):
        _, nodes = ui_dump()
        if find_label(nodes, "1"):
            break
        time.sleep(1)
    else:
        note("PIN keypad semantics not seen within 20s; grid fallback")
    for digit in PIN:
        # PIN digits are exact single-char semantics labels.
        _, nodes = ui_dump()
        pos = find_label(nodes, digit)
        if pos:
            print(f"PIN digit {digit} via bounds {pos}")
            TAPS.append((f"PIN {digit}", "bounds", pos[0], pos[1]))
            tap(*pos, wait=0.7)
        else:
            # Measured from run2 PIN page bounds (1440x3040):
            # key centers x=300/720/1140, y=1692/2044/2396/2748.
            grid = {
                "1": (0.208, 0.557), "2": (0.500, 0.557), "3": (0.792, 0.557),
                "4": (0.208, 0.672), "5": (0.500, 0.672), "6": (0.792, 0.672),
                "7": (0.208, 0.788), "8": (0.500, 0.788), "9": (0.792, 0.788),
                "0": (0.500, 0.904),
            }
            fx, fy = grid[digit]
            print(f"PIN digit {digit}: no bounds, keypad grid fallback")
            TAPS.append((f"PIN {digit}", "fallback", int(w * fx), int(h * fy)))
            tap(w * fx, h * fy, wait=0.7)
    # Unlock transition outlasts a fixed sleep (run2: 02 still showed
    # the PIN page 2.5s after entry, home by 03). Poll until the
    # locked marker leaves the semantics tree.
    for _ in range(15):
        _, descs = ui_texts()
        if descs and not any("已锁定" in d for d in descs):
            print("unlock confirmed via semantics")
            return
        time.sleep(1)
    note("unlock not confirmed via semantics within 15s (screenshot decides)")


def swipe(w, h, up=True):
    y1, y2 = (0.75, 0.30) if up else (0.30, 0.75)
    adb("shell", "input", "swipe", str(w // 2), str(int(h * y1)),
        str(w // 2), str(int(h * y2)), "450")
    time.sleep(1.2)


def back(wait=1.6):
    adb("shell", "input", "keyevent", "4")  # KEYCODE_BACK
    time.sleep(wait)


def collect_logcat():
    pid = adb("shell", "pidof", "-s", PKG).strip()
    print(f"package pid: {pid or 'not running'}")
    if pid:
        log = adb("logcat", "-d", f"--pid={pid}", "-t", "3000")
    else:
        fail(f"{PKG} not running at logcat collection (crashed?)")
        log = adb("logcat", "-d", "-t", "400")
    with open(os.path.join(OUT, "logcat-tail.txt"), "w") as f:
        f.write(log)
    markers = [ln for ln in log.splitlines()
               if "FATAL EXCEPTION" in ln or "SIGSEGV" in ln
               or ("ANR in" in ln and PKG in ln)]
    for ln in markers[:20]:
        fail(f"logcat marker: {ln.strip()[:200]}")
    dropped = [ln for ln in log.splitlines() if "Skipped" in ln and "frames" in ln]
    for ln in dropped[:5]:
        print(f"jank note: {ln.strip()[:200]}")
    return pid, markers


def write_reports(w, h, pid, markers):
    verdict = "PASS" if not FAILURES else "FAIL"
    with open(os.path.join(OUT, "summary.txt"), "w") as f:
        f.write(f"verdict={verdict}\nscreen={w}x{h}\npackage={PKG}\npid={pid}\n")
        f.write(f"segments={len(SEGMENTS)}\n")
        for name, path, md5, size in SEGMENTS:
            f.write(f"segment {name} {size}B md5={md5}\n")
        f.write(f"screenshots={len(SHOTS)}\n")
        for name, path, md5, size in SHOTS:
            f.write(f"shot {name} {size}B md5={md5}\n")
        for label, via, x, y in TAPS:
            f.write(f"tap {label} via={via} x={x} y={y}\n")
        f.write(f"crash_markers={len(markers)}\n")
        f.write(f"failures={len(FAILURES)}\n")
        for msg in FAILURES:
            f.write(f"FAIL {msg}\n")
        for msg in NOTES:
            f.write(f"note {msg}\n")
    with open(os.path.join(OUT, "report.md"), "w") as f:
        f.write(f"# Sonder CI selfcheck: {verdict}\n\n")
        f.write(f"screen {w}x{h}, package {PKG}, pid {pid or 'not running'}\n\n")
        f.write("## Video segments (720 wide, full walk)\n\n")
        f.write("| segment | bytes | md5 |\n|---|---|---|\n")
        for name, path, md5, size in SEGMENTS:
            f.write(f"| {name}.mp4 | {size} | {md5[:12]} |\n")
        f.write("\n## Screenshots\n\n| shot | bytes | md5 |\n|---|---|---|\n")
        for name, path, md5, size in SHOTS:
            f.write(f"| {name} | {size} | {md5[:12]} |\n")
        f.write("\n## Taps (bounds first, measured fallback only)\n\n")
        f.write("| label | via | x | y |\n|---|---|---|---|\n")
        for label, via, x, y in TAPS:
            f.write(f"| {label} | {via} | {x} | {y} |\n")
        f.write("\n## Failures\n\n")
        f.write("\n".join(f"- {m}" for m in FAILURES) or "- none")
        f.write("\n\n## Notes\n\n")
        f.write("\n".join(f"- {m}" for m in NOTES) or "- none")
        f.write("\n")
    return verdict


def main():
    w, h = screen_size()
    print(f"screen {w}x{h}")
    rec = Recorder(w, h)
    pid, markers = "", []
    try:
        # ---- seg1: cold launch (entrance animation) -> PIN unlock.
        # Recording starts BEFORE launch: run5 only polled to the PIN
        # page and never captured the entrance animation.
        rec.start("01-launch-pin")
        adb("shell", "monkey", "-p", PKG,
            "-c", "android.intent.category.LAUNCHER", "1")
        # Cold start splash outlasts 6s on the emulator (run2 01 was
        # still the splash). Poll for the PIN page semantics.
        for _ in range(45):
            time.sleep(1)
            _, descs = ui_texts()
            if any("已锁定" in d for d in descs):
                print("PIN page up")
                break
        else:
            note("PIN page semantics not seen within 45s of launch")
        shot("01-launch-pin")
        expect_text("01-launch-pin", ["Sonder", "已锁定"])
        unlock_pin(w, h)
        shot("02-after-pin")
        expect_text("02-after-pin", ["聊天"])
        rec.stop()

        # ---- seg2: chat list, swipes, search page and back.
        rec.start("02-chat-search")
        tap_dock("聊天", w, h)
        shot("03-chat-list")
        expect_text("03-chat-list", ["聊天", "搜索名字、消息、记忆"])
        for _ in range(3):
            swipe(w, h, up=True)
        for _ in range(2):
            swipe(w, h, up=False)
        shot("04-chat-after-swipes")
        # Search entry: semantics label, fallback center (.500,.162)
        # from run2 bounds [64,408][1376,576] on 1440x3040.
        if tap_label("搜索名字、消息、记忆", w, h,
                     fallback=(0.500, 0.162), wait=2.0):
            shot("05-search")
            expect_text("05-search", ["搜索"])
            back()
            shot("06-search-back")
            expect_text("06-search-back", ["聊天"])
        rec.stop()

        # ---- seg3: remaining dock tabs + reachable sub-pages.
        rec.start("03-tabs-pages")
        tap_dock("星尘集", w, h)
        shot("07-tab-stardust")
        expect_text("07-tab-stardust", ["星尘集"])
        tap_dock("发现", w, h)
        shot("08-tab-discover")
        expect_text("08-tab-discover", ["发现", "动态"])
        # 动态 = moments entry on the discover page; label-only.
        if tap_label("动态", w, h, match="line", wait=2.2):
            shot("09-moments")
            expect_text("09-moments", ["动态"])
            back()
            shot("10-moments-back")
        tap_dock("我的", w, h)
        shot("11-tab-mine")
        expect_text("11-tab-mine", ["我的", "设置"])
        if tap_label("设置", w, h, wait=2.2):
            shot("12-settings")
            expect_text("12-settings", ["设置"])
            back()
            shot("13-settings-back")
        rec.stop()
    except Exception as exc:  # evidence + report must still land
        fail(f"walk aborted: {type(exc).__name__}: {exc}")
        try:
            rec.stop()
        except Exception as stop_exc:
            note(f"recorder stop after abort failed: {stop_exc}")
    pid, markers = collect_logcat()
    verdict = write_reports(w, h, pid, markers)
    print(f"ui checks done: {verdict} ({len(FAILURES)} failures)")
    sys.exit(0 if not FAILURES else 1)


if __name__ == "__main__":
    main()
