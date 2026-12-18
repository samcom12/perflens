# PerfLens End-to-End Evaluation: CloverLeaf OpenMP

**Experiment date:** 2026-12-17  
**Upstream revision:** `022eb966dc9e86e43eb66cfd8ecc7e20d0c084fd`  
**Overall result:** The generated OpenMP candidates passed correctness but were rejected after regressing by 2.92×–3.05×. A separate source-identical GCC/GFortran LTO build passed correctness and measured a 1.37% lower median runtime. The original baseline remains preserved.

## Executive summary

PerfLens discovered and scanned the mixed C/Fortran CloverLeaf project, imported and attributed a gprof profile, and produced a profile-guided plan and rule-generated patches. Source analysis initially missed Fortran OpenMP directives and could not resolve `USE` module names to source files; both findings were corrected and recorded. Three optimizer issues were found and corrected: Fortran loop regexes crossed newlines, the Fortran rule failed to recognize separate OpenMP regions, and the C SIMD rule could split an OpenMP worksharing directive from its loop.

The generated OpenMP candidate built and passed the full test, but its median runtime was **8.51 s** versus **2.91 s** for its matched baseline. Inspection showed that the generated tile-level parallel regions wrapped hotspot kernels that already create OpenMP regions. With the short input's single tile, this introduced nested/serialized execution and overhead rather than useful parallelism. The OpenMP transformations were rejected and never applied to the baseline.

A separate source-identical build with whole-file `-flto` passed CloverLeaf's 87-step test and matched the baseline numerical error and all step/time records. In three paired runs, the LTO median was **2.89 s** versus **2.93 s** baseline (1.37% lower); the candidate was faster in two of three pairs. This is a modest measured median improvement, not evidence of a large or statistically established gain. The executable is preserved locally and ignored by Git; its source revision, compiler flags, hash, and rebuild instructions are documented in [ACCEPTED_LTO_BUILD.md](../ACCEPTED_LTO_BUILD.md).

## Environment and baseline

- GCC/GFortran 8.5.0, GNU OpenMP; `-O3 -march=native -funroll-loops -fopenmp`.
- Intel Xeon Gold 6240R, 48 logical CPUs; benchmark runs used four OpenMP threads.
- Input: `InputDecks/clover_bm_short.in`, 960 × 960, 87 steps. SHA-256: `79372d0ed8c196d1186ca4965d7abd6075381483a5d47d9e7ef754337b7ef592`.
- Preserved baseline executable SHA-256: `64c37426af0bfa8a74d5a11c6240009c746b1ea82fa213c93e03ac007db9c49a`.
- Baseline run passes CloverLeaf's test with numerical error `0.4376943E-11%`; original runtime evidence is approximately 2.86 s.
- Final integrity checks match the initial manifest; the original input, executable, and output were not overwritten.
- The post-retry verification also confirms the project-root executable and files in the original `baseline_cpu/` directory remain intact. See [final baseline hash check](../11_issues_and_fixes/baseline_integrity_check_final.txt).

## Stage results

| Workflow stage | Result | Evidence / qualification |
|---|---|---|
| Project discovery and compatibility | **Successful** | 62 source files: 46 Fortran and 16 C; one shared header; 14,391 source lines. Make-based GNU build. |
| Source scan and dependencies | **Successful after correction** | 62 source files: 46 Fortran, 16 C; 412 Fortran `!$OMP` lines across 19 files and 136 C OpenMP pragma lines across 15 files. Corrected module indexing resolves 92 Fortran dependency edges across 30 files; C header resolution finds 15 includes of `ftocmacros.h`. |
| Baseline profiling | **Successful after recovery** | VTune/HPCToolkit were unavailable and gprof was initially unsupported. PerfLens gprof parsing was added; 14 hotspots were attributed with 0 unresolved and 97% CPU coverage. Four-thread gprof time is aggregate profile CPU time, not wall-clock runtime. |
| Optimization planning | **Successful** | Corrected-graph profile-driven 38-file plan, with 97% CPU coverage. Top hotspots included `advec_cell_driver.f90`, `flux_calc.f90`, `revert.f90`, `field_summary.f90`, and `viscosity.f90`. |
| Patch generation | **Successful, candidates only** | Initial run generated 55 patches; final corrected-graph retry generated 43 patch files across 19 files. All generated patches and source copies are retained. |
| PerfLens per-file validation / apply | **Incomplete; failed closed** | Standalone file validation could compile individual units but lacked a whole-application correctness driver for Fortran. The final pipeline exited 1, marked 19 files unverified, and applied 0 files. The CloverLeaf project was validated separately instead of treating unverified per-file results as success. |
| Full candidate compilation | **Successful after recovery** | The first combined build exposed invalid C OpenMP/SIMD directive ordering. After fixing the rule, both the original retry and final corrected-graph candidate built successfully. |
| Numerical correctness | **Successful for tested candidates** | Final corrected-graph candidate passed the built-in test and matched all 87 baseline step/time records. The combined and `flux_calc`-only candidates also passed. |
| Controlled benchmarks | **Completed** | Generated OpenMP candidates regressed and were rejected. The separate LTO build measured a 1.37% lower median and won 2 of 3 paired runs; retain the modest/noise-sensitive interpretation. |
| GPU evaluation | **Unsupported / not run** | This source is CPU OpenMP. `nvidia-smi` and NVIDIA toolkit/compiler were unavailable; no allocated GPU or CUDA CloverLeaf source was available. No GPU execution or acceleration is claimed. |

