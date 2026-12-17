#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["pyserial"]
# ///
"""Hardware smoke test for the USB-CDC console skeleton.

Finds a connected Pico running this firmware and exercises the built-in
commands (help/info/temp/ps/ruido/uptime) plus the DTR session-boundary behavior
documented in the README, then reports pass/fail per check.

Two use cases:

1. Human, after flashing:
       uv run test/console_test.py

2. Coding agent (Claude Code or similar), before claiming a change is
   hardware-verified:
       uv run test/console_test.py --check
   This does discovery ONLY — no serial traffic — and exits 0 if exactly one
   device on the VID:PID announces this firmware's product string (PRODUCT_NAME,
   read from src/main.rs), 1 otherwise (including "board is present but
   currently sitting in BOOTSEL", which shows up as "not found" here since
   BOOTSEL mode doesn't expose a CDC port). Use this to decide whether to
   claim "verified on hardware" or "not hardware-tested" instead of guessing.

Discovery matches USB VID:PID 2E8A:000A (this skeleton's stock values) by
default. If you changed the VID/PID in main.rs for your own project, set
PICO_VID/PICO_PID (hex, no "0x" prefix) to match, or just pass --port /
set PICO_PORT to skip discovery entirely — same convention as flash.sh.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import sys
import time

import serial
import serial.tools.list_ports

DEFAULT_VID = os.environ.get("PICO_VID", "2E8A")
DEFAULT_PID = os.environ.get("PICO_PID", "000A")
BAUD = 115200


def find_ports(vid: str, pid: str) -> list[str]:
    """Ports whose VID:PID matches (case-insensitive). Doesn't open anything."""
    needle = f"{vid}:{pid}".upper()
    matches = []
    for p in serial.tools.list_ports.comports():
        hwid = (p.hwid or "").upper()
        if needle in hwid:
            matches.append(p.device)
    return sorted(matches)


def product_name() -> str | None:
    """PRODUCT_NAME from src/main.rs: every project generated from the template
    shares the stock VID:PID, but each sets its own product string."""
    main_rs = pathlib.Path(__file__).resolve().parent.parent / "src" / "main.rs"
    try:
        m = re.search(r'PRODUCT_NAME: &str = "([^"]*)"', main_rs.read_text())
    except OSError:
        return None
    return m.group(1) if m else None


def resolve_port(args: argparse.Namespace) -> str | None:
    if args.port:
        return args.port
    env_port = os.environ.get("PICO_PORT")
    if env_port:
        return env_port
    matches = find_ports(args.vid, args.pid)
    name = product_name()
    if matches and name:
        # Every board on the stock VID:PID (another derived project, a second
        # Pico) matches; only the ones announcing this firmware's product count.
        mine = [p.device for p in serial.tools.list_ports.comports() if p.device in matches and p.product == name]
        if len(mine) == 1:
            return mine[0]
        if not mine:
            seen = {p.device: p.product for p in serial.tools.list_ports.comports() if p.device in matches}
            print(f"NONE of the {len(matches)} devices on {args.vid}:{args.pid} announces product {name!r}: {seen}")
            print("Set PICO_PORT or pass --port to pick one anyway.")
            return None
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        print(f"AMBIGUOUS: multiple devices match {args.vid}:{args.pid}: {matches}")
        print("Set PICO_PORT or pass --port to disambiguate.")
        return None
    return None


class Check:
    def __init__(self, name: str):
        self.name = name
        self.ok: bool | None = None
        self.detail = ""

    def passed(self, detail: str = ""):
        self.ok = True
        self.detail = detail

    def failed(self, detail: str = ""):
        self.ok = False
        self.detail = detail

    def report(self):
        mark = "PASS" if self.ok else "FAIL"
        line = f"[{mark}] {self.name}"
        if self.detail:
            line += f" — {self.detail}"
        print(line)


def read_until_quiet(ser: serial.Serial, quiet_ms: int = 300, max_s: float = 2.0) -> str:
    """Reads whatever the firmware sends until `quiet_ms` passes with no new
    bytes, or `max_s` total elapsed — mirrors the firmware's own "drain until
    quiet" logic (see serial_task's post-open purge in console.rs)."""
    ser.timeout = quiet_ms / 1000.0
    deadline = time.monotonic() + max_s
    chunks = []
    while time.monotonic() < deadline:
        data = ser.read(4096)
        if data:
            chunks.append(data)
        else:
            if chunks:
                break
    return b"".join(chunks).decode("utf-8", errors="replace")


