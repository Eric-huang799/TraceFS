"""Serial edition experiments using temporary Windows AC processor limits.

Run on AC power. --temporary-power-plans explicitly opts into switching the
system's active scheme for each measured interval. The original scheme is
never edited. No firmware, GPU power setting or model file is modified.
"""

import argparse
import ctypes as ct
import json
import os
import re
import runpy
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median

import psutil

# (max processor state %, count of allowed logical processors). CPU policy
# values are not wattages. All cores are available in the baseline.
PROFILES = {
    "Lydian": (100, 24),
    "Ionian": (80, 12),
    "Dorian": (65, 8),
    "Locrian": (45, 4),
}
ORDERS = [
    ("Lydian", "Ionian", "Dorian", "Locrian"),
    ("Locrian", "Dorian", "Ionian", "Lydian"),
    ("Dorian", "Lydian", "Locrian", "Ionian"),
]
POWERCFG = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/powercfg.exe"
SETTINGS = ("PROCTHROTTLEMAX", "PROCTHROTTLEMAX1")
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def cfg(*args):
    cmd = [str(POWERCFG), *map(str, args)]
    proc = subprocess.run(
        cmd, capture_output=True, creationflags=FLAGS, timeout=15, check=False
    )
    if proc.returncode:
        raise RuntimeError(f"Power operation failed: {args[0]} ({proc.returncode})")
    return proc.stdout.decode("ascii", "ignore")


def active():
    return re.search(
        r"[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}", cfg("/getactivescheme").lower()
    )[0]


def limits(scheme):
    # Each query returns AC and DC indices, in this order, even on non-English Windows.
    result = []
    for setting in SETTINGS:
        nums = re.findall(
            "0x[0-9A-Fa-f]+", cfg("/qh", scheme, "SUB_PROCESSOR", setting)
        )
        if len(nums) < 2:
            raise RuntimeError("Missing AC processor limits")
        result.append(int(nums[-2], 16))
    return result


def plugged():
    battery = psutil.sensors_battery()
    return not battery or battery.power_plugged


def ensure(condition, message):
    if not condition:
        raise RuntimeError(message)


def restore(original, clone):
    # Never switch away from a third scheme selected by the user.
    if active() == clone:
        cfg("/setactive", original)
    ensure(active() != clone, "Could not deactivate test scheme")
    if clone in cfg("/list").lower():
        cfg("/delete", clone)
    ensure(clone not in cfg("/list").lower(), "Temporary power plan remains")


def watchdog(parent, original, clone, pipe):
    # stdin belongs to the parent; EOF also covers a crashed controller.
    if pipe.readline().strip() == b"done":
        return
    listed = cfg("/list").lower().splitlines()
    if (
        str(uuid.UUID(original)) == original
        and str(uuid.UUID(clone)) == clone
        and original != clone
        and any(
            clone in row and "tracefs temporary benchmark " in row for row in listed
        )
        and not psutil.pid_exists(parent)
    ):
        restore(original, clone)


@contextmanager
def temporary(original, maximum, *, activate=True):
    ensure(
        plugged() and active() == original,
        "Connect AC and keep the starting plan active",
    )
    before = limits(original)
    if maximum == 100:
        yield before
        ensure(
            active() == original and plugged(), "Power state changed during baseline"
        )
        return
    ensure(min(before) >= maximum, "A test must not raise the original limits")
    clone = str(uuid.uuid4())
    ensure(clone not in cfg("/list").lower(), "Scheme already exists")
    guard = subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-m",
            "benchmarks.edition_limits",
            "--watch",
            str(os.getpid()),
            original,
            clone,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        creationflags=FLAGS,
    )
    try:
        cfg("/duplicatescheme", original, clone)
        cfg("/changename", clone, f"TraceFS temporary benchmark {maximum}%")
        for setting in SETTINGS:
            cfg("/setacvalueindex", clone, "SUB_PROCESSOR", setting, maximum)
        expected = [maximum] * len(SETTINGS)
        ensure(limits(clone) == expected, "Inactive plan readback failed")
        if activate:
            ensure(
                active() == original and plugged(), "Power state changed during setup"
            )
            ensure(guard.poll() is None, "Recovery helper failed")
            cfg("/setactive", clone)
            time.sleep(1.5)
            ensure(
                active() == clone and limits(clone) == expected,
                "Power plan not applied",
            )
        yield expected
        if activate:
            ensure(
                active() == clone and plugged() and limits(clone) == expected,
                "Power plan changed during trial",
            )
    finally:
        try:
            restore(original, clone)
        finally:
            guard.communicate(b"done\n", timeout=15)
        ensure(
            active() == original and limits(original) == before, "Starting plan changed"
        )


