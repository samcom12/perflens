# PerfLens Follow-up Verification Addendum

Date: 2026-12-16

## Integrated serial correctness

The pipeline previously reported `SerialSolver/serial.cpp` as UNVERIFIED because it was not in a CMake target source list.
The numerical validator only reused compile metadata for sources already mapped to a CMake target.

The reusable fix is:

- `perflens_validation.json` supports `source`, `standalone`, and named `cases`.
- A standalone source can reuse a CMake target's compiler, include, definition, OpenMP, and link configuration.
- Baseline and candidate objects are compiled independently.
- Each named case runs baseline and candidate from separate directories with identical arguments and environment.
- `output_file` and raw textual numeric output are compared within the existing tolerance framework.
- NaN/Inf text is rejected; nonmatching float counts are not PASS.

Final integrated pipeline result:

- Compile original: PASS
- Compile patched: PASS
- Numerical diff: PASS
- All six cases: maximum diff `0.00e+00`
- 50,000 values for each 100×100 case
- 200,000 values for 200×200
- 1,250,000 values for 500×500

The integrated run generated 11 candidate patches and retained one candidate file.

## OpenMPSIMDRule

The four failures were genuine implementation and test-safety issues:

- The SIMD rule depended exclusively on libclang and had no regex fallback.
- Invalid source could be passed to the regex fallback without brace/paren validation.
- The triple-nested test requested a SIMD pragma for a loop containing `a[i] += j + k`, which is a repeated array-element accumulation across the inner iterations.
- One existing test incorrectly required fallback to decline when libclang was unavailable. Regex fallback is now expected to be conservative and applicable.

Fixes:

- Added regex fallback for valid innermost loops.
- Added invalid-brace/paren rejection.
- Added array compound-assignment reduction rejection.
- Retained ordinary `a[i] *= 2.0` scaling as SIMD-safe.
- Corrected the unsafe triple-nested test to expect no transformation.
- Updated the libclang-unavailable test to expect conservative fallback.

Full suite result after fixes: **392 passed, 5 skipped**.

## Scanner backend

The final pipeline explicitly reports:

`Scanner backend: regex-only: 4`

This environment cannot import/load libclang, so AST analysis was not used.
The CLI now saves `scanner_backend` per source file and prints aggregate backend counts.
Regex fallback behavior remains verified.

## Files changed

- `perflens/optimizer/project_optimizer.py`
- `perflens/validator/checker.py`
- `perflens/optimizer/rules/c_rules.py`
- `perflens/scanner/dispatcher.py`
- `perflens/scanner/clang_scanner.py`
- `perflens/pipeline/project_pipeline.py`
- `perflens/project/models.py`
- `perflens/optimizer/rules/c_rules.py`
- `tests/unit/test_validator.py`
- `tests/unit/test_backends_and_rules.py`
- `examples/real_world_2dshallowwater/perflens_validation.json`

Original benchmark source files remain unchanged.

## Remaining limitations

- The environment uses regex-only C/C++ scanning; live libclang AST verification is not available.
- VTune exact source attribution works only for uniquely matched function definitions; external and `[Unknown]` hotspots remain unresolved.
- The existing 1.035× benchmark median is not a demonstrated performance benefit.
- The benchmark job's original postprocessing script has been corrected but was not rerun for a new Slurm job.
