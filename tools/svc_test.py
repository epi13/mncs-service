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
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "src")
CORPORA = os.path.join(REPO, "tests", "corpora")
TARGET = os.path.join(REPO, "target", "svc-test")

BACKENDS = {
    "research": "mncs-research-bytecode",
    "wasm": "mncs-portable-wasm-mvp",
}

# ---------------------------------------------------------------------------
# Harness context.

class Ctx:
    def __init__(self, args):
        self.failures = []
        self.runs = []
        self.passes = 0
        backend_sel = args.backend
        names = ["research", "wasm"] if backend_sel == "both" else [backend_sel]
        self.backends = [(n, BACKENDS[n]) for n in names]
        self.mncs_bin = (
            args.mncs_bin
            or os.environ.get("MNCS_BIN")
            or os.path.join(REPO, "..", "mncs-language", "target", "debug", "mncs")
        )
        self.lang_lib = (
            args.lang_lib
            or os.environ.get("MNCS_LIBRARY_PATH", "").split(":")[-1]
            or os.path.join(REPO, "..", "mncs-language", "library")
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

    def run_experiment(self, source, corpus, tag, grants=()):
        if not self.check_binary_stable():
            return None, "MNCS binary rebuilt mid-run; aborting to avoid mixing compilers"
        out_path = os.path.join(TARGET, tag + ".json")
        out_dir = os.path.join(TARGET, tag + ".d")
        os.makedirs(out_dir, exist_ok=True)
        cmd = [self.mncs_bin, "experiment", "run", source,
               "--backend", self.backend, "--corpus", corpus,
               "--output-dir", out_dir, *grants]
        # The binary couples its exit code to the verdict (nonzero on
        # FAIL), so stdout is parsed regardless of return code; only
        # unparseable output is a harness-level failure.
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              env=self.env, cwd=REPO, timeout=600)
        if not proc.stdout.strip():
            return None, f"exit={proc.returncode} stderr={proc.stderr[:300]}"
        try:
            result = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            return None, f"unparseable stdout: {exc} exit={proc.returncode}"
        with open(out_path, "w") as fh:
            json.dump(result, fh, indent=1)
        # Keep compiler diagnostics in the full report. Forward only the
        # observed backend and cases to the bounded native verifier.
        self.runs.append({
            "corpus": os.path.relpath(corpus, REPO).replace(os.sep, "/"),
            "requested": self.backend,
            "backend": result.get("backend"),
            "cases": result.get("cases"),
        })
        return result, ""

    def verify_runs(self):
        if not self.check_binary_stable():
            self.check("compiler unchanged before verification", False)
            return
        batch = os.path.join(TARGET, "results.json")
        with open(batch, "w") as fh:
            json.dump({"schema_version": "mncs-service.results/1", "runs": self.runs}, fh)
        proc = subprocess.run(
            [self.mncs_bin, "run-app", "applications/results.json",
             "--grant-structured", "records", "--step-budget", "60000000",
             "--", "target/svc-test/results.json"],
            cwd=REPO, capture_output=True, text=True, timeout=600, check=False)
        self.check(f"native verification of {len(self.runs)} experiment reports",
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
# Unit suite.

UNIT = ["lifecycle", "errors", "retry", "time", "queue", "worker",
        "framing", "config", "observe", "contract", "shutdown", "service",
        "store_index_protocol"]

def unit_suite(ctx):
    print("== unit ==")
    # (source-file, corpus-stem) pairs: library modules plus the
    # backend-differential probe (tests/probes/).
    targets = [(os.path.join(SRC, "svc", mod + ".mncs"), mod) for mod in UNIT]
    targets.append((os.path.join(REPO, "tests", "probes", "wasm_match_records.mncs"),
                    "probe_wasm_match_records"))
    targets.append((os.path.join(REPO, "tests", "probes", "ledger.mncs"), "probe_ledger"))
    for name, backend in ctx.backends:
        ctx.backend = backend
        print(f"-- backend {name} --")
        for source, stem in targets:
            corpus = os.path.join(CORPORA, stem + ".json")
            result, err = ctx.run_experiment(source, corpus, f"unit-{stem}-{name}")
            if result is None:
                ctx.check(f"unit {stem}@{name} runs", False, err)


# ---------------------------------------------------------------------------
# Integration suite.

PURE_EXAMPLES = (
    "minimal_service", "worker_service", "backpressure_demo",
    "graceful_shutdown", "retry_client", "contract_demo",
)


def example_corpus(name):
    return os.path.join(CORPORA, f"ex_{name}.json")


def check_ledger(ctx, name, path):
    stem = f"ledger_{name}"
    result, err = ctx.run_experiment(
        os.path.join(REPO, "tests", "probes", "ledger.mncs"),
        os.path.join(CORPORA, stem + ".json"), stem,
        grants=["--grant-read", f"sample={path}"])
    if result is None:
        ctx.check(f"{stem} runs", False, err)


def integration_suite(ctx):
    print("== integration ==")
    # Pure examples behave like unit corpora (plus cross-backend check).
    for ex in PURE_EXAMPLES:
        corpus = example_corpus(ex)
        source = os.path.join(REPO, "examples", ex + ".mncs")
        for name, backend in ctx.backends:
            ctx.backend = backend
            result, err = ctx.run_experiment(source, corpus, f"ex-{ex}-{name}")
            if result is None:
                ctx.check(f"example {ex}@{name} runs", False, err)
    # Fixed request vectors keep the test independent of the service encoder.
    ctx.backend = BACKENDS["research"]
    echo_source = os.path.join(REPO, "examples", "echo_service.mncs")
    for scenario, corpus, oracle, request in (
        ("ok", "echo", "echo", bytes.fromhex("a5 01 07 03 0a 14 1e ec")),
        ("bad", "echo_bad", "rejected", bytes.fromhex("00 01 07 03 0a 14 1e ec")),
        ("empty", "echo_empty", "silent", b""),
    ):
        rd = os.path.join(TARGET, f"echo-{scenario}-request.bin")
        wr = os.path.join(TARGET, f"echo-{scenario}-ledger.bin")
        with open(rd, "wb") as fh:
            fh.write(request)
        open(wr, "wb").close()
        result, err = ctx.run_experiment(
            echo_source, example_corpus(corpus), f"ex-echo-{scenario}",
            grants=["--grant-read", f"req_reader={rd}", "--grant-write", f"resp_writer={wr}"])
        if result is None:
            ctx.check(f"echo {scenario} runs", False, err)
            continue
        check_ledger(ctx, oracle, wr)

    # Observable service: two framed events stamped by the granted clock.
    obs_corpus = example_corpus("observable")
    obs_source = os.path.join(REPO, "examples", "observable_service.mncs")
    ledger = os.path.join(TARGET, "obs-ledger.bin")
    open(ledger, "wb").close()
    t0 = int(time.time() * 1000)
    result, err = ctx.run_experiment(
        obs_source, obs_corpus, "ex-observable",
        grants=["--grant-time", "ticker", "--grant-write", f"ledger={ledger}"])
    t1 = int(time.time() * 1000)
    if result is None:
        ctx.check("observable runs", False, err)
    else:
        sample = os.path.join(TARGET, "observable-sample.bin")
        with open(sample, "wb") as out, open(ledger, "rb") as source:
            out.write(t0.to_bytes(8, "big") + t1.to_bytes(8, "big"))
            out.write(source.read(64))
        check_ledger(ctx, "observable", sample)


# ---------------------------------------------------------------------------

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
    if args.suite in ("unit", "all"):
        unit_suite(ctx)
    if args.suite in ("integration", "all"):
        integration_suite(ctx)
    if args.suite != "static":
        ctx.verify_runs()
    print(f"-- {ctx.passes} passed, {len(ctx.failures)} failed --")
    if ctx.failures:
        print("failures:")
        for name in ctx.failures:
            print(f"  - {name}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