def send_command(ser: serial.Serial, cmd: str, max_s: float = 1.5) -> str:
    ser.reset_input_buffer()
    ser.write((cmd + "\r\n").encode("ascii"))
    return read_until_quiet(ser, quiet_ms=250, max_s=max_s)


def open_fresh_session(port: str) -> serial.Serial:
    """Opens the port and forces a real DTR low->high edge.

    pyserial raises DTR automatically on open, but if the line was already
    high — a lingering handle from a previous run, or a host process like
    ModemManager that auto-probes new ttyACM devices — that "raise" isn't a
    detectable edge, and the firmware (which sends the banner on DTR
    low->high, see serial_task in console.rs) never notices a new session.
    Forcing the drop ourselves guarantees the firmware sees a fresh open
    regardless of whatever state the line was already in.
    """
    ser = serial.Serial(port, BAUD, timeout=1)
    ser.dtr = False
    time.sleep(0.1)
    ser.reset_input_buffer()
    ser.dtr = True
    return ser


def run_tests(port: str, include_bootsel: bool, bootsel_disk: bool = False) -> list[Check]:
    checks: list[Check] = []

    c = Check(f"open {port} and read initial banner")
    try:
        ser = open_fresh_session(port)
    except serial.SerialException as e:
        c.failed(str(e))
        checks.append(c)
        return checks

    # Opening the port raises DTR — same trigger the firmware's serial_task
    # waits on (class.dtr()). Give it a moment, then read the banner + the
    # post-open purge window (~300ms, see console.rs).
    banner = read_until_quiet(ser, quiet_ms=400, max_s=2.0)
    if "help" in banner.lower() or banner.strip():
        c.passed(repr(banner.strip()[:60]))
    else:
        c.failed("no banner received — is the firmware actually running (not BOOTSEL)?")
    checks.append(c)

    c = Check("'help' lists commands")
    resp = send_command(ser, "help")
    if "comandos" in resp.lower() or "help" in resp.lower():
        c.passed()
    else:
        c.failed(repr(resp[:120]))
    checks.append(c)

    c = Check("'info' reports firmware provenance (git describe + commit date)")
    resp = send_command(ser, "info")
    m_fw = re.search(r"firmware:\s*(\S+)\s*\(([\d-]+)\)", resp, re.IGNORECASE)
    if m_fw and m_fw.group(1) != "desconocido":
        dirty = "-dirty" in m_fw.group(1)
        c.passed(
            f"{m_fw.group(1)} del {m_fw.group(2)}"
            + (" — OJO: binario compilado con cambios sin commitear" if dirty else "")
        )
    else:
        c.failed(repr(resp[:200]))
    checks.append(c)

    c = Check("'info' reports flash UID, reset reason and watchdog boot count")
    m_count = re.search(r"watchdog boot count:\s*(\d+)", resp, re.IGNORECASE)
    if (
        re.search(r"flash uid", resp, re.IGNORECASE)
        and re.search(r"reset", resp, re.IGNORECASE)
        and m_count
    ):
        c.passed(f"watchdog boot count: {m_count.group(1)}")
    else:
        c.failed(repr(resp[:200]))
    checks.append(c)

    c = Check("'temp' reports a plausible temperature")
    resp = send_command(ser, "temp")
    m = re.search(r"(-?\d+\.\d)\s*C", resp)
    if m and -20.0 <= float(m.group(1)) <= 85.0:
        c.passed(f"{m.group(1)} C")
    else:
        c.failed(repr(resp[:120]))
    checks.append(c)

    # 'ps 0' / 'ps 1' move the board's SMPS mode pin (board.rs), and 'ruido'
    # reports the ADC noise burst taken once a second with the PS mode it saw.
    # Only checks the plumbing (the mode round-trips into the burst), not the
    # noise figure itself: that depends on the board and is in the README.
    c = Check("'ps 0'/'ps 1' reach the board and 'ruido' sees the mode")
    seen = []
    for ps in ("0", "1"):
        send_command(ser, f"ps {ps}")
        time.sleep(2.0)  # board_task applies within 500 ms; one burst per second
        st = send_command(ser, "ps")
        rn = send_command(ser, "ruido")
        m_ps = re.search(r"PS fuente: (\d)", st)
        m_rn = re.search(r"sd (\d+\.\d+) min (\d+) max (\d+) \(ps (\d)", rn)
        if "sin levantar" in st:
            m_ps = None  # Pico W whose CYW43 never came up: the pin did not move
        seen.append((ps, m_ps and m_ps.group(1), m_rn and m_rn.group(4), m_rn and m_rn.group(1)))
    if all(want == got_ps == got_rn for want, got_ps, got_rn, _ in seen):
        c.passed(" · ".join(f"ps {w}: sd {sd}" for w, _, _, sd in seen))
    else:
        c.failed(repr(seen))
    checks.append(c)

    c = Check("'uptime' reports increasing milliseconds")
    resp1 = send_command(ser, "uptime")
    m1 = re.search(r"Uptime:\s*(\d+)\s*ms", resp1)
    time.sleep(0.3)
    resp2 = send_command(ser, "uptime")
    m2 = re.search(r"Uptime:\s*(\d+)\s*ms", resp2)
    if m1 and m2 and int(m2.group(1)) > int(m1.group(1)):
        c.passed(f"{m1.group(1)}ms -> {m2.group(1)}ms")
    else:
        c.failed(f"{resp1[:60]!r} / {resp2[:60]!r}")
    checks.append(c)

    c = Check("unknown command gets a clean error, not silence")
    resp = send_command(ser, "definitely-not-a-real-command")
    if "desconocido" in resp.lower() or "unknown" in resp.lower():
        c.passed()
    else:
        c.failed(repr(resp[:120]))
    checks.append(c)

    # A terminal (picocom, a script) may end the line with a bare \r. The echo
    # must still put the reply on its own line: "uptime\r\n" then the reply,
    # and a \r\n from the host must not echo as a blank line.
    c = Check("echo ends the typed line before the reply (bare \\r and \\r\\n)")
    got = []
    for eol in ("\r", "\r\n"):
        ser.reset_input_buffer()
        ser.write(("uptime" + eol).encode("ascii"))
        got.append(read_until_quiet(ser, quiet_ms=250, max_s=1.5))
    if all(re.match(r"uptime\r\nUptime: \d+ ms\r\n$", g) for g in got):
        c.passed()
    else:
        c.failed(repr(got))
    checks.append(c)

    ser.close()

    # ── DTR session-boundary check ──────────────────────────────────────
    # README claims: reopening the port doesn't glue leftover echo/garbage
    # onto the first real command. Reopen twice quickly (simulating a
    # terminal program probing the port) then confirm a real command still
    # gets a clean reply.
    c = Check("reopen-then-command has no stale-prefix garbage")
    try:
        for _ in range(2):
            probe = serial.Serial(port, BAUD, timeout=0.3)
            time.sleep(0.15)
            probe.close()
        ser = open_fresh_session(port)
        read_until_quiet(ser, quiet_ms=400, max_s=2.0)  # banner + purge
        resp = send_command(ser, "uptime")
        if re.search(r"Uptime:\s*\d+\s*ms", resp) and "desconocido" not in resp.lower():
            c.passed()
        else:
            c.failed(repr(resp[:120]))
        ser.close()
    except serial.SerialException as e:
        c.failed(str(e))
    checks.append(c)

    if include_bootsel:
        cmd = "bootsel disk" if bootsel_disk else "bootsel"
        c = Check(f"'{cmd}' reboots into BOOTSEL (device will disappear)")
        try:
            ser = open_fresh_session(port)
            read_until_quiet(ser, quiet_ms=400, max_s=2.0)
            ser.write(cmd.encode() + b"\r\n")
            time.sleep(0.5)
            ser.close()
            # Give the reboot a moment, then confirm the CDC port is gone.
            time.sleep(1.5)
            still_there = port in find_ports(DEFAULT_VID, DEFAULT_PID)
            if not still_there:
                c.passed("port disappeared — reboot to BOOTSEL succeeded")
                print("  NOTE: board is now in BOOTSEL. Run ./flash.sh to restore firmware.")
            else:
                c.failed("port is still present — reboot may not have happened")
        except serial.SerialException as e:
            c.passed(f"port dropped mid-command ({e}) — consistent with reboot")
        checks.append(c)

        # The whole point of the two variants is the mass-storage interface:
        # plain 'bootsel' must NOT expose the RPI-RP2 disk (that's what keeps
        # usb-storage I/O errors out of the host log), 'bootsel disk' must.
        # Linux-only — the label path doesn't exist elsewhere.
        disk = pathlib.Path("/dev/disk/by-label/RPI-RP2")
        if sys.platform.startswith("linux"):
            c = Check(f"'{cmd}' {'exposes' if bootsel_disk else 'hides'} the RPI-RP2 disk")
            # The kernel needs a moment to enumerate usb-storage and settle the
            # by-label symlink; absence has to survive the same wait to count.
            deadline = time.time() + 5.0
            while time.time() < deadline and disk.exists() != bootsel_disk:
                time.sleep(0.25)
            if disk.exists() == bootsel_disk:
                c.passed(f"{disk} {'present' if bootsel_disk else 'absent'}")
            elif bootsel_disk:
                c.failed(f"{disk} never appeared — mask=0 path not reached?")
            else:
                c.failed(f"{disk} appeared — DISABLE_MSC is not taking effect")
            checks.append(c)

    return checks


