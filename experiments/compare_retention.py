import argparse
from collections import Counter
from collections.abc import Callable
from contextlib import redirect_stdout
import csv
from dataclasses import dataclass
from functools import partial
import io
import json
from math import isfinite
from pathlib import Path
from random import Random
import sys

from algos import md_ltc_euclid, md_ltc_norm, per_channel_dltc
from algos._md_ltc import DEFAULT_EPSILON
from algos.speed_hr import DEFAULT_LAG_SECONDS, _SpeedHR
from algos.speed_hr_gps import DEFAULT_GPS_SCALE, _GPSRoute, _gps_weight
from loader import parse_workouts

from . import RESULTS_DIR
from .compare_speed_hr_gps import _ComparisonTotals, _match_retention, _measurement, _Workout


FIELDS = (
  'phase', 'selected', 'algorithm', 'target_retention', 'epsilon_multiplier', 'theta', 'beta', 'workouts',
  'input_samples', 'retained_samples', 'retention_fraction', 'retention_difference_pp', 'gps_position_mae_m',
  'speed_mae_recorded_units', 'hr_mae_bpm', 'bout_iou', 'hr_response_windows', 'hr_response_mae_bpm',
  'input', 'sport', 'calibration_workouts', 'seed', 'max_duration_hours', 'speed_scale', 'hr_scale_bpm',
  'lag_seconds', 'boost', 'gps_scale_m', 'bout_speed', 'min_bout_seconds',
)


@dataclass
class _Run:
  settings: dict
  select: Callable[[_Workout], list[int]]


def _eligible(chunks, args, phase):
  skipped = Counter()
  for number, path in enumerate(chunks, 1):
    print(f'{phase} [{number}/{len(chunks)}] {path.name}', file=sys.stderr, flush=True)
    with path.open(encoding='utf-8') as file:
      records = json.load(file)
    if not isinstance(records, list):
      raise ValueError(f'{path} must contain a JSON array of workouts')
    record_count = len(records)
    with redirect_stdout(io.StringIO()):
      workouts = parse_workouts(records)
    del records
    skipped['loader rejected'] += record_count - len(workouts)
    for data in workouts:
      if args.sport is not None and data.sport != args.sport:
        continue
      try:
        signals = _SpeedHR(data, args.speed_scale, args.hr_scale)
        if len(signals.times) < 2:
          raise ValueError('fewer than two samples')
        if signals.times[-1] > args.max_duration_hours * 3600:
          raise ValueError('duration above the configured limit')
        route = _GPSRoute(signals.times, data.coordinate)
      except (ValueError, TypeError) as error:
        skipped[str(error)] += 1
        continue
      yield data, signals, route
  for reason, count in sorted(skipped.items()):
    if count:
      print(f'{phase} skipped {count:,} workouts ({reason})', file=sys.stderr)


def _prepare(workout, args):
  data, signals, route = workout
  return _Workout(data, signals, route, signals.weights(args.lag_seconds, args.boost),
                  _measurement(data, signals.times, args))


def _sample(workouts, count, random):
  sample = []
  for index, workout in enumerate(workouts):
    if index < count:
      sample.append(workout)
    else:
      replacement = random.randrange(index + 1)
      if replacement < count:
        sample[replacement] = workout
  return sample


def _budget(n, rate):
  return max(2, round(n * rate))


