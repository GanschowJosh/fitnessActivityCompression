# Experiment guide

This folder holds data preparation scripts and experiment runners.
The [project overview](../README.md) explains the algorithms and metrics.
Run the commands below from the repository root with Python 3.10 or newer.
Building the two native baselines also requires `make` and a C compiler.

## Prepare the data

Endomondo and TU are brought into the same format. Each JSON chunk contains a
list of workouts. Each workout carries an ID, a user ID, a sport, and aligned
arrays of timestamps, heart rate, altitude, latitude, and longitude. Speed and
other readings are optional fields. A missing field or reading is represented
by JSON `null` where applicable.

- **Endomondo** starts as one workout per line. The splitter writes JSON arrays
  with up to 10,000 workouts each. The default input path is the extracted file
  in this workspace. Use `--input` or `--output-dir` to specify another path.
- **TU** starts as TCX files in `tu_dataset/Data`. The converter writes a
  single JSON chunk. It preserves trackpoint order, duplicate timestamps,
  fractional seconds, and missing values. The folder names determine
  participants and sessions. IDs use `participant * 10 + session`, where
  5K, END, and INT are 1, 2, and 3. Optional fields include distance, speed,
  cadence, power, lap, and the original timestamp text. IMU CSVs are outside
  this conversion.

The workspace already contains generated chunks. These commands regenerate
the named chunk files in their output directories. For a separate copy, pass
`--output-dir` with a different directory.

```bash
python -m experiments.split_endomondo
python -m experiments.convert_tu
```

### Which workouts get through

The shared loader checks that arrays have the same length. Its default quality
filters reject workouts when a core field is over 20% missing, more than 2%
of timestamp spacings are zero or negative, or more than 10% of positive
spacings exceed three times the median spacing. It also requires at least two
valid timestamps and rejects workouts longer than five hours. In Python,
`WorkoutQualityCriteria` can change the limits.
`parse_workouts` and `parse_all` accept `quality_criteria=None` to bypass the
quality filters.

The speed–HR methods additionally require increasing timestamps and complete
speed and HR readings. The GPS variants with positive `beta` also require
valid GPS coordinates. The full-directory runner records which algorithms
could run on each workout and why others were skipped. To compare methods on
the same data, the GPS sweep uses one common set with complete readings.

## Run all eight algorithms

Build the native MD-LTC programs with `make`. The directory runner reads every
top-level JSON file in filename order and writes one row per attempted
algorithm and workout. It also writes rows for loader rejections and chunk
errors. The CSV shows the actual retention for each workout.

```bash
make
python -m experiments.run_all_algorithms endomondoHR_chunks \
  --output experiments/results/endomondo_all_algorithms.csv \
  --speed-scale 3.6 --hr-scale 10 --bout-speed 15
```

For TU, use its speed units and tune retention settings with a single-chunk
sweep first if you need a matched comparison. This command uses the runner's
default thresholds and baseline tolerances.

```bash
python -m experiments.run_all_algorithms tuHR_chunks \
  --speed-scale 1 --hr-scale 10 --bout-speed 3.5 \
  --output experiments/results/tu_all_algorithms.csv
```

| Option | Effect |
|---|---|
| `--retention 0.2` | Give the greedy algorithms a budget of about 20% per workout, with at least two points. |
| `--uniform-step 5` | Keep every fifth sample, plus the final sample. |
| `--theta`, `--gps-theta` | Set the two single-pass decision thresholds independently. |
| `--boost 0` | Turn off the extra speed–HR weighting. |
| `--gps-beta`, `--gps-scale` | Set the strength and meter scale of the GPS scoring term. |
| `--speed-scale`, `--hr-scale` | Normalize speed and HR errors for sample selection. |
| `--bout-speed` | Score fast-bout overlap and HR response at this evaluation cutoff. |
| `--*-epsilon-multiplier` | Scale the four default error limits for one baseline. |
| `--include-indices` | Include the original list positions of all retained samples. |

The runner reports progress by chunk and flushes the CSV after each chunk. Use
a fresh output filename for each run. The directory runner defaults to
`experiments/results/all_algorithm_results.csv` when `--output` is omitted.

### Read the CSV

- `chunk` and `record_index` identify the original workout. `record_index`
  starts at zero within a chunk.
- `status=ok` means the algorithm returned valid retained sample positions.
  `ineligible` means it needed inputs that were unavailable. `loader_rejected`
  means the workout failed the loader. `error` and `chunk_error` report
  processing failures. Look in `reason` for details.
