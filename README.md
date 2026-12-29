# mncs-service

<!-- MNCS:generated:begin -->
## Project entry

Machine-native application-service infrastructure for MNCS: small composable primitives for building long-running, concurrent, networked services — lifecycle, bounded queues, worker pools, retries, framing, configuration, contracts, observability, and graceful shutdown — written in MNCS language (profiles 0.13 and 0.19) as total bounded functions, plus a host-side driver for what the language cannot yet express.

```bash
python3 -m pytest tests/test_resident_service.py -q
```

Declared capabilities (declarations do not establish execution health):

- `resident-query-service/1` — serving-contract (experimental)

Semantic sources and ownership: `.mncs/projections.json`.
<!-- MNCS:generated:end -->

Machine-native application-service infrastructure for MNCS: small
composable primitives for building long-running, concurrent,
networked services — lifecycle, bounded queues, worker pools,
retries, framing, configuration, contracts, observability, and
graceful shutdown — written in MNCS language (profiles 0.13 and 0.19) as total
bounded functions, plus a host-side driver for what the language
cannot yet express.

## What this is

The foundation for machine-native services: compiler services,
distributed workers, agents, model services, storage/index servers,
daemons, meshes. Every behavior splits into a **decision half**
(MNCS: state machines, admission verdicts, codecs, policies) and a
**driving half** (host: feeds bytes, collects ledgers, stamps time,
sequences steps). The seam is the capability-grant boundary — no
ambient authority crosses it. See `docs/rfcs/0002-runtime-simulator.md`.

## Layout

- `src/svc/` — 12 MNCS library modules (lifecycle, errors, retry,
  time, queue, worker, framing, config, observe, contract, shutdown,
  service), each with executable `candidate_*` test entries.
- `examples/` — 8 runnable programs: minimal, echo (framed
  request/response over granted transport), worker pool,
  backpressure, graceful shutdown, observable (ledger events),
  retry client, contract matrix.
- `tests/corpora/` — execution corpora with toolchain-checked
  `expected` values. The harness reads these files without rewriting
  them. The three echo corpora cover valid, bad-magic and empty input
  separately. MNCS checks the return values for each case and for the
  observable service. The independent ledger checks still run.
- `tools/svc_test.py` — the test harness (static checks, backend
  runs and grant scenarios).
- `tests/probes/ledger.mncs` checks echo, rejection and empty ledgers
  against exact wire bytes. For observable events the driver prefixes
  the ledger with the two big-endian millisecond clock samples taken
  around execution. The probe checks both frames and their timestamps
  with a five-second tolerance. It imports no production codec.
- `docs/` — `ARCHITECTURE.md` (as built), `LANGUAGE_PRESSURES.md`
  (22 ledger entries, SVC-P-001…022), `rfcs/`, `NEXT.md`.

## Prerequisites

- Gen-10 with finite match defaults. The [Service workflow](.github/workflows/gen10.yml)
  builds compiler `d3a650d` over Language `f06513c` and pins Stdlib `6006ca2`.
  A profile 0.19 compiler predating this change rejects the default arms.
- Place `mncs-stdlib` beside this checkout. The harness sets the experiment
  library path to Service sources plus the selected library.
- Python 3.8+ (standard library only for the harness).

Compiler lookup uses `--mncs-bin`, then `MNCS_BIN`, then an executable
`target/mncs-gen10-d3a650d`, then `mncs-gen10` on PATH and finally the
historical sibling debug binary. The harness never builds a compiler.

## Build / run / test

```bash
# everything (static + unit on both backends + integration)
python3 tools/svc_test.py

# Set MNCS_BIN to the same compiler for direct commands.
# Example with a project-local build
export MNCS_BIN="$PWD/target/mncs-gen10-d3a650d"

# Native static checks from the repository root
"$MNCS_BIN" run-app applications/inventory.json \
  --grant-structured records --grant-fs library=src/svc \
  --grant-fs examples=examples --grant-fs probes=tests/probes \
  --grant-fs corpora=tests/corpora --step-budget 120000000

# subsets
python3 tools/svc_test.py --suite static
python3 tools/svc_test.py --suite unit --backend research
python3 tools/svc_test.py --suite integration

# explicit binary / library locations
python3 tools/svc_test.py --mncs-bin /path/to/mncs --lang-lib /path/to/mncs-stdlib/library

# run against a private compiler copy for a stable differential run (the
# suite logs path/sha256/mtime on every invocation)
cp "$MNCS_BIN" target/mncs-pin-local
MNCS_BIN=$PWD/target/mncs-pin-local python3 tools/svc_test.py

# inspect one module directly
MNCS_LIBRARY_PATH=src:../mncs-stdlib/library \
  "$MNCS_BIN" source-study src/svc/queue.mncs --node-id local

# machine-readable contract of a module
MNCS_LIBRARY_PATH=src:../mncs-stdlib/library \
  "$MNCS_BIN" abi src/svc/contract.mncs
```