def cpu_ids(count):
    """Spread the cap among efficiency classes in the same ratio as the host."""
    kernel = ct.windll.kernel32
    size = ct.c_ulong()
    kernel.GetSystemCpuSetInformation(None, 0, ct.byref(size), None, 0)
    buffer = ct.create_string_buffer(size.value)
    ensure(
        kernel.GetSystemCpuSetInformation(buffer, size, ct.byref(size), None, 0),
        "CPU sets unavailable",
    )
    groups = {}
    data = buffer.raw
    allowed = psutil.Process().cpu_affinity()
    start = 0
    while start < len(data):
        length = int.from_bytes(data[start : start + 4], "little")
        ensure(length >= 20, "Invalid CPU information")
        if (
            not int.from_bytes(data[start + 4 : start + 8], "little")
            and data[start + 12 : start + 14] == b"\0\0"
        ):
            index, efficiency = data[start + 14], data[start + 18]
            if index in allowed:
                groups.setdefault(efficiency, []).append(index)
        start += length
    if count >= len(allowed):
        return allowed
    picked = []
    for group in groups.values():
        picked += group[: round(count * len(group) / len(allowed))]
    return sorted((picked + [i for i in allowed if i not in picked])[:count])


def sample_child(tier, workload, dest, *, native):
    ids = psutil.Process().cpu_affinity() if native else cpu_ids(PROFILES[tier][1])
    task = psutil.Process()
    if not native:
        task.cpu_affinity(ids)
    ensure(sorted(task.cpu_affinity()) == sorted(ids), "Affinity not applied")
    (dest / "affinity.json").write_text(json.dumps(ids), encoding="utf8")
    module = (
        "benchmarks.edition_core" if workload == "core" else "benchmarks.edition_visual"
    )
    sys.argv = [module, "--tier", tier, "--out", str(dest)]
    if workload == "stress":
        sys.argv += ["--images", "1024"]
    runpy.run_module(module, run_name="__main__")


class Meter:
    """Process tree RSS can double-count shared pages. GPU counters cover the whole board."""

    def __init__(self):
        import win32pdh as pdh

        self.pdh = pdh
        self.query = pdh.OpenQuery()
        self.speed = pdh.AddEnglishCounter(
            self.query, r"\Processor Information(_Total)\% Processor Performance"
        )
        pdh.CollectQueryData(self.query)
        self.lib = ct.WinDLL(str(POWERCFG.parent / "nvml.dll"))
        self.card = ct.c_void_p()
        ensure(self.lib.nvmlInit_v2() == 0, "NVML init failed")
        ensure(
            self.lib.nvmlDeviceGetHandleByIndex_v2(0, ct.byref(self.card)) == 0,
            "GPU 0 unavailable",
        )

    def gpu(self):
        watts, mem = ct.c_uint(), (ct.c_ulonglong * 3)()
        ensure(
            self.lib.nvmlDeviceGetPowerUsage(self.card, ct.byref(watts)) == 0,
            "No board power reading",
        )
        ensure(
            self.lib.nvmlDeviceGetMemoryInfo(self.card, ct.byref(mem)) == 0,
            "No GPU memory reading",
        )
        return watts.value / 1000, round(mem[2] / 2**20, 1)

    def read(self, pid):
        try:
            process = psutil.Process(pid)
            group = [process, *process.children(recursive=True)]
        except psutil.Error:
            return None
        rss = 0
        for p in group:
            try:
                rss += p.memory_info().rss
            except psutil.Error:
                pass
        self.pdh.CollectQueryData(self.query)
        perf = self.pdh.GetFormattedCounterValue(
            self.speed, self.pdh.PDH_FMT_DOUBLE | 0x8000
        )[1]
        watts, vram = self.gpu()
        return [round(rss / 2**20, 2), watts, vram, round(perf, 2)]

    def close(self):
        self.lib.nvmlShutdown()
        self.pdh.CloseQuery(self.query)