def _even_indices(n, k):
  """Keep exactly k roughly equally spaced sample indices, including both ends."""
  return [(i * (n - 1) + (k - 1) // 2) // (k - 1) for i in range(k)]


def _greedy(workout, rate, gps_weight):
  k = _budget(len(workout.signals.times), rate)
  return workout.signals.greedy(k, workout.weights, workout.route, gps_weight)


def _threshold(workout, theta, gps_weight):
  return workout.signals.threshold(theta, workout.weights, workout.route, gps_weight)


def _baseline(workout, epsilon_multiplier, algorithm):
  return algorithm(workout.data, epsilon=tuple(epsilon_multiplier * limit for limit in DEFAULT_EPSILON))


def _calibrate(sample, args):
  counts = [len(workout.signals.times) for workout in sample]
  total_samples = sum(counts)
  gps_weight = _gps_weight(args.gps_beta, args.gps_scale)
  trials, runs = [], []
  for rate in args.retention:
    target = sum(_budget(n, rate) for n in counts)

    def tune(name, parameter, selector, low, high, **kwargs):
      tested = []
      chosen, _ = _match_retention(sample, target, partial(selector, **kwargs), low, high,
                                   on_trial=lambda value, kept: tested.append((value, kept)))
      settings = dict(algorithm=name, target_retention=rate)
      if 'gps_weight' in kwargs:
        settings['beta'] = args.gps_beta if kwargs['gps_weight'] else 0.0
      for value, kept in tested:
        retention = kept / total_samples
        trials.append(dict(
          settings, **{parameter: value}, phase='calibration', selected=int(value == chosen),
          workouts=len(sample), input_samples=total_samples, retained_samples=kept,
          retention_fraction=retention, retention_difference_pp=100 * (retention - rate),
        ))
      runs.append(_Run(dict(settings, **{parameter: chosen}), partial(selector, **kwargs, **{parameter: chosen})))
      actual = next(kept / total_samples for value, kept in tested if value == chosen)
      print(f'{rate:.0%} target | {name} | {parameter} {chosen:.7g} | calibration {actual:.2%}',
            file=sys.stderr, flush=True)

    for algorithm in (md_ltc_euclid, md_ltc_norm, per_channel_dltc):
      tune(algorithm.__name__, 'epsilon_multiplier', _baseline, 0.0, 1.0, algorithm=algorithm)

    def uniform(workout, rate):
      n = len(workout.signals.times)
      return _even_indices(n, _budget(n, rate))

    runs.append(_Run(dict(algorithm='uniform_fixed_count', target_retention=rate), partial(uniform, rate=rate)))
    for prefix, weight, beta in (('speed_hr', 0.0, 0.0), ('speed_hr_gps', gps_weight, args.gps_beta)):
      runs.append(_Run(dict(algorithm=f'{prefix}_greedy', target_retention=rate, beta=beta),
                       partial(_greedy, rate=rate, gps_weight=weight)))
      tune(f'{prefix}_threshold', 'theta', _threshold, -1.0, 1.0, gps_weight=weight)
  return trials, runs


def main():
  parser = argparse.ArgumentParser(description='Calibrate baselines and threshold selectors at matched retention rates.')
  parser.add_argument('source', type=Path, help='One JSON chunk or a directory of JSON chunks')
  parser.add_argument('--output', type=Path, default=RESULTS_DIR / 'retention_sweep.csv')
  parser.add_argument('--retention', type=float, nargs='+', default=[0.2, 0.8])
  parser.add_argument('--speed-scale', type=float, required=True)
  parser.add_argument('--hr-scale', type=float, default=10.0)
  parser.add_argument('--bout-speed', type=float, required=True)
  parser.add_argument('--min-bout-seconds', type=float, default=15.0)
  parser.add_argument('--lag-seconds', type=float, default=DEFAULT_LAG_SECONDS)
  parser.add_argument('--boost', type=float, default=1.0)
  parser.add_argument('--gps-beta', type=float, default=1.0)
  parser.add_argument('--gps-scale', type=float, default=DEFAULT_GPS_SCALE)
  parser.add_argument('--max-duration-hours', type=float, default=24.0)
  parser.add_argument('--sport', help='Restrict calibration and evaluation to one sport')
  parser.add_argument('--calibration-size', type=int, default=512)
  parser.add_argument('--max-workouts', type=int, help='Evaluate a random sample of at most this many eligible workouts')
  parser.add_argument('--seed', type=int, default=705)
  args = parser.parse_args()
  if args.calibration_size < 1 or (args.max_workouts is not None and args.max_workouts < 1):
    parser.error('workout counts must be positive')
  if any(not 0 < rate <= 1 for rate in args.retention):
    parser.error('retention targets must be in (0, 1]')
  args.retention = sorted(set(args.retention))
  for name in ('speed_scale', 'hr_scale', 'min_bout_seconds', 'max_duration_hours'):
    value = getattr(args, name)
    if not isfinite(value) or value <= 0:
      parser.error(f'{name} must be finite and positive')
  for name in ('bout_speed', 'boost', 'lag_seconds'):
    value = getattr(args, name)
    if not isfinite(value) or value < 0:
      parser.error(f'{name} must be finite and nonnegative')
  try:
    _gps_weight(args.gps_beta, args.gps_scale)
  except ValueError as error:
    parser.error(str(error))

  source = args.source
  chunks = [source] if source.is_file() else sorted(
    path for path in source.glob('*') if path.is_file() and path.suffix.lower() == '.json'
  )
  if not chunks:
    parser.error(f'no JSON chunks found at {source}')
  if args.output.exists() or args.output.is_symlink():
    parser.error(f'output already exists at {args.output}')

  random = Random(args.seed)
  raw_sample = _sample(_eligible(chunks, args, 'Scan'), args.max_workouts or args.calibration_size, random)
  if not raw_sample:
    parser.error('no eligible workouts with complete speed, HR, and GPS')
  sampled = [_prepare(workout, args) for workout in raw_sample]
  calibration = random.sample(sampled, min(args.calibration_size, len(sampled)))
  del raw_sample
  trials, runs = _calibrate(calibration, args)
  metadata = dict(
    input=str(source), sport=args.sport or 'all', calibration_workouts=len(calibration), seed=args.seed,
    max_duration_hours=args.max_duration_hours, speed_scale=args.speed_scale, hr_scale_bpm=args.hr_scale,
    lag_seconds=args.lag_seconds, boost=args.boost, gps_scale_m=args.gps_scale, bout_speed=args.bout_speed,
    min_bout_seconds=args.min_bout_seconds,
  )
  args.output.parent.mkdir(parents=True, exist_ok=True)
  with args.output.open('x', newline='', encoding='utf-8') as out:
    writer = csv.DictWriter(out, fieldnames=FIELDS)
    writer.writeheader()
    writer.writerows(dict(metadata, **trial) for trial in trials)
    out.flush()
    evaluation = sampled if args.max_workouts is not None else (
      _prepare(workout, args) for workout in _eligible(chunks, args, 'Evaluate')
    )
    totals = [_ComparisonTotals() for _ in runs]
    for workout in evaluation:
      for run, aggregate in zip(runs, totals):
        aggregate.add(workout, run.select(workout), run.settings['algorithm'])

    for run, aggregate in zip(runs, totals):
      result = aggregate.row(**metadata, **run.settings, phase='evaluation', selected=1)
      result['retention_difference_pp'] = 100 * (result['retention_fraction'] - result['target_retention'])
      writer.writerow(result)
  print(f'Wrote {len(trials)} calibration trials and {len(runs)} evaluation rows to {args.output}')


if __name__ == '__main__':
  main()