The inventory application checks module names, local imports, reserved
bindings, corpus targets, unique case IDs and step budgets. It scans
single-line declaration heads in up to 64 source files (32 KiB each,
1024 bytes per line, 128 functions and imports each). Each directory
can have 256 entries and each corpus can have 64 cases. Use the grants
above so the discovered corpus names resolve under `tests/corpora/`.

The native planner expands `tests/suite.json` into an ordered schedule.
Pure tasks run once per selected backend. Echo and clock tasks always run
on research, immediately followed by a probe on the same channel.
The planner rejects duplicate corpus entries and unpaired ledger reads.
To inspect the complete schedule, run this from the repository root.

```bash
"$MNCS_BIN" run-app applications/plan.json \
  --grant-structured records --step-budget 60000000 -- all both plan.json
```

Run artifacts land in `target/svc-test/` (git-ignored): per-run
compiler outputs under `reports/<zero-based plan index>/`, grant files,
ledgers and a compact `results.json` batch. The launcher discards the
duplicate stdout copy of each report. `applications/collect.json` reads
the compiler's indented `result.json` from each slot. It locates the
backend in the 4096 bytes after the combined standalone definition and
compiler-study lengths and the cases in the final 4096 bytes. A missing
file or marker fails collection. These bounds apply to the current
compiler format and Service corpora. See SVC-P-022. The native checker reads the checked-in corpus
for each run. It requires unique case IDs, complete coverage, the
requested backend, returned status, and a met expectation. Every backend
must return the same canonical JSON value as the corpus, even if a
report claims success. A batch holds up to 128 runs with 64 cases per
run and up to 4096 bytes per canonical value. To replay a full run and
check schedule coverage, supply the same suite and backend selections.
Omitting both selectors checks only the reports present in the batch.

```bash
"$MNCS_BIN" run-app applications/results.json \
  --grant-structured records --step-budget 60000000 -- target/svc-test/results.json all both
```

## Defining a service

```mncs
use svc.config; use svc.contract; use svc.service; ...

let cfg: svc.config.Config = svc.config.defaults();
let op: svc.contract.Op = svc.contract.Op { id: 1, input_words: 3, idempotent: true, pure: true, max_ms: 500 };
let c: svc.contract.Contract = svc.contract.contract1(77, op);
let s0: svc.service.Service = svc.service.assemble(cfg, c);
// drive configure -> start -> mark_ready, then admit_request,
// worker dispatch/settle, shutdown sweep. See examples/minimal_service.mncs.
```

## How lifecycle / concurrency / failure / shutdown work

- **Lifecycle:** 9 phases, explicit `Transition{state, accepted}`
  edges; invalid edges reject. `admits` gates work, `is_ready`
  gates traffic, `restart` opens a new epoch.
- **Concurrency:** fixed worker pool (bounded by construction);
  dispatch refusal is backpressure; timeouts reap to FAILED;
  failure policy is data. No threads exist yet — the pool is
  explicit scheduling state stepped by the driver (SVC-P-001).
- **Failure:** typed `{class, code, attempts}` errors, 8 classes with
  retryability; escalation to PERMANENT on policy exhaustion.
- **Shutdown:** 7-step `Drain` machine (signal, close admission,
  notify, drain, deadline, release, receipt) with clean/forced/misuse
  paths tested.
- **Backpressure:** bounded queues with shed policies, pressure
  classes, deadline reaping; saturation is counted, never silent.

## Current status and limits

The unit suite runs 13 modules and three probes on both backends.
Six pure examples also run on both. Framed echo and ledger
observability run on the research backend through real grants with
byte-exact ledgers. The historical SVC-P-021 divergence did not reproduce
on a clean current `mncs-language` build: the ten old pins were retired,
and the differential gate remains active. `tests/probes/` keeps the
self-contained backend canary.
Experimental: everything networked beyond the grant-file transport,
multi-KB frames, jitter, dynamic authority — each recorded as
language pressure with a reproducer. See `docs/NEXT.md` for the
roadmap and `docs/LANGUAGE_PRESSURES.md` for what the language must
improve.

The suite logs the exact compiler binary (path, sha256, mtime) on every
run. Backend agreement is checked against that exact build.