def measured(dest, tier, workload, envelope, limits_ac):
    dest.mkdir(parents=True, exist_ok=False)
    meter = Meter()
    samples = []
    start = datetime.now(UTC).isoformat()
    try:
        base_w, base_vram = meter.gpu()
        t0 = time.perf_counter()
        cmd = [
            sys.executable,
            "-B",
            "-m",
            "benchmarks.edition_limits",
            "--child",
            tier,
            workload,
            str(dest),
        ]
        if envelope == "native":
            cmd.append("--native")
        with (dest / "process.log").open("wb") as output:
            proc = subprocess.Popen(
                cmd, stdout=output, stderr=subprocess.STDOUT, creationflags=FLAGS
            )
            try:
                while proc.poll() is None:
                    time.sleep(0.2)
                    row = meter.read(proc.pid)
                    if row is not None:
                        samples.append([round(time.perf_counter() - t0, 3), *row])
                    if time.perf_counter() - t0 > 900:
                        raise TimeoutError("Test session ran for more than 15 minutes")
            finally:
                if proc.poll() is None:
                    try:
                        children = psutil.Process(proc.pid).children(recursive=True)
                    except psutil.Error:
                        children = []
                    for p in children:
                        try:
                            p.terminate()
                        except psutil.Error:
                            pass
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait(timeout=15)
        elapsed = time.perf_counter() - t0
    finally:
        meter.close()
    ensure(
        proc.returncode == 0, f"{tier} {workload} failed. Check the local process.log."
    )
    ensure(samples, "No valid meter samples")
    columns = (
        "seconds",
        "tree_rss_mib",
        "board_w",
        "board_used_mib",
        "system_processor_performance_pct",
    )
    summary = {
        "tier": tier,
        "workload": workload,
        "envelope": envelope,
        "started": start,
        "wall_s": round(elapsed, 3),
        "processor_max_ac_pct": limits_ac,
        "affinity": json.loads((dest / "affinity.json").read_text("utf8")),
        "gpu_initial_w": base_w,
        "gpu_initial_used_mib": base_vram,
        "samples": len(samples),
    }
    for key, values in zip(columns[1:], list(zip(*samples))[1:]):
        summary[key] = {
            "peak": max(values),
            "mean": round(mean(values), 3),
            "median": round(median(values), 3),
        }
    (dest / "meters.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    with (dest / "samples.csv").open("x", encoding="ascii") as stream:
        print(*columns, sep=",", file=stream)
        for sample in samples:
            print(*sample, sep=",", file=stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", nargs=3, help=argparse.SUPPRESS)
    parser.add_argument("--child", nargs=3, help=argparse.SUPPRESS)
    parser.add_argument(
        "--temporary-power-plans",
        action="store_true",
        help="Opt into temporary Windows power plan switching while on AC",
    )
    parser.add_argument(
        "--native", action="store_true", help="No power or affinity changes"
    )
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="Only check inactive plan setup and cleanup",
    )
    parser.add_argument("--tier", choices=PROFILES)
    parser.add_argument("--workload", choices=("core", "visual", "stress"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.watch:
        pid, original, clone = args.watch
        return watchdog(int(pid), original, clone, sys.stdin.buffer)
    if args.child:
        tier, workload, dest = args.child
        return sample_child(tier, workload, Path(dest), native=args.native)
    if args.native == args.temporary_power_plans:
        parser.error("Specify --native or --temporary-power-plans")
    original = active()
    if args.preflight:
        ensure(args.temporary_power_plans, "Preflight requires --temporary-power-plans")
        with temporary(original, 65, activate=False) as configured:
            print("Inactive plan", configured)
        print("Restored", limits(original))
        print("Processor assignments", {t: cpu_ids(v[1]) for t, v in PROFILES.items()})
        return
    if not args.out or not args.workload:
        parser.error("--out and --workload are required")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    mode = "native" if args.native else "limited"
    if args.workload == "stress":
        ensure(args.tier in (None, "Lydian"), "Stress uses Lydian")
        orders = [("Lydian",)]
    elif args.tier:
        orders = [(args.tier,)]
    elif args.workload == "core":
        orders = ORDERS
    else:
        orders = [ORDERS[0]]
    failed = []
    for i, order in enumerate(orders, 1):
        for tier in order:
            dest = out / f"{args.workload}-{i}-{tier}"
            ensure(not dest.exists(), "Use a fresh output directory")
            print(datetime.now(UTC).isoformat(), dest.name, mode, flush=True)
            with temporary(
                original, 100 if args.native else PROFILES[tier][0]
            ) as actual:
                try:
                    measured(dest, tier, args.workload, mode, actual)
                except (RuntimeError, TimeoutError) as exc:
                    print(exc, flush=True)
                    failed.append(dest.name)
            print("Original plan active", active() == original, flush=True)
    if failed:
        raise RuntimeError(f"Failed cases: {failed}")


if __name__ == "__main__":
    main()
