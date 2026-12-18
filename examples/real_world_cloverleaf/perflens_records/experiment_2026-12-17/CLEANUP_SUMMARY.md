# CloverLeaf Fixture Cleanup

Cleanup date: 2026-12-18

- Preserved upstream revision and tree IDs in `UPSTREAM_PROVENANCE.md`.
- Verified the source and input files match upstream; the only tracked-file change is the fixture `.gitignore`. Removed nested `.git` metadata only after recording the revision.
- Removed 793 generated `.o`/`.mod` files and all intermediate candidate source/build copies. Retained the original baseline executable and accepted LTO executable locally; both are ignored by Git.
- Removed raw gprof dumps, profiling run directories, duplicate correctness stdout, duplicate benchmark run directories, and temporary candidate outputs. Kept final report, chronology, corrected source/dependency analysis, accepted LTO correctness evidence, all three raw LTO repetitions, rejected OpenMP repetition tables/patch examples, issue-correction patches, and final focused test result.
- Kept original baseline input/output evidence in `baseline_cpu/` and the original baseline executable at the fixture root; their hashes are documented. The `baseline_cpu/` directory itself was not modified.
- Added CloverLeaf-specific ignore rules for compiler outputs, runtime-generated files, temporary run folders, and the accepted executable. The actual tracked root `clover.in` input remains stageable.
- No files were staged, committed, or pushed.

The final records occupy about 1 MB. Local ignored binaries:

- Baseline `clover_leaf`: `64c37426af0bfa8a74d5a11c6240009c746b1ea82fa213c93e03ac007db9c49a`
- Accepted LTO `clover_leaf`: `2b9434467450d1289b328a1c8e92d50fa29682799b6746475f44305ed1f42630`

See `ACCEPTED_LTO_BUILD.md` for source revision, exact compiler flags, and isolated rebuild instructions.
