import argparse
from collections import Counter
from contextlib import redirect_stdout
import csv
import io
import json
from math import isfinite
from pathlib import Path
from subprocess import CalledProcessError
import sys
from time import perf_counter

import algos
from algos._md_ltc import DEFAULT_EPSILON
from algos.speed_hr import DEFAULT_LAG_SECONDS, _SpeedHR
from algos.speed_hr_gps import DEFAULT_GPS_SCALE, _GPSRoute, _gps_weight
from loader import parse_workouts

from . import RESULTS_DIR
from .compare_speed_hr import _Totals
from .compare_speed_hr_gps import _measurement, _position_and_signal_error


NATIVE_BASELINES = ('md_ltc_euclid', 'md_ltc_norm')
EPSILON_ALGORITHMS = (*NATIVE_BASELINES, 'per_channel_dltc')
FIELDS = (
  'chunk', 'record_index', 'workout_id', 'sport', 'algorithm', 'status', 'reason',
  'input_samples', 'retained_samples', 'retention_fraction', 'runtime_ms',
  'epsilon_multiplier', 'step', 'k', 'theta', 'speed_scale', 'hr_scale_bpm',
  'lag_seconds', 'boost', 'gps_scale_m', 'beta', 'bout_speed', 'min_bout_seconds',
  'metrics_unavailable_reason', 'duration_seconds', 'gps_position_mae_m',
  'speed_mae_recorded_units', 'hr_mae_bpm', 'bout_intersection_seconds',
  'bout_union_seconds', 'bout_iou', 'hr_response_windows', 'hr_response_mae_bpm',
)


def _scores(measurement, route, kept):
  times, onsets, args = measurement[0], measurement[5], measurement[-1]
  duration = times[-1] - times[0]
  gps, speed, hr = _position_and_signal_error(measurement, route, kept)
  result = dict(duration_seconds=duration, gps_position_mae_m=gps / duration,
                speed_mae_recorded_units=speed / duration, hr_mae_bpm=hr / duration)
  if args.bout_speed is not None:
    totals = _Totals()
    totals.add(kept, *measurement)
    result.update(
      bout_intersection_seconds=totals.overlap, bout_union_seconds=totals.union,
      bout_iou=totals.overlap / totals.union if totals.union else '',
      hr_response_windows=len(onsets), hr_response_mae_bpm=totals.hr_error / len(onsets) if onsets else '',
    )
  return result


def _workout_rows(workout, args, base):
  n = len(workout.timestamp)
  base = dict(base, input_samples=n)
  if args.bout_speed is not None:
    base.update(bout_speed=args.bout_speed, min_bout_seconds=args.min_bout_seconds)
  speed_issue = gps_issue = ''
  measurement = route = None
  try:
    signals = _SpeedHR(workout, args.speed_scale, args.hr_scale)
  except (TypeError, ValueError) as error:
    speed_issue = str(error)
  else:
    try:
      route = _GPSRoute(signals.times, workout.coordinate)
    except (TypeError, ValueError) as error:
      gps_issue = str(error)
    else:
      measurement = _measurement(workout, signals.times, args)

  for name in algos.__all__:
    row = dict(base, algorithm=name)
    kwargs = {}
    ineligible = ''
    if name in EPSILON_ALGORITHMS:
      multiplier = getattr(args, f'{name}_epsilon_multiplier')
      kwargs['epsilon'] = tuple(multiplier * limit for limit in DEFAULT_EPSILON)
      row['epsilon_multiplier'] = multiplier
    elif name == 'uniform':
      kwargs['step'] = row['step'] = args.uniform_step
    else:
      gps = name.startswith('speed_hr_gps_')
      kwargs.update(speed_scale=args.speed_scale, hr_scale=args.hr_scale, lag_seconds=args.lag_seconds,
                    boost=args.boost)
      row.update(speed_scale=args.speed_scale, hr_scale_bpm=args.hr_scale, lag_seconds=args.lag_seconds,
                 boost=args.boost)
      ineligible = speed_issue or (gps_issue if gps and args.gps_beta else '')
      if gps:
        kwargs.update(gps_scale=args.gps_scale, beta=args.gps_beta)
        row.update(gps_scale_m=args.gps_scale, beta=args.gps_beta)
      if name.endswith('_greedy'):
        kwargs['k'] = row['k'] = max(2, round(args.retention * n))
      else:
        kwargs['theta'] = row['theta'] = args.gps_theta if gps else args.theta

    if ineligible:
      yield dict(row, status='ineligible', reason=ineligible)
      continue
    try:
      started = perf_counter()
      kept = getattr(algos, name)(workout, **kwargs)
      elapsed_ms = (perf_counter() - started) * 1000
      if not kept or kept[0] != 0 or kept[-1] != n - 1 or any(a >= b for a, b in zip(kept, kept[1:])):
        raise ValueError('algorithm returned invalid retained indices')
      row.update(status='ok', retained_samples=len(kept), retention_fraction=len(kept) / n, runtime_ms=elapsed_ms)
      if args.include_indices:
        row['retained_indices'] = ' '.join(map(str, kept))
      if measurement is not None:
        row.update(_scores(measurement, route, kept))
      else:
        row['metrics_unavailable_reason'] = speed_issue or gps_issue
      yield row
    except (TypeError, ValueError, OSError, CalledProcessError) as error:
      yield dict(row, status='error', reason=str(error))


