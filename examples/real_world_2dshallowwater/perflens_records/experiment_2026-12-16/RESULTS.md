# PerfLens Experiment 001: 2D Shallow Water

- Date: 2026-12-16
- Project: real_world_2dshallowwater
- Experiment: Serial baseline vs PerfLens candidate
- Benchmark job: Slurm 711439
- Status: Preliminary (benchmark job timed out)

## 1. Objective
Evaluate the runtime improvement of the PerfLens candidate against
the original serial implementation.

## 2. Correctness validation
- Input: Nx=100, Ny=100, dt=0.1, T=1, ic=1
- Output rows: 10,000 per implementation
- Maximum absolute difference: 0
- Maximum relative difference: 0
- Non-finite values: None
- Result: PASS

## 3. Performance measurements

| Trial | Baseline (s) | Candidate (s) |
|---|---:|---:|
| 1 | 181.909432 | 58.235117 |
| 2 | 179.994500 | 58.174257 |
| 3 | 178.951387 | 58.492078 |
| 4 | 179.966684 | 58.641228 |
| 5 | 179.637813 | 58.507862 |

- Baseline median: 179.966684 s
- Candidate median: 58.492078 s
- Median speedup: approximately 3.08x

## 4. Benchmark limitations
Slurm job 711439 ended with TIMEOUT after approximately 20 minutes.
Five baseline/candidate trial pairs were completed and recorded.
The benchmark is therefore preliminary, not a completed full run.

## 5. Archived artifacts
- source/: baseline, candidate, and source diff
- binaries/: compiled executables
- outputs/: baseline and candidate output files
- timings.csv: raw timing measurements
- benchmark.slurm: benchmark submission script
- logs/: Slurm output
- metadata/: environment details

## 6. Conclusion
The candidate passed the recorded numerical equivalence check and
showed an approximately 3.08x median speedup across five completed
trial pairs. Further benchmark runs are needed to confirm performance.
