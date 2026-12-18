# CloverLeaf Source Analysis

## Project shape

The verified source copy contains 62 source files (46 Fortran and 16 C), one shared C header, and 14,391 lines. The Makefile builds the C and Fortran code together with GCC/GFortran 8.5.0 and GNU OpenMP. `ftocmacros.h` is included by 15 C files. The source includes Fortran drivers and kernels alongside C kernel implementations; the Fortran-to-C boundary uses the shared ABI/indexing macros.

The source contains 412 Fortran OpenMP directive lines across 19 `.f90` files and 136 C `#pragma omp` directive lines across 15 `.c` files. These are line counts, including paired begin/end directives, not counts of distinct parallel regions. The initial count in `00_environment/source_analysis_counts.txt` incorrectly reported zero Fortran directives; the corrected count and its method are in `source_analysis_counts_corrected.txt`.

## PerfLens coverage and recovery

- Project discovery identifies the Make build and separates C and Fortran sources. The verified source-only language breakdown excludes headers.
- Static scanning uses fparser2/regex for Fortran and libclang AST plus regex fallback for C. The optimization pipeline reported 131 findings across the 62 source files.
- The C include graph resolves the shared `ftocmacros.h` header from 15 source files.
- The first dependency scan parsed Fortran `USE` names but tried to resolve each name as a source filename. That missed modules whose declaring file has a different name (for example, `flux_calc.f90` uses modules declared in `clover.f90` and `flux_calc_kernel.f90`).
- PerfLens was corrected to index Fortran `MODULE` declarations, resolve `USE` references case-insensitively, and recognize `USE module`, `USE :: module`, and `USE, INTRINSIC/NON_INTRINSIC :: module`. Regression tests cover module-to-file resolution and the supported `USE` forms. The refreshed CloverLeaf graph contains 92 resolved Fortran dependency edges across 30 of 46 Fortran files; `flux_calc.f90` now links to `clover.f90` and `flux_calc_kernel.f90`.

## Reliability and limitations

Project discovery, mixed-language inventory, C include resolution, Fortran module dependency resolution, profile import, and source-level hotspot attribution were usable after the recorded fixes. The build remains the authoritative dependency check because the crawler is text-based and does not model preprocessing, compiler search paths, generated modules, or every Fortran syntax variant. External/intrinsic modules without a source file in the project are not graph edges.

The optimizer can generate and compile candidate source changes, but its per-file validator cannot establish whole-application numerical correctness for this mixed project: there is no per-file test driver, so numerical comparison is skipped and Fortran patches remain unverified. Full CloverLeaf builds and the built-in 87-step test were therefore required before benchmarking. The supported implementation here is CPU OpenMP; the available source is not CUDA, and no CUDA toolchain or allocated GPU was present.
