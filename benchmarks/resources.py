"""Time isolated workspace builds and process startup. Run from the checkout root."""
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import tempfile
import time


def timed(cmd, cwd):
    t = time.perf_counter_ns()
    subprocess.run(cmd, cwd=cwd, check=True, stdout=subprocess.DEVNULL)
    return time.perf_counter_ns()-t


with tempfile.TemporaryDirectory(prefix="bf-build-") as tmp:
    work = Path(tmp)
    files = subprocess.check_output(["git","ls-files","-z","*.blood","package.lock"]).split(b"\0")
    for entry in files:
        if not entry:
            continue
        src = Path(entry.decode())
        if not src.exists():
            continue
        dest = work/src
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(src, dest)
    binary = work/"probe"
    cmd = ["blood", "--db", str(work/"store"), "build", "bf_bench.main", "--release", "-o", str(binary)]
    record = {"clean_ns": timed(cmd, work), "unchanged_ns": timed(cmd, work)}
    plan = work/"benchmarks/plan.blood"
    plan.write_text(plan.read_text()+"\n// incremental build probe\n")
    record["incremental_ns"] = timed(cmd, work)
    record["native_bytes"] = binary.stat().st_size
    record["startup_ns"] = [timed([binary,"help"],work) for _ in range(25)]
    record["startup_median_ns"] = statistics.median(record["startup_ns"])
    Path("build/resources.json").write_text(json.dumps(record,indent=2)+"\n")
