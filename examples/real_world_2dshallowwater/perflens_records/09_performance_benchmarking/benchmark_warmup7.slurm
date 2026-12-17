#!/bin/bash
#SBATCH --job-name=shallow-pl
#SBATCH --time=00:30:00
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --output=shallow-pl-%j.out

set -euo pipefail

export OMP_NUM_THREADS=8
export OPENBLAS_NUM_THREADS=1

SUBMIT=${SLURM_SUBMIT_DIR:?}
ROOT="$SUBMIT/examples/real_world_2dshallowwater"
OUT="$ROOT/perflens_records/09_performance_benchmarking"
BASE="$ROOT/perflens_records/08_correctness_validation/bin/baseline_serial"
CAND="$ROOT/perflens_records/08_correctness_validation/bin/candidate_serial"

mkdir -p "$OUT/bench_runs"
printf 'variant,trial,seconds\n' > "$OUT/timings.csv"

echo "Warm-up baseline"
mkdir -p "$OUT/bench_runs/warmup_baseline"
(
  cd "$OUT/bench_runs/warmup_baseline"
  "$BASE" --dt 0.01 --T 1 --Nx 500 --Ny 500 --ic 1 >/dev/null
)

echo "Warm-up candidate"
mkdir -p "$OUT/bench_runs/warmup_candidate"
(
  cd "$OUT/bench_runs/warmup_candidate"
  "$CAND" --dt 0.01 --T 1 --Nx 500 --Ny 500 --ic 1 >/dev/null
)

for trial in {1..7}; do
  if (( trial % 2 == 1)); then
    variants=(baseline candidate)
  else
    variants=(candidate baseline)
  fi

  for variant in "${variants[@]}"; do
    mkdir -p "$OUT/bench_runs/${variant}_${trial}"
    if [[ "$variant" == baseline ]]; then
      exe="$BASE"
    else
      exe="$CAND"
    fi
    (
      cd "$OUT/bench_runs/${variant}_${trial}"
      python3 - "$exe" "$variant" "$trial" "$OUT/timings.csv" <<'PY'
import subprocess
import sys
import time

exe, variant, trial, csv_path = sys.argv[1:]
start = time.perf_counter()
subprocess.run(
    [exe, "--dt", "0.01", "--T", "1", "--Nx", "500", "--Ny", "500", "--ic", "1"],
    stdout=subprocess.DEVNULL,
    check=True,
)
elapsed = time.perf_counter() - start
with open(csv_path, "a") as csv:
    csv.write(f"{variant},{trial},{elapsed:.6f}\n")
print(f"{variant} trial {trial}: {elapsed:.6f}s")
PY
    )
  done
done

python3 - "$OUT/timings.csv" "$OUT/summary.json" <<'PY'
import csv
import json
import statistics
import sys

csv_path, summary_path = sys.argv[1:]
rows = {"baseline": [], "candidate": []}
with open(csv_path) as f:
    for row in csv.DictReader(f):
        rows[row["variant"]].append(float(row["seconds"]))

def stats(values):
    return {
        "count": len(values),
        "median": statistics.median(values),
        "min": min(values),
        "max": max(values),
        "mean": sum(values) / len(values),
        "stdev": statistics.stdev(values) if len(values) > 1 else 0.0,
    }

baseline = stats(rows["baseline"])
candidate = stats(rows["candidate"])
summary = {
    "warmups": 1,
    "repetitions": 7,
    "execution_order": "alternated baseline/candidate by trial",
    "omp_num_threads": 8,
    "openblas_num_threads": 1,
    "input": {"dt": 0.01, "T": 1, "Nx": 500, "Ny": 500, "ic": 1},
    "baseline": baseline,
    "candidate": candidate,
    "median_speedup": baseline["median"] / candidate["median"] if candidate["median"] else None,
}
with open(summary_path, "w") as f:
    json.dump(summary, f, indent=2)
print(json.dumps(summary, indent=2))
PY
