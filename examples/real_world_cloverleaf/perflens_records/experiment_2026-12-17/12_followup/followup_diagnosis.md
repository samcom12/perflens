# CloverLeaf Follow-up Diagnosis and LTO Result

Timestamp: 2026-12-18

## Existing evidence reviewed

- Existing profile: `advec_cell_driver` 30.74%, `flux_calc` 19.07%, `revert` 14.30%, `field_summary` 7.30%, `viscosity` 7.20%, and `timestep` 5.74%.
- Existing benchmark evidence: combined candidates measured 8.73 s and 8.51 s medians versus 2.86 s and 2.91 s baselines.
- Existing hotspot patch: `advection.f90` added `!$OMP PARALLEL DO` around four `tiles_per_chunk` loops, including loops that call kernels already containing OpenMP teams.
- Existing `flux_calc.f90` patch added `!$OMP PARALLEL DO` to both Fortran and C branches.
- The short input uses `tiles_per_chunk 1`.

## Root cause

The broad candidate transformations introduced extra work at driver-loop granularity instead of addressing a serial hotspot. The Fortran kernels, including `advec_cell_kernel`, `flux_calc_kernel`, `revert_kernel`, and `viscosity_kernel`, already create OpenMP teams and distribute inner work. With only one tile, the added outer `PARALLEL DO` assigns all tile work to one outer thread. With default nested OpenMP disabled, the kernel's inner parallel region is serialized, explaining the severe slowdown. The `flux_calc.f90`-only trial similarly added an outer region around a kernel that already creates a team.

The C SIMD patches were similarly low-risk but were not applied to the actual Fortran-kernel baseline input. Therefore they did not provide a profile-supported improvement for the measured configuration.

## Selected follow-up transformation

Only one build-level transformation was selected: GCC/GFortran whole-file LTO.

Command:

```text
make clean COMPILER=GNU
make COMPILER=GNU OPTIONS=-flto C_OPTIONS=-flto
```

Source files and benchmark input remained unchanged. This candidate is justified as compiler-level optimization across the mixed C/Fortran call graph, while avoiding the demonstrated unsafe pattern of repeated outer-team additions.

## Exact result

- Build exit code: 0.
- 87-step correctness: PASS.
- Numerical error: baseline and candidate both `0.4376943E-11%`.
- All 87 step/time records matched.
- Baseline median: 2.93 s.
- LTO median: 2.89 s.
- Median improvement: 1.37%.
- Candidate won 2 of 3 repetitions.
- Candidate preserved at `source/accepted_lto_candidate/`.