def _chunk_rows(path, args):
  try:
    with path.open(encoding='utf-8') as source:
      records = json.load(source)
    if not isinstance(records, list):
      raise ValueError('expected a JSON array of workouts')
  except (OSError, ValueError) as error:
    yield dict(chunk=path.name, status='chunk_error', reason=str(error))
    return

  for record_index, record in enumerate(records):
    base = dict(chunk=path.name, record_index=record_index)
    if isinstance(record, dict):
      base.update(workout_id=record.get('id', ''), sport=record.get('sport', ''))
    with redirect_stdout(io.StringIO()) as log:
      accepted = parse_workouts([record])
    if accepted:
      yield from _workout_rows(accepted[0], args, base)
    else:
      yield dict(base, status='loader_rejected', reason=log.getvalue().strip())


def main():
  parser = argparse.ArgumentParser(description='Run all downsampling algorithms on every JSON chunk in a directory.')
  parser.add_argument('directory', type=Path)
  parser.add_argument('--output', type=Path, default=RESULTS_DIR / 'all_algorithm_results.csv')
  parser.add_argument('--include-indices', action='store_true', help='Include space-separated retained indices')
  parser.add_argument('--retention', type=float, default=0.2, help='Target fraction for both greedy methods')
  parser.add_argument('--theta', type=float, default=1.0, help='Speed–HR threshold')
  parser.add_argument('--gps-theta', type=float, default=1.0, help='GPS-aware threshold')
  parser.add_argument('--uniform-step', type=int, default=5)
  parser.add_argument('--speed-scale', type=float, default=1.0)
  parser.add_argument('--hr-scale', type=float, default=10.0)
  parser.add_argument('--lag-seconds', type=float, default=DEFAULT_LAG_SECONDS)
  parser.add_argument('--boost', type=float, default=1.0)
  parser.add_argument('--gps-scale', type=float, default=DEFAULT_GPS_SCALE)
  parser.add_argument('--gps-beta', type=float, default=1.0)
  parser.add_argument('--bout-speed', type=float, help='Speed cutoff for bout and HR-response metrics')
  parser.add_argument('--min-bout-seconds', type=float, default=15.0)
  for name in EPSILON_ALGORITHMS:
    parser.add_argument(f'--{name.replace("_", "-")}-epsilon-multiplier', type=float, default=1.0)
  args = parser.parse_args()

  if not 0 < args.retention <= 1 or args.uniform_step < 1:
    parser.error('retention must be in (0, 1] and uniform step must be positive')
  for name in ('speed_scale', 'hr_scale', 'min_bout_seconds'):
    value = getattr(args, name)
    if not isfinite(value) or value <= 0:
      parser.error(f'--{name.replace("_", "-")} must be finite and positive')
  for name in ('lag_seconds', 'boost', 'bout_speed', *(f'{name}_epsilon_multiplier' for name in EPSILON_ALGORITHMS)):
    value = getattr(args, name)
    if value is not None and (not isfinite(value) or value < 0):
      parser.error(f'--{name.replace("_", "-")} must be finite and nonnegative')
  if not isfinite(args.theta) or not isfinite(args.gps_theta):
    parser.error('both thresholds must be finite')
  try:
    _gps_weight(args.gps_beta, args.gps_scale)
    chunks = sorted(path for path in args.directory.iterdir() if path.is_file() and path.suffix.lower() == '.json')
  except (ValueError, OSError) as error:
    parser.error(str(error))
  if not chunks:
    parser.error(f'no JSON chunks found in {args.directory}')
  for name in NATIVE_BASELINES:
    if not Path(algos.__file__).with_name(f'{name}_bin').is_file():
      parser.error(f'missing {name}_bin. Run make from the repository root')

  try:
    args.output.parent.mkdir(parents=True, exist_ok=True)
    out = args.output.open('x', newline='', encoding='utf-8')
  except OSError as error:
    parser.error(str(error))
  counts = Counter()
  with out:
    fields = (*FIELDS, 'retained_indices') if args.include_indices else FIELDS
    writer = csv.DictWriter(out, fieldnames=fields)
    writer.writeheader()
    for i, path in enumerate(chunks, 1):
      print(f'[{i}/{len(chunks)}] {path.name}', file=sys.stderr, flush=True)
      for row in _chunk_rows(path, args):
        writer.writerow(row)
        counts[row['status']] += 1
      out.flush()
  print(f'Wrote {sum(counts.values()):,} rows to {args.output} ({dict(counts)})')
  return bool(counts['error'] or counts['chunk_error'])


if __name__ == '__main__':
  sys.exit(main())
