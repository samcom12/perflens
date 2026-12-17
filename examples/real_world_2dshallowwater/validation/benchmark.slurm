#!/bin/bash
#SBATCH --job-name=shallow-bench
#SBATCH --time=00:20:00
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=8
#SBATCH --output=shallow-bench-%j.out

set -euo pipefail

export OMP_NUM_THREADS=8
export OPENBLAS_NUM_THREADS=1

BASE="$SLURM_SUBMIT_DIR/examples/real_world_2dshallowwater/validation/baseline/serial"
CAND="$SLURM_SUBMIT_DIR/examples/real_world_2dshallowwater/validation/candidate/serial"
OUT="$SLURM_SUBMIT_DIR/examples/real_world_2dshallowwater/validation"

echo "variant,trial,seconds" > "$OUT/timings.csv"

for trial in {1..7}; do
    for variant in baseline candidate; do
        if [ "$variant" = baseline ]; then exe="$BASE"; else exe="$CAND"; fi
        mkdir -p "$OUT/bench_${variant}"
        cd "$OUT/bench_${variant}"

        python - "$exe" "$variant" "$trial" "$OUT/timings.csv" <<'PY'
import subprocess, sys, time
exe, variant, trial, csv = sys.argv[1:]
start = time.perf_counter()
subprocess.run([exe, "--dt", "0.01", "--T", "10",
                "--Nx", "500", "--Ny", "500", "--ic", "1"],
               stdout=subprocess.DEVNULL, check=True)
elapsed = time.perf_counter() - start
with open(csv, "a") as f:
    f.write(f"{variant},{trial},{elapsed:.6f}\n")
print(f"{variant} trial {trial}: {elapsed:.6f}s")
PY
    done
done

echo "===== FINAL TIMINGS ====="
cat "$OUT/timings.csv"
