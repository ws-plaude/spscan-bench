#!/usr/bin/env python3
"""Speedup of each change of the secp256k1 SP-scan fork, measured through bwk-sp.

--setup checks the pinned bwk, its path dependencies and the fork out in work/, and
applies patches/bwk.patch, which lets bwk link any revision of the fork. --build exports
each step of the fork to work/steps/<step>/ and builds the bench against it. --case
interleaves the steps round after round, so that clock and background load drift hits all
of them alike.

Usage: run.py --setup, run.py --build, then run.py --case <default|labels|threads> [--rounds N] [--cpu N]
or run.py --case spdk --url <oracle> [--start H] [--end H] [--cpus LIST] [--rounds N]
"""

import argparse
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WORK = ROOT / "work"
SECP = WORK / "secp256k1_spscan"
OUT = WORK / "steps"
E2E = WORK / "e2e"
MAIN_IMPL = "src/modules/silentpayments/main_impl.h"

# 66374a2 only adds the vartime multiplication, 0f20447 is its first caller: undoing that
# call gives the step before it.
CONST_TIME = (
    "    if (!secp256k1_silentpayments_create_shared_secret_vartime(ctx, shared_secret33, &rsk_scalar, &combined_tweak_ge)) {",
    "    secp256k1_silentpayments_create_shared_secret(shared_secret33, &combined_tweak_ge, &rsk_scalar);\n    if (0) {",
)
# ba91606 brings both the cross-tweak inversions and the lockstep ECDH: undoing the
# lockstep call leaves the inversions alone.
NO_LOCKSTEP = (
    "            secp256k1_silentpayments_ecdh_lockstep(&ss_j[t], &ss_j[t], &rsk_scalar, lanes);",
    """            {
                size_t l;
                secp256k1_scalar zero;
                secp256k1_scalar_set_int(&zero, 0);
                for (l = 0; l < lanes; l++) {
                    secp256k1_gej a = ss_j[t + l];
                    secp256k1_ecmult(&ss_j[t + l], &a, &rsk_scalar, &zero);
                }
            }""",
)

# (directory in work/, source, revision). The bwk revisions are local, not pushed yet.
SOURCES = os.environ.get("SPSCAN_SOURCES", str(ROOT.parent))
CHECKOUTS = [
    ("bwk", f"{SOURCES}/bwk", "36cdbcb7"),
    ("rust-miniscript", f"{SOURCES}/rust-miniscript", "2651c8ed"),
    ("bip377-shrincs", f"{SOURCES}/bip377-shrincs", "9c169fe0"),
    ("secp256k1_spscan", "https://github.com/pythcoiner/secp256k1_spscan.git", "ba91606"),
]

# (name, fork revision, source patch, has the batch entry point)
STEPS = [
    ("1-spend-points", "0f20447", CONST_TIME, False),
    ("2-vartime", "0f20447", None, False),
    ("3-reuse-t0", "381297f", None, False),
    ("4-cand-inversion", "b5f76e2", None, False),
    ("5-batch-entry", "426c5e0", None, True),
    ("6-tweak-inversions", "ba91606", NO_LOCKSTEP, True),
    ("7-lockstep", "ba91606", None, True),
]


def setup():
    for name, source, rev in CHECKOUTS:
        path = WORK / name
        if not path.exists():
            subprocess.run(["git", "clone", "-q", "--no-checkout", source, path], check=True)
        subprocess.run(["git", "-C", path, "checkout", "-q", "-f", rev], check=True)
    patch = ROOT / "patches/bwk.patch"
    subprocess.run(["git", "-C", WORK / "bwk", "apply", patch], check=True)


def build(name, rev, patch, has_batch):
    src = OUT / name
    shutil.rmtree(src, ignore_errors=True)
    src.mkdir(parents=True)
    tar = subprocess.run(
        ["git", "-C", SECP, "archive", rev, "include", "src"], check=True, capture_output=True
    ).stdout
    tarfile.open(fileobj=io.BytesIO(tar)).extractall(src, filter="data")
    if patch:
        path = src / MAIN_IMPL
        text = path.read_text()
        assert text.count(patch[0]) == 1, f"{name}: patch does not apply"
        path.write_text(text.replace(*patch))
    env = dict(os.environ, SPSCAN_SECP_DIR=str(src))
    env.pop("SPSCAN_NO_BATCH", None)
    if not has_batch:
        env["SPSCAN_NO_BATCH"] = "1"
    subprocess.run(
        ["cargo", "build", "--release", "-q", "--locked"],
        check=True,
        cwd=ROOT,
        env=env,
    )
    shutil.copy2(ROOT / "target/release/spscan-bench", OUT / f"{name}.bin")