def run_info(port: str) -> int:
    """Opens the port, forces a fresh DTR edge, sends 'info' and prints the
    raw response. Exits 0 if the board answered, 1 otherwise. Meant for
    scripted measurement (see reenum_loop.sh), not for asserting content."""
    try:
        ser = open_fresh_session(port)
    except serial.SerialException as e:
        print(f"ERROR: could not open {port}: {e}")
        return 1

    try:
        read_until_quiet(ser, quiet_ms=400, max_s=2.0)  # banner + purge
        resp = send_command(ser, "info")
    finally:
        ser.close()

    if resp.strip():
        print(resp.strip())
        return 0
    print("ERROR: no response to 'info'")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="Serial port to use, skips discovery (same as PICO_PORT env var)")
    ap.add_argument("--vid", default=DEFAULT_VID, help=f"USB VID to match (default {DEFAULT_VID})")
    ap.add_argument("--pid", default=DEFAULT_PID, help=f"USB PID to match (default {DEFAULT_PID})")
    ap.add_argument(
        "--check",
        action="store_true",
        help="Discovery only: print the matching port and exit 0/1. No serial traffic.",
    )
    ap.add_argument(
        "--include-bootsel",
        action="store_true",
        help="Also test the 'bootsel' command. Leaves the board in BOOTSEL afterward — "
        "you'll need to run ./flash.sh again to restore the firmware.",
    )
    ap.add_argument(
        "--bootsel-disk",
        action="store_true",
        help="With --include-bootsel, exercise 'bootsel disk' (mask=0) instead of plain "
        "'bootsel', and assert the RPI-RP2 disk DOES show up. Only one of the two "
        "variants can be tested per run — either way the board ends up in BOOTSEL.",
    )
    ap.add_argument(
        "--info",
        action="store_true",
        help="Connect, send 'info', print the raw response and exit 0/1. "
        "No pass/fail checks — meant for scripted measurement (see reenum_loop.sh).",
    )
    args = ap.parse_args()

    if args.check:
        port = resolve_port(args)
        if port:
            print(f"FOUND {port}")
            return 0
        print("NOT FOUND")
        return 1

    if args.info:
        port = resolve_port(args)
        if not port:
            print(f"No device found matching VID:PID {args.vid}:{args.pid}.")
            return 1
        return run_info(port)

    port = resolve_port(args)
    if not port:
        print(f"No device found matching VID:PID {args.vid}:{args.pid}.")
        print("Is the Pico connected and running this firmware (not sitting in BOOTSEL)?")
        print("Set PICO_PORT or pass --port to override discovery.")
        return 1

    print(f"Testing console on {port}...\n")
    checks = run_tests(port, args.include_bootsel, args.bootsel_disk)
    print()
    for c in checks:
        c.report()

    failed = [c for c in checks if not c.ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
