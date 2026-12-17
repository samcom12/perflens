# Issues and Fixes

## 1. Project crawler included experiment copies

- **Observed:** Discovery found eight files. Four were copies under `validation/` and `perflens_records/`.
- **Root cause:** The crawler skipped build and patch directories but not verification directories.
- **Fix:** Added `perflens_records` and `validation` to `ProjectCrawler._SKIP_DIRS`.
- **Files:** `perflens/project/crawler.py`, `tests/unit/project/test_project.py`.
- **Evidence:** Focused crawler tests: 11 passed, 1 skipped. Fresh discovery: 4 sources and 2 headers.

## 2. VTune source-attribution missed unique application symbols

- **Observed:** Live VTune export reported `[Unknown]` source paths, while application hotspots had exact
  function symbols.
- **Root cause:** The resolver only used source paths and locations; it did not match unique source definitions.
- **Fix:** Added a conservative exact function-definition fallback. Duplicate definitions and external symbols remain unresolved.
- **Files:** `perflens/pipeline/project_pipeline.py`, `tests/unit/project/test_profile_attribution.py`.
- **Evidence:** Attribution tests: 4 passed. Live dry run: 12 hotspots, 1 file attributed, 8 unresolved,
  89.7% coverage.

## 3. Project status counted unchanged candidate files as patched

- **Observed:** `Comm.cpp` was listed as patched even though its generated file was byte-for-byte identical.
- **Root cause:** Status checked file existence, not original/candidate content.
- **Fix:** Status now reports patched only when candidate text differs from original.
- **Files:** `perflens/cli.py`, `tests/unit/test_cli.py`.
- **Evidence:** Status regression tests: 2 passed. Final status: `serial.cpp` 1/4 patched; `Comm.cpp` not patched.
- **Cleanup:** The exact stale unchanged `Comm.cpp` candidate artifact was removed; `SerialSolver/serial.cpp` was preserved.

## 4. Benchmark postprocessing used an unavailable Python API

- **Observed:** Slurm job 711646 completed all measured runs, then failed because `statistics.fmean` was unavailable.
- **Root cause:** The compute node Python implementation was older than the login environment.
- **Fix:** Replaced `statistics.fmean` with `sum(values) / len(values)` in the benchmark script and regenerated
  the summary locally from the preserved CSV.
- **Evidence:** 14 measured runs and both warm-ups recorded. Summary median: baseline 23.145075 s,
  candidate 22.360499 s, speedup 1.035087×.