## Outcome by status

- **Successful:** discovery, corrected mixed-language/source analysis, gprof import and attribution, profile-guided planning, candidate generation, full candidate builds, CloverLeaf correctness checks, and controlled repeated benchmarks.
- **Corrected and retried:** Python runtime setup, GNU build configuration, gprof support, Fortran/C transformation safety, the Fortran OpenMP directive count, and Fortran module dependency resolution.
- **Rejected:** PerfLens's per-file numerical validator could not verify whole-application behavior and therefore applied no patches. Generated OpenMP candidates were slower. The separate build-only LTO variant is retained as the measured improvement.
- **Unsupported:** CUDA/GPU execution and automatic per-file application-level Fortran correctness validation in this fixture.

## Performance results

All valid benchmark runs used the same 960 × 960 input (SHA-256 above), `OMP_NUM_THREADS=4`, and `OMP_DYNAMIC=FALSE`. Each binary ran from its own working directory. The raw three-repetition tables and their input hashes are retained in [benchmark records](../09_benchmarking/) and [LTO benchmark records](../12_followup/).

| Variant | Repetition times (s) | Median (s) | Relative to matched baseline |
|---|---:|---:|---:|
| Baseline for combined candidate | 2.86, 2.87, 2.83 | **2.86** | — |
| Combined 46-patch candidate | 8.59, 8.73, 8.97 | **8.73** | 3.05× elapsed time; 205% slower |
| Baseline for `flux_calc` trial | 2.86, 2.84, 2.80 | **2.84** | — |
| `flux_calc.f90`-only candidate | 3.21, 3.25, 3.20 | **3.21** | 1.13× elapsed time; 13% slower |
| Baseline for corrected-graph candidate | 2.76, 2.91, 2.93 | **2.91** | — |
| Corrected-graph 43-patch candidate | 8.35, 8.51, 8.52 | **8.51** | 2.92× elapsed time; 192.4% slower |
| Preserved baseline for LTO | 2.93, 2.95, 2.84 | **2.93** | — |
| LTO build-only candidate | 2.89, 2.82, 2.96 | **2.89** | 1.37% lower median; faster in 2/3 pairs |

The profile-linked `flux_calc.f90` change and the broad OpenMP patch set compiled and passed numerical validation but regressed in controlled runs. The exact rejected `advection.f90` and `flux_calc.f90` diffs are retained in [rejected_openmp_driver_transformations.patch](../11_issues_and_fixes/rejected_openmp_driver_transformations.patch). The LTO candidate changes build flags only; see [build instructions and artifact hashes](../ACCEPTED_LTO_BUILD.md).

The first benchmark attempt is explicitly invalidated: the executable was invoked outside each run directory, so CloverLeaf generated its default 10 × 2 input and produced misleading 0.01–0.02 s timings. The diagnosis and correction are retained; the duplicate raw output directories were removed. The corrected benchmark retries ran from isolated directories and verified the input hash and 87-step test. The final OpenMP-candidate median comparison is in [benchmark analysis](../09_benchmarking/benchmark_module_retry_analysis.txt).

## Corrections and unresolved limitations

1. **Python runtime:** The existing Python 3.12 environment needed its local library directory in `LD_LIBRARY_PATH`; host Python 3.6 was too old. The recovered environment is recorded in the environment and issue logs.
2. **Build configuration:** The first project build lacked `COMPILER=GNU`; setting it fixed the Make invocation.
3. **Profiling support:** gprof was missing from PerfLens dispatch. Parser and attribution support were added; profile attribution's uninitialized project root was also fixed. Focused profiler tests passed in the final 156-pass test run; see the [gprof source patch](../11_issues_and_fixes/gprof_support.patch).
4. **Fortran transformation safety:** `\s` in DO-loop regexes crossed line boundaries and mistook an unbounded `DO` for a counted loop. Matching now uses horizontal whitespace. The OpenMP rule also skips files already containing separate `PARALLEL`/`DO` constructs.
5. **C transformation safety:** The SIMD rule inserted `#pragma omp simd` between an existing `#pragma omp for` and its loop. It now avoids loops whose directive block already contains OpenMP directives, including in the regex fallback.
6. **Source-analysis corrections:** The initial language summary included a header in the C count and was corrected to report 46 Fortran and 16 C source files. The original OpenMP count omitted Fortran directives; the corrected count is 412 Fortran directive lines across 19 files (not 402), and 136 C directive lines across 15 files. The crawler also parsed Fortran `USE` names without mapping module names to declaring files. A module index and focused regression tests now resolve 92 Fortran dependency edges across 30 files. The original incorrect count remains preserved alongside the corrected report and the [dependency fix patch](../11_issues_and_fixes/fortran_module_dependency_fix.patch).
7. **Validation limitation:** PerfLens's per-file validator could not establish correctness for the whole CloverLeaf application. It correctly left all 19 corrected-graph files unverified and applied 0. The isolated full-project build and run supplied the needed application-level check.
8. **Performance outcome:** All validated candidate variants were slower, so the generated changes remain experimental and rejected.
9. **GPU scope:** No CUDA/GPU results were collected; the available implementation and toolchain are CPU OpenMP only.

