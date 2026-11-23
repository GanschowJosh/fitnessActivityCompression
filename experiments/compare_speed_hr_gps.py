import argparse
from collections import Counter
from contextlib import redirect_stdout
import csv
from dataclasses import dataclass, field
import json
from math import hypot, isfinite, sqrt
from pathlib import Path
import sys

from algos import md_ltc_euclid, md_ltc_norm, per_channel_dltc, uniform
from algos._md_ltc import DEFAULT_EPSILON
from algos.speed_hr import DEFAULT_LAG_SECONDS, WINDOW_SECONDS, _SpeedHR
from algos.speed_hr_gps import DEFAULT_GPS_SCALE, _GPSRoute, _gps_weight
from loader import Workout, parse_workouts

from . import RESULTS_DIR
from .compare_speed_hr import _Totals, _bouts, _hr_responses


@dataclass
class _Workout:
  data: Workout
  signals: _SpeedHR
  route: _GPSRoute
  weights: list[float]
  measurement: tuple


def _measurement(data, times, args):
  speed, hr = data.speed, data.heart_rate
  bouts = _bouts(times, speed, args.bout_speed, args.min_bout_seconds) if args.bout_speed is not None else []
  duration = sum(end - start for start, end in bouts)
  onsets = [start for start, _ in bouts
            if start >= WINDOW_SECONDS and start + args.lag_seconds + WINDOW_SECONDS <= times[-1]]
  response = _hr_responses(times, hr, onsets, args.lag_seconds)
  return times, speed, hr, bouts, duration, onsets, response, args


def _prepare(workouts, args):
  eligible, skipped = [], Counter()
  for data in workouts:
    try:
      signals = _SpeedHR(data, args.speed_scale, args.hr_scale)
      route = _GPSRoute(signals.times, data.coordinate)
    except ValueError as error:
      skipped[str(error)] += 1
      continue
    if len(signals.times) < 2:
      skipped['fewer than two samples'] += 1
      continue
    weights = signals.weights(args.lag_seconds, args.boost)
    eligible.append(_Workout(data, signals, route, weights, _measurement(data, signals.times, args)))
  for reason, count in sorted(skipped.items()):
    print(f'Skipped {count} workouts ({reason})', file=sys.stderr)
  return eligible


def _match_retention(workouts, target_count, selector, low, high, *, on_trial=None):
  """Bracket the sample budget and return the closest setting actually tested."""
  best_distance = float('inf')
  best = None
  tolerance = max(1, 0.001 * sum(len(workout.signals.times) for workout in workouts))

  def evaluate(setting):
    nonlocal best_distance, best
    kept = [selector(workout, setting) for workout in workouts]
    count = sum(map(len, kept))
    if on_trial is not None:
      on_trial(setting, count)
    distance = abs(count - target_count)
    if distance < best_distance:
      best_distance = distance
      best = setting, kept
    return count

  low_count, high_count = evaluate(low), evaluate(high)
  for _ in range(24):
    if best_distance <= tolerance or high_count <= target_count or low_count <= target_count:
      break
    low, low_count = high, high_count
    high *= 2
    high_count = evaluate(high)

  for _ in range(14):
    if best_distance <= tolerance or not low_count > target_count > high_count:
      break
    setting = sqrt(low * high) if low > 0 else (low + high) / 2
    count = evaluate(setting)
    if count > target_count:
      low, low_count = setting, count
    else:
      high, high_count = setting, count
  return best