def build_spdk():
    """The two scan benches of bwk: its own and the upstream cygnet3/spdk one."""
    env = dict(os.environ, SPSCAN_SECP_DIR=str(OUT / STEPS[-1][0]), CARGO_TARGET_DIR=str(E2E))
    env.pop("SPSCAN_NO_BATCH", None)
    subprocess.run(
        ["cargo", "build", "--release", "-q", "-p", "bwk-sp"]
        + ["--features", "instrumentation,bench-spdk"]
        + ["--bin", "sp_sync_bench", "--bin", "spdk_sync_bench"],
        check=True,
        cwd=WORK / "bwk",
        env=env,
    )


def scan(name, url, start, end, cpus):
    """One full scan against the oracle: wall time as the bench reports it, CPU time and
    peak memory of the process."""
    cmd = [str(E2E / "release" / name), "--url", url, "--start", str(start), "--end", str(end)]
    if cpus:
        cmd = ["taskset", "-c", cpus] + cmd
    with tempfile.TemporaryFile("w+") as out:
        # The bench saves a file in its working directory.
        process = subprocess.Popen(cmd, cwd=E2E, stdout=out)
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0)
        text = out.read()
    assert process.returncode == 0, f"{name} failed: {text}"

    def field(label):
        found = re.search(rf"^ +{label}: +([0-9.]+)", text, re.M)
        return float(found.group(1)) if found else None

    assert field("blocks scanned") == end - start + 1, f"{name}: partial scan"
    phases = dict(re.findall(r"^ +(receive|spend) +([0-9.]+) s", text, re.M))
    return {
        "wall": field("elapsed"),
        "cpu": usage.ru_utime + usage.ru_stime,
        "rss_mb": usage.ru_maxrss / 1024,
        "tweaks": field("total tweaks"),
        "phases": {name: float(secs) for name, secs in phases.items()},
    }


def compare_spdk(url, start, end, cpus, rounds):
    names = ["spdk_sync_bench", "sp_sync_bench"]
    # Not kept: fills the caches of the oracle for the range.
    scan(names[0], url, start, end, cpus)
    results = {name: [] for name in names}
    for i in range(rounds):
        for name in names if i % 2 == 0 else names[::-1]:
            results[name].append(scan(name, url, start, end, cpus))

    spdk, bwk = (results[name] for name in names)
    print(f"\n### full scan, blocks {start} to {end}, CPUs {cpus or "all"}, {rounds} rounds\n")
    print("| | spdk | bwk-sp | spdk / bwk-sp (min..max) |")
    print("|---|---|---|---|")
    for label, key in [("wall, s", "wall"), ("CPU, s", "cpu"), ("peak memory, MB", "rss_mb")]:
        ratios = [a[key] / b[key] for a, b in zip(spdk, bwk)]
        medians = [statistics.median(run[key] for run in runs) for runs in (spdk, bwk)]
        print(
            f"| {label} | {medians[0]:.1f} | {medians[1]:.1f} |"
            f" {statistics.median(ratios):.2f}x ({min(ratios):.2f}..{max(ratios):.2f}) |"
        )
    for phase in ("receive", "spend"):
        secs = [run["phases"][phase] for run in bwk]
        print(f"bwk-sp {phase}: {statistics.median(secs):.2f} s ({min(secs):.2f}..{max(secs):.2f})")
    return {"start": start, "end": end, "cpus": cpus or "all", **results}


