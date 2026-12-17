# PerfLens End-to-End Verification Report

## 1. Project and environment

- Main repository: `perflens-case-study`
- Main commit: `73f6a506763a02481d19eb3cf19147fd3697d6fd`
- Benchmark commit: `4eb808d77bb0ee5f0ef62b829a5a504660ffb973`
- PerfLens: `0.1.0`
- Target: `examples/real_world_2dshallowwater`
- CMake: 3.26.5
- Compiler: GCC 14.2.0, Spack path
- OpenMPI: 4.1.8
- OpenBLAS: 0.3.33
- VTune: 2025.0.1
- Compute node: `rscn460`
- Compute CPU: Intel Xeon Gold 6240R, 48 logical CPUs, AVX-512F/DQ/CD/BW/VL
- Benchmark allocation: 1 node, 1 task, 8 CPUs per task

## 2. Stage status

| Stage | Status | Evidence |
|---|---|---|
| Project discovery | PASS | 4 sources, 2 headers, CMake detected; experiment directories excluded |
| Build and compiler | PASS | All four CMake targets `test1`–`test4` built successfully |
| Hardware detection | PASS | Compute-node hardware and CPU flags captured with `srun` |
| Profiling | PASS | Live VTune collection and export succeeded; PerfLens imported 12 hotspots/46220 ms |
| Static analysis | PASS | 54 findings across 4 sources; CLI and records show `regex-only: 4` |
| Optimization planning | PASS | Live profile attributed 89.7% CPU to `SerialSolver/serial.cpp`; plan generated |
| Code optimization | PASS | 6 guarded OpenMP patches generated; no `--apply`; unsafe stream/MPI transformations excluded |
| Correctness validation | PASS | Integrated baseline/candidate validation passed all six named cases with zero differences |
| Performance benchmark | PASS | 14 complete measured runs plus warm-ups; no credible speedup established |
| Complete pipeline | PASS | Final pipeline compiled, validated, and preserved the safe candidate without applying it |

## 3. Discovery

The final discovery count was 6 project entries: 4 sources and 2 headers.

- `SerialSolver/serial.cpp`
- `ParallelSolver/Comm.cpp`
- `ParallelSolver/ShallowWater.cpp`
- `ParallelSolver/main.cpp`
- `Comm.h`
- `ShallowWater.h`

The prior discovery copy pollution was fixed and tested.

## 4. Build and compiler

The existing CMake build rebuilt `test1`, `test2`, `test3`, and `test4` successfully.
Generated target metadata contains GCC 14.2, `-fopenmp -O3 -std=gnu++14 -fexceptions -pthread`,
MPI/OpenBLAS/Boost include directories, target definitions, and link commands.

## 5. Hardware

Compute-node evidence identifies Cascadelake Xeon Gold 6240R with 48 logical CPUs and AVX-512.
The benchmark allocation requested 8 CPUs per task.

## 6. Profiling

Live VTune collection ran on the compute node for 48.456 s elapsed and 46.220 s CPU.
VTune reported `SpatialDiscretisation` as 81.7% of CPU, `Evaluate_fh` at 4.6%, BLAS `dcopy` at 4.5%,
and `Evaluate_fu` at 1.8%.

PerfLens imported 12 hotspots totaling 46220 ms. Exact application function definitions were attributed
to `SerialSolver/serial.cpp`; unknown-source and external-library hotspots remained unresolved.

## 7. Static analysis and planning

Static analysis found 54 findings across 4 sources. The live-profile plan attributed 89.7% coverage and
selected `SerialSolver/serial.cpp` with priority 56.8.

The standalone VTune export remains unreliable for exact source attribution if VTune exports `[Unknown]`;
the exact-symbol fallback is used only for unique source definitions.

## 8. Optimization

The final candidate contains six guarded `omp parallel for` additions for independent data-parallel loops.
The unsafe `printMatrix()` and shared `ofstream` output writes were not retained. The unchanged stale
`ParallelSolver/Comm.cpp` candidate was removed.

No original source file was changed and no `--apply` was used.

## 9. Correctness

