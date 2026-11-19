# CSC705 Project

Fitness time-series compression experiments using Endomondo and University of Twente running data.

Run `python convert_tu.py` to convert the TCX files in `tu_dataset/Data` to
`tuHR_chunks/tuHR_0001.json`. Input and output paths are set at the bottom of
`convert_tu.py`.

Run `make` to build both MD-LTC executables. Set `chunk_dir` in
`main.py` to `./endomondoHR_chunks` or `./tuHR_chunks`, then run:

```powershell
python main.py
```

`md_ltc_norm(workout)` and `md_ltc_euclid(workout)` return zero-based indices
into the original workout. The default error limits are 1 m for altitude,
1 bpm for heart rate, and 0.00001 degrees each for latitude and longitude.
Pass an `epsilon` tuple in that order to change them. Samples with missing readings are kept. Missing
readings and duplicate or backward timestamps break the series.

The infinity-norm version checks each channel separately. The Euclidean
version divides each channel's error by its limit, then checks that the
sum of the squares of those scaled errors is at most 1. A zero limit
requires an exact match for that channel.

`per_channel_dltc(workout, epsilon=...)` uses the same default tolerances,
timestamp boundaries, and zero-based index format. It runs Direct Lightweight
Temporal Compression (DLTC) independently on altitude, heart rate, latitude,
and longitude, then returns the sorted union of the retained indices. The
tolerances apply to each channel's own DLTC segments. [Klus et al., 2021](https://doi.org/10.1109/LSENS.2021.3051809)

Each MD-LTC executable takes an input path, an output path, and the four error limits.
The input starts with the sample count, followed by space-separated rows of
timestamp, altitude, heart rate, latitude, and longitude. Use `nan` for missing
values. The output has one index per line.

Both datasets use the same JSON fields for workout ID, user ID, sport, altitude, heart rate, timestamps, latitude, and longitude. `loader.py` loads these into `Workout` objects.

The loader drops workouts when any core signal (altitude, heart rate, timestamp,
or coordinate) is more than 20% null, more than 2% of timestamp spacings are
non-positive, or more than 10% of positive spacings are over three times the
workout's median spacing. These defaults can be changed with
`WorkoutQualityCriteria`; pass `None` as the quality criteria to `parse_all` or
`parse_workouts` to disable filtering.

The TU conversion keeps all trackpoints in their original order, including duplicate timestamps. Missing readings become JSON `null` (Python `None`). Timestamps are Unix seconds, including fractional seconds where present.

`Workout` also has optional fields for distance, speed, cadence, power, lap numbers, and original timestamp strings (`timestamp_iso`). A field is `None` when absent from the record; missing readings within an array are also `None`. All arrays must have the same number of samples. IMU CSV files are not converted.

TU participant and session labels come from folder names because some filenames do not match. Workout IDs are `participant * 10 + session`, where session is 1 for 5K, 2 for END, and 3 for INT. IDs are unique within TU.