- `retention_fraction` shows what was actually kept. `runtime_ms` is the time
  spent running the algorithm, including wrapper work for the native methods.
  Reconstruction scoring takes place separately.
- Reconstruction fields are filled when speed, heart rate, and GPS are
  complete and timestamps increase. To pool per-workout MAE values, weight
  each value by `duration_seconds`. To pool bout overlap, divide total
  intersection seconds by total union seconds. To pool HR-response MAE,
  weight each value by `hr_response_windows`.

## Run a smaller comparison

`compare_speed_hr` sweeps greedy sample budgets and threshold values on one
chunk. It repeats the comparison with speed–HR weighting enabled and disabled.
`compare_speed_hr_gps` tests a range of GPS weights, tunes the threshold and
baselines toward the requested retention, and writes a CSV. Add `--sport run`
to match retention on running workouts alone.

```bash
python -m experiments.compare_speed_hr tuHR_chunks/tuHR_0001.json \
  --speed-scale 1 --hr-scale 10 --bout-speed 3.5

python -m experiments.compare_speed_hr_gps endomondoHR_chunks/endomondoHR_0026.json \
  --speed-scale 3.6 --hr-scale 10 --bout-speed 15 \
  --output experiments/results/gps_sweep.csv
```

### Compare all methods at two sample budgets

`compare_retention` sweeps each baseline's tolerance multiplier and both
single-pass thresholds. It targets 20% and 80% retention by default. The
greedy methods use fixed sample counts, and the uniform reference keeps an
evenly spaced fixed count so it can match both budgets. The CSV records every
calibration trial and the reconstruction metrics for the chosen settings.
It reports actual retention for each method.

```bash
make
python -m experiments.compare_retention endomondoHR_chunks \
  --speed-scale 3.6 --hr-scale 10 --bout-speed 15 \
  --output experiments/results/endomondo_retention_20_80_full.csv
```

The runner draws a seeded calibration sample of up to 512 eligible workouts
across the input chunks, then streams through the directory to evaluate the
chosen settings on all eligible workouts. Pass a single chunk or add
`--max-workouts` for a smaller run. `--sport run` calibrates and measures
running workouts separately. The loader's five-hour limit applies here too.

### Run the staged Endomondo benchmark

The staged benchmark calibrates on a proportional sample across chunk and
sport, then scores all remaining eligible workouts at frozen settings. The
20% stage also runs original greedy with its importance weights set to one.
Run and verify that stage before the rest of the sweep.

```bash
python -m pip install -r experiments/benchmark-requirements.txt
make
python -m experiments.endomondo_benchmark endomondoHR_chunks --stage 20
python -m experiments.endomondo_benchmark endomondoHR_chunks --stage sweep
```

Use `--output-dir` for a separate run and keep it the same across stages.
The benchmark saves source checksums, settings, calibration IDs, Parquet
metrics, CSV summaries, and the retention curves. It keeps intermediate
chunk files in `_state` so a finished chunk can be reused on retry.

Pass `--sport run` or `--sport bike` to restrict both calibration and
evaluation to that sport. Keep the sport the same across stages. The default
output folder includes the sport name, so these runs can sit alongside the
mixed-sport run.

```bash
python -m experiments.endomondo_benchmark endomondoHR_chunks --sport run --stage 20
python -m experiments.endomondo_benchmark endomondoHR_chunks --sport run --stage sweep
```

Each original bout can match at most one reconstructed bout at interval IoU
of 0.5 or higher. Matched HR-response error uses the corresponding original
and reconstructed onsets. Coverage is the share of original bouts with
complete HR windows that also have a match with complete windows. Paired
HR-response differences use bouts shared by both methods. The 95% paired
intervals cluster by athlete, using the workout as the cluster when its
athlete ID is unavailable.

For the original four-baseline smoke run and the unit tests, use the commands
below. The test suite includes checks for missing samples, threshold
decisions, GPS corners at constant speed and HR, and exact `beta=0` behavior.

```bash
python -m experiments.legacy.baseline_smoke tuHR_chunks
python -m unittest discover -v
```

The native programs can also be called directly. Each takes an input file, an
output file, and the four error limits in altitude, HR, latitude, longitude
order. Input starts with the sample count and then has one space-separated
row per sample in timestamp, altitude, HR, latitude, longitude order. Use
`nan` for a missing value. Output has one zero-based retained index per line.