def _uniform_stride(budget, counts):
  def retained(step):
    return sum(2 + (count - 2) // step for count in counts)

  low, high = 1, max(counts)
  while low < high:
    middle = (low + high) // 2
    if retained(middle) > budget:
      low = middle + 1
    else:
      high = middle
  return min((max(1, low - 1), low), key=lambda step: abs(retained(step) - budget))


def _position_and_signal_error(measurement, route, retained):
  """Time-weighted absolute errors at the original sample timestamps."""
  times, speed, hr = measurement[:3]
  east, north = route.east, route.north
  gps_error = speed_error = hr_error = 0.0
  for left, right in zip(retained, retained[1:]):
    elapsed = times[right] - times[left]
    for i in range(left + 1, right):
      fraction = (times[i] - times[left]) / elapsed
      spacing = (times[i + 1] - times[i - 1]) / 2
      dx = fraction * (east[right] - east[left]) - (east[i] - east[left])
      dy = fraction * (north[right] - north[left]) - (north[i] - north[left])
      dv = fraction * (speed[right] - speed[left]) - (speed[i] - speed[left])
      dh = fraction * (hr[right] - hr[left]) - (hr[i] - hr[left])
      gps_error += spacing * hypot(dx, dy)
      speed_error += spacing * abs(dv)
      hr_error += spacing * abs(dh)
  return gps_error, speed_error, hr_error


@dataclass
class _ComparisonTotals:
  bouts: _Totals = field(default_factory=_Totals)
  workouts: int = 0
  samples: int = 0
  onsets: int = 0
  duration: float = 0.0
  gps_error: float = 0.0
  speed_error: float = 0.0
  sample_hr_error: float = 0.0

  def add(self, workout, kept, algorithm):
    times = workout.signals.times
    if not kept or kept[0] != 0 or kept[-1] != len(times) - 1 or any(
      a >= b for a, b in zip(kept, kept[1:])
    ):
      raise ValueError(f'{algorithm} returned invalid indices for workout {workout.data.workout_id}')
    self.bouts.add(kept, *workout.measurement)
    self.workouts += 1
    self.samples += len(times)
    self.onsets += len(workout.measurement[5])
    self.duration += times[-1] - times[0]
    gps, speed, hr = _position_and_signal_error(workout.measurement, workout.route, kept)
    self.gps_error += gps
    self.speed_error += speed
    self.sample_hr_error += hr

  def row(self, **settings):
    total = self.bouts
    return dict(
      **settings, workouts=self.workouts, input_samples=self.samples, retained_samples=total.retained,
      retention_fraction=total.retained / self.samples, gps_position_mae_m=self.gps_error / self.duration,
      speed_mae_recorded_units=self.speed_error / self.duration, hr_mae_bpm=self.sample_hr_error / self.duration,
      bout_iou=total.overlap / total.union if total.union else '', hr_response_windows=self.onsets,
      hr_response_mae_bpm=total.hr_error / self.onsets if self.onsets else '',
    )


def _measure(workouts, results, **settings):
  totals = _ComparisonTotals()
  for workout, kept in zip(workouts, results, strict=True):
    totals.add(workout, kept, settings['algorithm'])
  return totals.row(**settings)


def _compare(workouts, args):
  counts = [len(workout.signals.times) for workout in workouts]
  budget = [max(2, round(args.retention * count)) for count in counts]
  target_count = sum(budget)
  metadata = dict(chunk=args.chunk.name, sport=args.sport or 'all', target_retention=args.retention,
                  speed_scale=args.speed_scale, hr_scale_bpm=args.hr_scale, gps_scale_m=args.gps_scale,
                  lag_seconds=args.lag_seconds, boost=args.boost, bout_speed=args.bout_speed,
                  min_bout_seconds=args.min_bout_seconds)

  for beta in args.beta:
    gps_weight = _gps_weight(beta, args.gps_scale)
    greedy = [workout.signals.greedy(k, workout.weights, workout.route, gps_weight)
              for workout, k in zip(workouts, budget)]
    yield _measure(workouts, greedy, **metadata, algorithm='speed_hr_greedy', beta=beta)

    def threshold(workout, theta):
      return workout.signals.threshold(theta, workout.weights, workout.route, gps_weight)

    theta, selected = _match_retention(workouts, target_count, threshold, -1.0, 1.0)
    yield _measure(workouts, selected, **metadata, algorithm='speed_hr_threshold', beta=beta, theta=theta)
    print(f'beta={beta:g}: tested both methods, matched threshold at {theta:.6g}', file=sys.stderr)

  step = _uniform_stride(target_count, counts)
  kept = [uniform(workout.data, step) for workout in workouts]
  yield _measure(workouts, kept, **metadata, algorithm='uniform', step=step)

  for algo in (md_ltc_euclid, md_ltc_norm, per_channel_dltc):
    def baseline(workout, factor):
      return algo(workout.data, epsilon=tuple(factor * limit for limit in DEFAULT_EPSILON))

    factor, kept = _match_retention(workouts, target_count, baseline, 0.0, 32.0)
    yield _measure(workouts, kept, **metadata, algorithm=algo.__name__, epsilon_multiplier=factor)
    print(f'{algo.__name__}: matched retention at epsilon × {factor:.6g}', file=sys.stderr)


def main():
  parser = argparse.ArgumentParser(description='Compare GPS-aware speed–HR sampling at matched retention.')
  parser.add_argument('chunk', type=Path)
  parser.add_argument('--speed-scale', type=float, required=True)
  parser.add_argument('--hr-scale', type=float, required=True)
  parser.add_argument('--bout-speed', type=float, required=True)
  parser.add_argument('--gps-scale', type=float, default=DEFAULT_GPS_SCALE)
  parser.add_argument('--beta', nargs='+', type=float, default=[0, 0.01, 0.03, 0.1, 0.3, 1, 3, 10])
  parser.add_argument('--retention', type=float, default=0.2)
  parser.add_argument('--lag-seconds', type=float, default=DEFAULT_LAG_SECONDS)
  parser.add_argument('--min-bout-seconds', type=float, default=15.0)
  parser.add_argument('--boost', type=float, default=1.0)
  parser.add_argument('--sport', help='Match retention within one sport, such as run or bike')
  parser.add_argument('--output', type=Path, default=RESULTS_DIR / 'gps_extension_run.csv')
  args = parser.parse_args()
  for name in ('speed_scale', 'hr_scale', 'min_bout_seconds'):
    value = getattr(args, name)
    if not isfinite(value) or value <= 0:
      parser.error(f'--{name.replace("_", "-")} must be finite and positive')
  for name in ('bout_speed', 'lag_seconds', 'boost'):
    value = getattr(args, name)
    if not isfinite(value) or value < 0:
      parser.error(f'--{name.replace("_", "-")} must be finite and nonnegative')
  if not 0 < args.retention <= 1:
    parser.error('--retention must be in (0, 1]')
  args.beta = sorted(set([0.0, *args.beta]))
  try:
    for beta in args.beta:
      _gps_weight(beta, args.gps_scale)
  except ValueError as error:
    parser.error(str(error))
  if args.output.exists() or args.output.is_symlink():
    parser.error(f'output already exists: {args.output}')

  with args.chunk.open() as source, redirect_stdout(sys.stderr):
    workouts = parse_workouts(json.load(source))
  eligible = _prepare((workout for workout in workouts if args.sport is None or workout.sport == args.sport), args)
  if not eligible:
    parser.error('no eligible workouts with complete speed, HR, and GPS')
  print(f'Comparing {len(eligible)} eligible workouts', file=sys.stderr)
  rows = list(_compare(eligible, args))
  fields = list(rows[0]) + ['theta', 'step', 'epsilon_multiplier']
  args.output.parent.mkdir(parents=True, exist_ok=True)
  with args.output.open('x', newline='', encoding='utf-8') as out:
    writer = csv.DictWriter(out, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
  print(f'Wrote {len(rows)} comparison rows to {args.output}')


if __name__ == '__main__':
  main()
