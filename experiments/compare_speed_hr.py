import argparse
from collections import Counter
from dataclasses import dataclass
import json
from math import isfinite
from pathlib import Path

from algos.speed_hr import DEFAULT_LAG_SECONDS, WINDOW_SECONDS, _LinearIntegral, _SpeedHR
from loader import parse_workouts


def _bouts(times, speed, cutoff, minimum_duration):
  """Return intervals above the speed cutoff using linear crossings."""
  bouts = []
  start = times[0] if speed[0] >= cutoff else None
  for i in range(1, len(times)):
    before, after = speed[i - 1], speed[i]
    if (before >= cutoff) == (after >= cutoff):
      continue
    fraction = (cutoff - before) / (after - before)
    crossing = times[i - 1] + fraction * (times[i] - times[i - 1])
    if after >= cutoff:
      start = crossing
    else:
      if crossing - start >= minimum_duration:
        bouts.append((start, crossing))
      start = None
  if start is not None and times[-1] - start >= minimum_duration:
    bouts.append((start, times[-1]))
  return bouts


def _overlap(reference, reconstruction):
  overlap = 0.0
  i = j = 0
  while i < len(reference) and j < len(reconstruction):
    a, b = reference[i]
    c, d = reconstruction[j]
    overlap += max(0.0, min(b, d) - max(a, c))
    if b <= d:
      i += 1
    else:
      j += 1
  return overlap


def _hr_responses(times, hr, onsets, lag):
  if not onsets:
    return []
  integral = _LinearIntegral(times, hr)
  before = integral.at(onset - WINDOW_SECONDS for onset in onsets)
  at_onset = integral.at(onsets)
  response_start = integral.at(onset + lag for onset in onsets)
  response_end = integral.at(onset + lag + WINDOW_SECONDS for onset in onsets)
  return [
    ((after - delayed) - (at - baseline)) / WINDOW_SECONDS
    for baseline, at, delayed, after in zip(before, at_onset, response_start, response_end)
  ]


@dataclass
class _Totals:
  retained: int = 0
  overlap: float = 0.0
  union: float = 0.0
  hr_error: float = 0.0

  def add(self, retained, times, speed, hr, reference_bouts, reference_duration,
          onsets, reference_hr, args):
    self.retained += len(retained)
    kept_times = [times[i] for i in retained]
    kept_speed = [speed[i] for i in retained]
    kept_hr = [hr[i] for i in retained]

    reconstructed_bouts = _bouts(kept_times, kept_speed, args.bout_speed, args.min_bout_seconds)
    overlap = _overlap(reference_bouts, reconstructed_bouts)
    self.overlap += overlap
    self.union += reference_duration + sum(b - a for a, b in reconstructed_bouts) - overlap

    reconstructed_hr = _hr_responses(kept_times, kept_hr, onsets, args.lag_seconds)
    self.hr_error += sum(abs(a - b) for a, b in zip(reference_hr, reconstructed_hr))


def _compare(workouts, args):
  boosts = tuple(dict.fromkeys((args.boost, 0.0)))
  greedy = {(boost, rate): _Totals() for boost in boosts for rate in args.retention}
  threshold = {(boost, theta): _Totals() for boost in boosts for theta in args.theta}
  skipped = Counter()
  sample_count = workout_count = bout_count = onset_count = 0

  for workout in workouts:
    try:
      signals = _SpeedHR(workout, args.speed_scale, args.hr_scale)
    except ValueError as error:
      skipped[str(error)] += 1
      continue

    times, speed, hr = signals.times, workout.speed, workout.heart_rate
    n = len(times)
    workout_count += 1
    sample_count += n
    reference_bouts = _bouts(times, speed, args.bout_speed, args.min_bout_seconds)
    reference_duration = sum(b - a for a, b in reference_bouts)
    onsets = [
      a for a, _ in reference_bouts
      if a >= WINDOW_SECONDS and a + args.lag_seconds + WINDOW_SECONDS <= times[-1]
    ]
    reference_hr = _hr_responses(times, hr, onsets, args.lag_seconds)
    bout_count += len(reference_bouts)
    onset_count += len(onsets)
    measurement = (times, speed, hr, reference_bouts, reference_duration, onsets, reference_hr, args)

    for boost in boosts:
      weights = signals.weights(args.lag_seconds, boost)
      for rate in args.retention:
        k = max(2, round(rate * n))
        greedy[boost, rate].add(signals.greedy(k, weights), *measurement)
      for theta in args.theta:
        threshold[boost, theta].add(signals.threshold(theta, weights), *measurement)

  print(f'{workout_count} eligible workouts, {sample_count} samples, '
        f'{bout_count} reference bouts, {onset_count} with HR response windows')
  for reason, count in sorted(skipped.items()):
    print(f'Skipped {count} workouts ({reason})')
  if not sample_count:
    return False

  print('target,boost,method,theta,actual_retention,bout_iou,hr_response_mae_bpm')
  for rate in args.retention:
    for boost in boosts:
      fixed = greedy[boost, rate]
      theta = min(args.theta, key=lambda value: abs(threshold[boost, value].retained - fixed.retained))
      for method, parameter, totals in (
        ('greedy', '', fixed), ('threshold', f'{theta:g}', threshold[boost, theta]),
      ):
        retention = totals.retained / sample_count
        iou = f'{totals.overlap / totals.union:.6f}' if totals.union else 'n/a'
        mae = f'{totals.hr_error / onset_count:.6f}' if onset_count else 'n/a'
        print(f'{rate:g},{boost:g},{method},{parameter},{retention:.6f},{iou},{mae}')
  return True


def main():
  parser = argparse.ArgumentParser(description='Compare both speed–HR downsamplers on one JSON chunk.')
  parser.add_argument('chunk', type=Path)
  parser.add_argument('--speed-scale', type=float, required=True, help='Speed error scale in the input units')
  parser.add_argument('--hr-scale', type=float, required=True, help='Heart-rate error scale in bpm')
  parser.add_argument('--bout-speed', type=float, required=True, help='Bout cutoff in the input speed units')
  parser.add_argument('--min-bout-seconds', type=float, default=15.0)
  parser.add_argument('--lag-seconds', type=float, default=DEFAULT_LAG_SECONDS)
  parser.add_argument('--boost', type=float, default=1.0)
  parser.add_argument('--retention', type=float, nargs='+', default=[0.1, 0.2, 0.4, 0.6, 0.8])
  parser.add_argument('--theta', type=float, nargs='+', default=[-1.0, 0.0] + [10 ** (i / 5) for i in range(-35, 11)])
  args = parser.parse_args()

  for option in ('speed_scale', 'hr_scale', 'min_bout_seconds'):
    value = getattr(args, option)
    if not isfinite(value) or value <= 0:
      parser.error(f'--{option.replace("_", "-")} must be finite and positive')
  for option in ('bout_speed', 'lag_seconds', 'boost'):
    value = getattr(args, option)
    if not isfinite(value) or value < 0:
      parser.error(f'--{option.replace("_", "-")} must be finite and nonnegative')
  if any(not isfinite(theta) for theta in args.theta):
    parser.error('--theta requires finite values')
  if any(not 0 < rate <= 1 for rate in args.retention):
    parser.error('--retention requires fractions in (0, 1]')
  args.retention = sorted(set(args.retention))
  args.theta = sorted(set(args.theta))

  with args.chunk.open() as file:
    workouts = parse_workouts(json.load(file))
  if not _compare(workouts, args):
    parser.exit(1)


if __name__ == '__main__':
  main()