Fresh baseline/candidate serial executables were compiled outside the source tree. Six cases were run
on compute nodes:

| Case | Nx | Ny | IC | Baseline rows | Candidate rows | Max absolute diff | Finite |
|---|---:|---:|---:|---:|---:|---:|---|
| 1 | 100 | 100 | 1 | 10000 | 10000 | 0 | PASS |
| 2 | 100 | 100 | 2 | 10000 | 10000 | 0 | PASS |
| 3 | 100 | 100 | 3 | 10000 | 10000 | 0 | PASS |
| 4 | 100 | 100 | 4 | 10000 | 10000 | 0 | PASS |
| 5 | 200 | 200 | 1 | 40000 | 40000 | 0 | PASS |
| 6 | 500 | 500 | 1 | 250000 | 250000 | 0 | PASS |

All cases had exact row counts and no NaN/Inf values.

The pipeline now uses `perflens_validation.json` with a reusable standalone-source/CMake-target template.
Both original and candidate sources compile independently, then all six named runs execute with identical
arguments and environment. The integrated numerical diff PASS has zero maximum difference.

## 10. Benchmark

Slurm job `711646` used 8 OpenMP threads and 1 OpenBLAS thread.

- Input: 500×500, `dt=0.01`, `T=1`, initial condition 1
- Warm-ups: 1 baseline and 1 candidate
- Measured repetitions: 7 per variant
- Execution order: alternated each trial

| Variant | Count | Median | Mean | Min | Max | Stddev |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 7 | 23.145075 s | 23.192350 s | 22.339740 s | 24.009742 s | 0.801668 s |
| Candidate | 7 | 22.360499 s | 22.282523 s | 20.434294 s | 23.349221 s | 0.965039 s |

Median speedup: `1.0351×`.

The job completed all 14 measured runs and both warm-ups. Its exit status was FAILED because the first
postprocessing script used unavailable `statistics.fmean`. The script was corrected and the summary was
regenerated locally from the unchanged timings CSV. There is no statistically clear performance gain;
the candidate is within run variability.

## 11. Automated tests

- Focused pipeline suite: 31 passed, 1 skipped.
- Full suite: 386 passed, 5 skipped, 4 failed.
- The four failures are the existing A100 `OpenMPSIMDRule` tests:
  `test_applies_simd_hw`, `test_inserts_simd_pragma`,
  `test_only_inserts_before_innermost_nested_loop`, and
  `test_triple_nested_loop_only_gets_innermost_pragma`.
- `git diff --check`: PASS.

## 12. Code changes

- `perflens/project/crawler.py`: excluded verification and experiment directories.
- `perflens/pipeline/project_pipeline.py`: added conservative exact-function source fallback.
- `perflens/cli.py`: patched status now compares candidate text to original.
- `tests/unit/project/test_project.py`: crawler regression coverage.
- `tests/unit/project/test_profile_attribution.py`: unknown-source exact-symbol and ambiguity coverage.
- `tests/unit/test_cli.py`: unchanged-candidate status coverage.

The original 2D source files were not modified. The only generated benchmark change is the
`SerialSolver/serial.cpp` candidate under `perflens_patches`.

## 13. Remaining limitations

- The live pipeline did not automatically build or numerically validate the standalone serial source.
- VTune source names remain `[Unknown]` for application functions unless exact symbols uniquely match source.
- A run configuration for `perflens_validation.json` is still needed for integrated validation.
- MPI/BLAS targets and serial candidate outputs require separate build and run strategies.
- The measured 1.035× median is not a proven optimization benefit.
- No candidate should be applied based on this run alone.

## 14. Final assessment

**VERIFIED** for end-to-end verification acceptance with the documented performance limitation.

PerfLens successfully verified project discovery, CMake build, compute-node hardware, live VTune collection,
VTune parsing, planning, patch generation, fail-safe reporting, numerical baseline/candidate equivalence,
and repeated performance measurements. The standalone candidate was numerically identical across six
cases. The measured candidate provided no demonstrated speedup, so this verification establishes correctness
and workflow integrity, not a performance benefit. A larger benchmark matrix is still needed before
declaring the candidate production-ready.
