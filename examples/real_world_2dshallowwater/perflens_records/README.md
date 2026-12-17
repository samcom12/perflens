# PerfLens 2D Shallow Water Verification Records

This directory contains audit artifacts for the end-to-end verification performed against the existing
`examples/real_world_2dshallowwater` application.

- Main report: `FINAL_VERIFICATION_REPORT.md`
- Issue and fix log: `12_issues_and_fixes/ISSUES_AND_FIXES.md`
- No benchmark source or patch was applied with `--apply`.
- The original benchmark repository source files remained unchanged.

Directory contents:

- `00_environment/`: repository, tool, and source-hash snapshots.
- `01_project_discovery/`: project graph and discovery logs.
- `02_build_compiler/`: CMake build and runtime dependency evidence.
- `03_hardware_detection/`: compute-node hardware evidence.
- `04_profiling/`: VTune live collection, exports, and PerfLens imports.
- `05_static_analysis/`: static scan output.
- `06_optimization_planning/`: dry-run and live-profile plans.
- `07_code_optimization/`: patch status and optimization runs.
- `08_correctness_validation/`: fresh baseline/candidate binaries and numerical matrix.
- `09_performance_benchmarking/`: benchmark script, raw timings, summary, and Slurm evidence.
- `10_end_to_end_pipeline/`: complete pipeline run logs.
- `11_automated_tests/`: focused and full test output.
- `12_issues_and_fixes/`: bug fixes and regression evidence.
