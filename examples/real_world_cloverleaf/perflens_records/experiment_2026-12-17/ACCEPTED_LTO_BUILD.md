# Accepted CloverLeaf LTO Candidate

The accepted candidate is a build-only variant of the preserved upstream source. No source or input changes were made.

## Rebuild

Build in a disposable copy so `make clean` cannot remove or overwrite the preserved baseline executable. From the parent PerfLens repository:

```sh
src=examples/real_world_cloverleaf
build=$(mktemp -d /tmp/cloverleaf_lto.XXXXXX)
cp -a "$src"/*.c "$src"/*.f90 "$src"/*.h "$src"/Makefile "$src"/README.md "$src"/InputDecks "$build"/
cd "$build"
make COMPILER=GNU OPTIONS=-flto C_OPTIONS=-flto
cp InputDecks/clover_bm_short.in clover.in
OMP_NUM_THREADS=4 OMP_DYNAMIC=FALSE ./clover_leaf
```

The source revision is `022eb966dc9e86e43eb66cfd8ecc7e20d0c084fd`. Do not run `make clean` in the preserved fixture directory. Effective flags:

```text
Fortran/link: -O3 -march=native -funroll-loops -fopenmp -flto
C compile:    -O3 -march=native -funroll-loops -fopenmp -flto
```

Input SHA-256: `79372d0ed8c196d1186ca4965d7abd6075381483a5d47d9e7ef754337b7ef592`.

## Preserved artifact hashes

- Original baseline executable: `64c37426af0bfa8a74d5a11c6240009c746b1ea82fa213c93e03ac007db9c49a`
- Accepted LTO executable: `2b9434467450d1289b328a1c8e92d50fa29682799b6746475f44305ed1f42630`
- Original baseline output: `aa31019aafa4a4f14b416a3224589675e07461d7b04daf2fdc94f8c3628fd548`

Executables are local ignored artifacts and must not be staged or committed. The accepted binary is retained at `source/accepted_lto_candidate/clover_leaf`; rebuilding from the recorded revision and flags is the reproducible path if that local binary is unavailable.

## Validation and performance

The 87-step built-in test passed, its numerical error matched the baseline, and all 87 step/time records matched. Three paired four-thread runs measured baseline `2.93, 2.95, 2.84 s` and LTO `2.89, 2.82, 2.96 s`; medians were 2.93 s and 2.89 s (1.37% lower median runtime, 2 wins of 3 pairs).

See `12_followup/lto_correctness.txt`, `12_followup/lto_benchmark_repetitions.tsv`, and `12_followup/lto_benchmark_analysis.txt`.