def sample_blocks(stride):
    """One block in `stride`, taken in size order to keep the size distribution."""
    sizes = sorted(map(int, (ROOT / "block_tweaks.txt").read_text().split()))
    path = OUT / f"blocks-{stride}.txt"
    path.write_text("".join(f"{size}\n" for size in sizes[stride // 2 :: stride]))
    return path


def run(step, mode, labels, threads, blocks, cpu):
    cmd = [str(OUT / f"{step}.bin"), mode, str(labels), str(threads), "1", str(blocks)]
    if threads == 1:
        cmd = ["taskset", "-c", str(cpu)] + cmd
    ns, digest = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.split()
    return float(ns), digest


def measure(cases, labels, threads, blocks, rounds, cpu):
    """Runs every (step, mode) case once per round, so a round sees one machine state."""
    results = {case: [] for case in cases}
    digests = set()
    for i in range(rounds):
        for step, mode in cases if i % 2 == 0 else cases[::-1]:
            ns, digest = run(step, mode, labels, threads, blocks, cpu)
            results[(step, mode)].append(ns)
            digests.add(digest)
    assert len(digests) == 1, f"the steps disagree on the candidates: {digests}"
    return results


def report(title, cases, results):
    """Median of the ratios taken within each round, with their quartiles."""
    print(f"\n### {title}\n")
    print("| step | ns/tweak | vs previous (quartiles) | vs mainline |")
    print("|---|---|---|---|")
    first = previous = results[cases[0]]
    for case in cases:
        cur = results[case]
        step = [p / c for p, c in zip(previous, cur)]
        low, _, high = statistics.quantiles(step, n=4)
        total = statistics.median(f / c for f, c in zip(first, cur))
        name = "0-mainline" if case[1] == "mainline" else case[0]
        print(
            f"| {name} | {statistics.median(cur):.0f} | {statistics.median(step):.3f}x"
            f" ({low:.3f}..{high:.3f}) | {total:.2f}x |"
        )
        previous = cur


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, help="default: about a minute per case")
    parser.add_argument("--cpu", type=int, default=6, help="core of the single thread runs")
    parser.add_argument("--setup", action="store_true", help="check the sources out in work/")
    parser.add_argument("--build", action="store_true", help="build the steps, measure nothing")
    parser.add_argument("--case", choices=["default", "labels", "threads", "spdk"], default="default")
    parser.add_argument("--url", help="mainnet Blindbit oracle, for the spdk case")
    parser.add_argument("--start", type=int, default=940000, help="for the spdk case")
    parser.add_argument("--end", type=int, default=944999, help="for the spdk case")
    parser.add_argument("--cpus", help="CPU list of the spdk case, all by default")
    args = parser.parse_args()

    rounds = args.rounds or {"default": 15, "labels": 7, "threads": 8, "spdk": 5}[args.case]

    if args.setup:
        setup()
        return
    if args.build:
        for step in STEPS:
            build(*step)
        build_spdk()
        return

    results_dir = ROOT / "results"
    results_dir.mkdir(exist_ok=True)
    if args.case == "spdk":
        if not args.url:
            parser.error("--case spdk needs --url")
        results = compare_spdk(args.url, args.start, args.end, args.cpus, rounds)
        name = f"spdk-cpus-{args.cpus}.json" if args.cpus else "spdk.json"
        (results_dir / name).write_text(json.dumps(results, indent=1) + "\n")
        return

    names = [step[0] for step in STEPS]
    mainline = [(names[-1], "mainline")]
    kernel = mainline + [(name, "batch") for name in names]
    # What bwk-sp can call at each step: one FFI call per tweak until the batch entry exists.
    path = mainline + [(n, "batch" if has else "per-call") for n, _, _, has in STEPS]

    if args.case == "default":
        cases = list(dict.fromkeys(kernel + path))
        results = measure(cases, 0, 1, sample_blocks(16), rounds, args.cpu)
        report("kernel, 2 spend points, 1 thread", kernel, results)
        report("bwk-sp path, 2 spend points, 1 thread", path, results)
    elif args.case == "labels":
        results = measure(kernel, 9, 1, sample_blocks(16), rounds, args.cpu)
        report("kernel, 11 spend points, 1 thread", kernel, results)
    else:
        threads = os.cpu_count()
        results = measure(path, 0, threads, sample_blocks(1), rounds, args.cpu)
        report(f"bwk-sp path, 2 spend points, {threads} threads", path, results)
    raw = {f"{step} {mode}": ns for (step, mode), ns in results.items()}
    (results_dir / f"{args.case}.json").write_text(json.dumps(raw, indent=1) + "\n")


if __name__ == "__main__":
    main()
