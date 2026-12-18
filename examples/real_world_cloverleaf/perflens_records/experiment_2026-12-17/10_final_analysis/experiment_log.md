# CloverLeaf PerfLens Experiment Log

The original experiment ran on 2026-12-17; the LTO follow-up and cleanup were completed on 2026-12-18. All candidate work was isolated. The upstream source revision is recorded in [UPSTREAM_PROVENANCE.md](../UPSTREAM_PROVENANCE.md).

| Phase | Result | Preserved evidence |
|---|---|---|
| Discovery and source analysis | Mixed C/Fortran, Make-based project. Corrected source inventory: 46 Fortran and 16 C files. Corrected graph resolves 92 Fortran module dependencies. | [Source analysis](../02_source_analysis/source_analysis.md), [dependency graph](../02_source_analysis/project_graph_module_retry_final.json) |
| Baseline and build configuration | GCC/GFortran 8.5.0, GNU OpenMP, `-O3 -march=native -funroll-loops -fopenmp`; baseline executable/input/output hashes retained. | [Environment](../00_environment/baseline_environment_original.txt), [baseline integrity](../11_issues_and_fixes/baseline_integrity_check_final.txt) |
| Profiling | gprof used because VTune/HPCToolkit were unavailable. Top hotspots: advection cell driver 30.74%, flux calculation 19.07%, revert 14.30%. | [gprof profile](../04_profiling/gprof_report.txt), [hotspot data](../04_profiling/perflens_gprof_hotspots.json) |
| PerfLens recovery | Added gprof import/attribution, corrected source counts and Fortran module resolution, and fixed C/Fortran OpenMP transformation guards. | [Issue summary](../11_issues_and_fixes/issue_summary.md), [correction patches](../11_issues_and_fixes/) |
| Generated OpenMP candidates | Full builds and 87-step tests passed, but the candidates regressed: combined medians 8.73 s and 8.51 s versus baseline 2.86 s and 2.91 s. One-tile driver-level parallelism wrapped kernels already parallelized internally. Rejected; not applied to baseline. | [Rejected patch examples](../11_issues_and_fixes/rejected_openmp_driver_transformations.patch), [rejected run medians](../09_benchmarking/) |
| Per-file validation | PerfLens could not perform whole-application numerical validation and failed closed, applying zero patches. Full isolated CloverLeaf validation was used instead. | [Validation limitation](../11_issues_and_fixes/module_retry_per_file_validation_diagnosis.txt) |
| LTO follow-up | Source-identical build with `-flto` passed all 87 steps. Baseline median 2.93 s; LTO median 2.89 s (1.37% lower, 2/3 paired wins). Candidate preserved locally; interpretation remains modest/noise-sensitive. | [Build instructions and hashes](../ACCEPTED_LTO_BUILD.md), [correctness](../12_followup/lto_correctness.txt), [raw repetitions](../12_followup/lto_benchmark_repetitions.tsv), [analysis](../12_followup/lto_benchmark_analysis.txt) |
| Final test result | Focused PerfLens suite: 156 passed, 4 skipped. No tests or benchmarks were rerun during cleanup. | [Test log](../11_issues_and_fixes/final_targeted_tests_module_retry.txt) |
| Cleanup and GitHub preparation | Removed duplicate candidate trees, 793 object/module files, profiler dumps, and duplicate run outputs. Preserved original baseline evidence, accepted LTO hash/rebuild instructions, raw repetition table, and correction patches. Captured upstream commit/tree, then removed nested `.git`; no files staged. | [Cleanup summary](../CLEANUP_SUMMARY.md), [upstream provenance](../UPSTREAM_PROVENANCE.md) |

## Final status

The original baseline is unchanged. Generated OpenMP edits remain rejected. The separate build-only LTO executable is preserved but ignored by Git; commit its documented source revision, rebuild instructions, hashes, correctness evidence, and raw benchmark table—not compiled binaries.
