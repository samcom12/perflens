# Issue and Correction Summary

- **Profiler support:** VTune/HPCToolkit were unavailable and gprof was initially unsupported. gprof parsing and source attribution were added. Representative correction: `gprof_support.patch`.
- **Fortran transformation safety:** newline-crossing loop matching and missed existing parallel regions were corrected. Patch: `fortran_rule_recovery.patch`.
- **C transformation safety:** SIMD insertion between an existing `omp for` directive and its loop was corrected in the AST and regex paths. Patch: `c_rule_recovery.patch`.
- **Discovery reporting:** language counts now exclude headers. Patch: `discovery_language_count.patch`.
- **Fortran dependency graph:** module names are indexed and mapped to source files; `USE` forms with `::`, `INTRINSIC`, and `NON_INTRINSIC` are covered. Patch: `fortran_module_dependency_fix.patch`; final graph is in `../02_source_analysis/project_graph_module_retry_final.json`.
- **Candidate validation limitation:** PerfLens's per-file validator could not perform whole-application numerical validation and failed closed, applying zero patches. A full isolated project build and the 87-step test were used instead; see `module_retry_per_file_validation_diagnosis.txt`.
- **Rejected OpenMP transformations:** generated driver-level parallel regions wrapped kernels that already create OpenMP regions. With one tile and default nested OpenMP disabled, inner parallel work was serialized, causing overhead and major regressions. These candidates passed correctness but were 2.92×–3.05× slower; the final report and patch examples preserve the rejection evidence.
- **Final focused tests:** 156 passed, 4 skipped. See `final_targeted_tests_module_retry.txt`.
