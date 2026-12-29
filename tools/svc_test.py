#!/usr/bin/env python3
"""mncs-service test harness: static checks + MNCS experiment runs.

Usage:
    python3 tools/svc_test.py [--suite static|unit|integration|all]
                              [--backend research|wasm|both]
                              [--mncs-bin PATH] [--lang-lib DIR]

The harness drives the MNCS compiler binary (read-only; the binary is
never built here) over the checked-in corpora in tests/corpora/:

- static: module/use/corpus cross-references, JSON validity, reserved
  identifier traps through the native inventory application.
- unit: one corpus per src/svc module on each selected backend. Every
  case must execute (status ``returned``) and every toolchain-checked
  ``expected`` value must be met (``expectation_met``). The top-level
  PASS verdict is intentionally NOT the gate: current MNCS retains
  ambient machine-intent obligations (CMP301) that hold the verdict at
  UNKNOWN even when every expectation is met (see SVC-P-013). Pure
  corpora must additionally agree byte-for-byte across backends.
- integration: example programs, including effectful steps driven with
  explicit capability grants. Ledger bytes are decoded by an
  independent MNCS framing oracle (not by the MNCS codec under
  test), so malformed output cannot hide behind the implementation.

Exit status is nonzero on any failure. Run artifacts land in
target/svc-test/ (git-ignored).
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src")
TARGET = os.path.join(REPO, "target", "svc-test")

# ---------------------------------------------------------------------------
# Harness context.

class Ctx:
    def __init__(self, args):
        self.failures = []
        self.report_count = 0
        self.passes = 0
        self.selection = [args.suite, args.backend]
        local = os.path.join(REPO, "target", "mncs-gen10-d3a650d")
        self.mncs_bin = (
            args.mncs_bin
            or os.environ.get("MNCS_BIN")
            or (local if os.access(local, os.X_OK) else None)
            or shutil.which("mncs-gen10")
            or os.path.join(REPO, "..", "mncs-language", "target", "debug", "mncs")
        )
        self.lang_lib = (
            args.lang_lib
            or os.environ.get("MNCS_LIBRARY_PATH", "").split(":")[-1]
            or os.path.join(REPO, "..", "mncs-stdlib", "library")
        )
        self.env = dict(os.environ)
        self.env["MNCS_LIBRARY_PATH"] = SRC + ":" + self.lang_lib
        os.makedirs(TARGET, exist_ok=True)
        # The compiler binary belongs to another repository and may be
        # rebuilt at any time (this exact failure was observed
        # mid-run). Record its identity and refuse to mix binaries
        # within one suite invocation.
        self.bin_stat = self._bin_stat()
        if self.bin_stat is None:
            print(f"WARNING: cannot stat MNCS binary at {self.mncs_bin}")

    @staticmethod
    def _bin_stat_static(path):
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _bin_stat(self):
        return self._bin_stat_static(self.mncs_bin)

    def check_binary_stable(self):
        now = self._bin_stat()
        if self.bin_stat is not None and now != self.bin_stat:
            return False
        return True

    def check(self, name, cond, detail=""):
        if cond:
            self.passes += 1
            print(f"  ok   {name}")
        else:
            self.failures.append(name)
            print(f"  FAIL {name} {detail}")

    def run_experiment(self, source, corpus, grants=()):
        if not self.check_binary_stable():
            return None, "MNCS binary rebuilt mid-run; aborting to avoid mixing compilers"
        out_dir = os.path.join(TARGET, "reports", str(self.report_count))
        os.makedirs(out_dir, exist_ok=True)
        # Compilation diagnostics can exit without writing a result. Never
        # let the reader reuse a prior report in this schedule slot.
        for filename in ("result.json", "compiler-study.json", "definition.json"):
            try:
                os.unlink(os.path.join(out_dir, filename))
            except FileNotFoundError:
                pass
        cmd = [self.mncs_bin, "experiment", "run", source,
               "--backend", self.backend, "--corpus", corpus,
               "--output-dir", out_dir, *grants]
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              text=True, env=self.env, cwd=REPO, timeout=600, check=False)
        if proc.returncode:
            return None, f"exit={proc.returncode} stderr={proc.stderr[:300]}"
        self.report_count += 1
        return True, ""

    def verify_runs(self):
        if not self.check_binary_stable():
            self.check("compiler unchanged before verification", False)
            return
        collected = subprocess.run(
            [self.mncs_bin, "run-app", "applications/collect.json",
             "--grant-structured", "records", "--grant-fs", "reports=target/svc-test/reports",
             "--step-budget", "128000000", "--", *self.selection, "target/svc-test/results.json"],
            cwd=REPO, capture_output=True, text=True, timeout=600, check=False)
        if collected.returncode:
            self.check("native report collection", False, collected.stderr[-1000:])
            return
        proc = subprocess.run(
            [self.mncs_bin, "run-app", "applications/results.json",
             "--grant-structured", "records", "--step-budget", "60000000",
             "--", "target/svc-test/results.json", *self.selection],
            cwd=REPO, capture_output=True, text=True, timeout=600, check=False)
        self.check(f"native verification of {self.report_count} experiment reports",
                   proc.returncode == 0, proc.stderr[-1000:])


# ---------------------------------------------------------------------------
# Static suite.

def static_suite(ctx):
    print("== static ==")
    proc = subprocess.run(
        [ctx.mncs_bin, "run-app", "applications/inventory.json",
         "--grant-structured", "records", "--grant-fs", "library=src/svc",
         "--grant-fs", "examples=examples", "--grant-fs", "probes=tests/probes",
         "--grant-fs", "corpora=tests/corpora", "--step-budget", "120000000"],
        cwd=REPO, capture_output=True, text=True, timeout=600, check=False)
    ctx.check("native source and corpus inventory", proc.returncode == 0,
              proc.stderr[-1000:])


# ---------------------------------------------------------------------------
# Native schedule and granted experiment transport.

def run_schedule(ctx):
    output = "target/svc-test/plan.json"
    proc = subprocess.run(
        [ctx.mncs_bin, "run-app", "applications/plan.json",
         "--grant-structured", "records", "--step-budget", "60000000",
         "--", *ctx.selection, output],
        cwd=REPO, capture_output=True, text=True, timeout=600, check=False)
    if proc.returncode:
        ctx.check("native experiment plan", False, proc.stderr[-1000:])
        return
    with open(os.path.join(REPO, output)) as fh:
        plan = json.load(fh)
    for step in plan["steps"]:
        task = step["task"]
        ctx.backend = step["backend"]
        tag, mode, channel = task["tag"], task["mode"], task["channel"]
        if any("/" in item or "\\" in item or ":" in item or item in (".", "..")
               for item in (tag, channel, step["label"])):
            raise ValueError("invalid experiment output name")
        ledger = os.path.join(TARGET, channel + ".bin")
        grants = []
        if mode == "pure":
            tag += "-" + step["label"]
        elif mode == "read":
            grants = ["--grant-read", f"sample={ledger}"]
        elif mode == "echo":
            request = os.path.join(TARGET, channel + "-request.bin")
            with open(request, "wb") as fh:
                fh.write(bytes.fromhex(task["input_hex"]))
            open(ledger, "wb").close()
            grants = ["--grant-read", f"req_reader={request}",
                      "--grant-write", f"resp_writer={ledger}"]
        elif mode == "clock":
            raw_ledger = os.path.join(TARGET, channel + "-raw.bin")
            open(raw_ledger, "wb").close()
            grants = ["--grant-time", "ticker", "--grant-write", f"ledger={raw_ledger}"]
            start = time.time_ns() // 1_000_000
        else:
            raise ValueError(f"unsupported grant mode {mode}")
        result, err = ctx.run_experiment(
            os.path.join(REPO, task["source"]), os.path.join(REPO, task["corpus"]),
            grants=grants)
        if result is None:
            ctx.check(tag, False, err)
            return
        if mode == "clock":
            end = time.time_ns() // 1_000_000
            with open(raw_ledger, "rb") as fh:
                raw = fh.read(64)
            with open(ledger, "wb") as fh:
                fh.write(start.to_bytes(8, "big") + end.to_bytes(8, "big") + raw)
    ctx.verify_runs()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", default="all",
                        choices=["static", "unit", "integration", "all"])
    parser.add_argument("--backend", default="both",
                        choices=["research", "wasm", "both"])
    parser.add_argument("--mncs-bin", default=None)
    parser.add_argument("--lang-lib", default=None)
    args = parser.parse_args()
    ctx = Ctx(args)
    # Record exactly which compiler validated this run: the binary is
    # owned by another repository and may be rebuilt at any time.
    try:
        import hashlib
        with open(ctx.mncs_bin, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()[:16]
        mtime = os.path.getmtime(ctx.mncs_bin)
        print(f"mncs binary: {ctx.mncs_bin} sha256:{digest} mtime:{int(mtime)}")
    except OSError as exc:
        print(f"mncs binary identity unavailable: {exc}")
        return 1
    if not os.access(ctx.mncs_bin, os.X_OK):
        print(f"not executable: {ctx.mncs_bin}")
        return 1
    if args.suite in ("static", "all"):
        static_suite(ctx)
    if args.suite != "static":
        run_schedule(ctx)
    print(f"-- {ctx.passes} passed, {len(ctx.failures)} failed --")
    if ctx.failures:
        print("failures:")
        for name in ctx.failures:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