## Deliverables and navigation

- [Chronological experiment log](./experiment_log.md)
- [Environment and baseline manifest](../00_environment/)
- [Discovery and source analysis](../01_project_discovery/)
- [Narrative source analysis and corrected counts](../02_source_analysis/)
- [Profiler report and hotspot data](../04_profiling/)
- [Optimization plan attempts](../05_optimization_planning/)
- [Accepted LTO build instructions and hashes](../ACCEPTED_LTO_BUILD.md)
- [Accepted LTO correctness and raw repetitions](../12_followup/)
- [Rejected OpenMP benchmark comparisons](../09_benchmarking/)
- [Issue and recovery evidence](../11_issues_and_fixes/)
- [Rejected OpenMP patch examples](../11_issues_and_fixes/rejected_openmp_driver_transformations.patch)
- [Issue diagnosis summary](../11_issues_and_fixes/issue_summary.md)

The PerfLens rule corrections and tests are in `perflens/optimizer/rules/fortran_rules.py`, `perflens/optimizer/rules/c_rules.py`, `perflens/project/crawler.py`, and the corresponding tests. The final focused test run passed **156 tests** with 4 skipped; see [test log](../11_issues_and_fixes/final_targeted_tests_module_retry.txt).

# Follow-up measured improvement (2026-12-18)

The earlier-finalized result was revisited to determine whether a genuine improvement remained possible.

## Root-cause diagnosis

The broad candidates were slower because the rules added parallelism at the tile/loop level in a benchmark whose input sets `tiles_per_chunk = 1`. The main hotspot code already creates OpenMP teams inside the Fortran kernels. The generated patches therefore added extra team creation and SIMD directives rather than shortening hotspot work. This is especially visible in `advection.f90`: three tile loops received `!$OMP PARALLEL DO`, while the already-parallel hotspot kernels also remained unchanged. The isolated `flux_calc.f90` patch was therefore a 13% median regression, and the broad combined patches compounded OpenMP overhead and nested or redundant directives.

No source changes were made in the successful follow-up. It used whole-file GCC/GFortran LTO:

```text
make clean COMPILER=GNU
make COMPILER=GNU OPTIONS=-flto C_OPTIONS=-flto
```

The candidate retained the baseline source and changed only build flags: `-flto` was added to both C compilation and the final Fortran link/build, in addition to `-O3 -march=native -funroll-loops -fopenmp`.

## Correctness

- Full CloverLeaf run exit code: 0.
- Built-in test: PASSED.
- Numerical error: `0.4376943E-11%`, identical to the preserved baseline.
- Step/time progression: all 87 records matched the baseline (`diff` exit code 0).

## Benchmark

The benchmark used the same 960 × 960 short input SHA-256 (`79372d0ed8c196d1186ca4965d7abd6075381483a5d47d9e7ef754337b7ef592`) and four threads.

| Variant | Repetition times (s) | Median (s) |
|---|---:|---:|
| Preserved baseline | 2.93, 2.95, 2.84 | **2.93** |
| GCC/GFortran LTO candidate | 2.89, 2.82, 2.96 | **2.89** |

The LTO candidate median runtime was 1.37% lower. It won 2 of 3 paired repetitions. This is a small measured speedup with correct 87-step output and was preserved as [accepted_lto_candidate](/home/parikshit/perflens_work/source/perflens/examples/real_world_cloverleaf/perflens_records/experiment_2026-12-17/source/accepted_lto_candidate/clover_leaf). Candidate SHA-256: `2b9434467450d1289b328a1c8e92d50fa29682799b6746475f44305ed1f42630`.

Evidence:
- [LTO build log](../12_followup/lto_build.txt)
- [LTO correctness log](../12_followup/lto_correctness.txt)
- [LTO raw benchmark repetitions](../12_followup/lto_benchmark_repetitions.tsv)
- [LTO benchmark analysis](../12_followup/lto_benchmark_analysis.txt)
