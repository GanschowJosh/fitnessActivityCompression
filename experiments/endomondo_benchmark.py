import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import asdict
import fcntl
from hashlib import sha256
import json
from math import isfinite, sqrt
from multiprocessing import get_context
from pathlib import Path
import re
import sys

import matplotlib
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from algos import md_ltc_euclid, md_ltc_norm, per_channel_dltc
from algos._md_ltc import DEFAULT_EPSILON
from algos.speed_hr import _SpeedHR
from algos.speed_hr_gps import _GPSRoute, _gps_weight
from loader import DEFAULT_QUALITY_CRITERIA

from . import RESULTS_DIR
from .benchmark_cohort import build_cohort, calibration_ids, read_cache, sampled_workouts, save_json
from .benchmark_metrics import SCHEMA, WorkoutMetrics
from .compare_retention import _budget, _even_indices


BASELINES = {algorithm.__name__: algorithm for algorithm in (md_ltc_euclid, md_ltc_norm, per_channel_dltc)}
THRESHOLDS = ('speed_hr_threshold', 'speed_hr_gps_threshold')
FIXED = ('uniform_fixed_count', 'speed_hr_greedy', 'speed_hr_gps_greedy')
METHODS = (*FIXED, *THRESHOLDS, *BASELINES)
ABLATION = 'speed_hr_greedy_unweighted'
STAGES = {'20': (0.2,), 'sweep': (0.1, 0.4, 0.6, 0.8)}
CALIBRATION_FIELDS = ('method', 'target_retention', 'parameter', 'setting', 'selected', 'calibration_workouts',
                      'input_count', 'retained_count', 'achieved_retention')


def load_json(path):
  return json.loads(path.read_text(encoding='utf-8'))


def write_csv(path, columns, rows):
  temp = path.with_suffix('.tmp')
  with temp.open('w', newline='', encoding='utf-8') as file:
    writer = csv.DictWriter(file, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
  temp.replace(path)


def _source_digest(path):
  digest = sha256()
  with path.open('rb') as file:
    for block in iter(lambda: file.read(1024 * 1024), b''):
      digest.update(block)
  return digest.hexdigest()


def _selectors(data, args):
  signals = _SpeedHR(data, args.speed_scale, args.hr_scale)
  weights = signals.weights(args.lag_seconds, args.boost)
  route = _GPSRoute(signals.times, data.coordinate)
  return signals, weights, route


def _ltc(method, workout, parameter):
  return BASELINES[method](workout, epsilon=tuple(value * parameter for value in DEFAULT_EPSILON))


def _tune(task):
  method, workouts, args, targets, previous = task
  gps_weight = _gps_weight(args.gps_beta, args.gps_scale) if method == THRESHOLDS[1] else 0.0
  prepared = [_selectors(workout, args) for workout in workouts] if method in THRESHOLDS else ()
  sample_count = sum(len(workout.timestamp) for workout in workouts)
  observed = {float(setting): count for setting, count in previous.items()}

  def trial(setting):
    if setting not in observed:
      if method in THRESHOLDS:
        count = sum(len(signals.threshold(setting, weights, route, gps_weight))
                    for signals, weights, route in prepared)
      else:
        count = sum(len(_ltc(method, workout, setting)) for workout in workouts)
      observed[setting] = count
    return observed[setting]

  for initial in ((-1.0, 0.0, 1.0) if method in THRESHOLDS else (0.0, 1.0)):
    trial(initial)
  selected = {}
  for rate in targets:
    target = sum(_budget(len(workout.timestamp), rate) for workout in workouts)
    tolerance = max(1, sample_count * args.calibration_tolerance)
    for _ in range(40):
      best = min(observed, key=lambda setting: (abs(observed[setting] - target), setting))
      if abs(observed[best] - target) <= tolerance:
        break
      ranked = sorted(observed)
      brackets = [(lo, hi) for lo, hi in zip(ranked, ranked[1:])
                  if (observed[lo] - target) * (observed[hi] - target) < 0]
      if brackets:
        lo, hi = min(brackets, key=lambda pair: sum(abs(observed[p] - target) for p in pair))
        setting = sqrt(lo * hi) if lo > 0 else (lo + hi) / 2
      elif observed[ranked[-1]] > target:
        setting = 2 * ranked[-1]
      else:
        break
      if setting in observed:
        break
      trial(setting)
    selected[str(rate)] = min(observed, key=lambda setting: (abs(observed[setting] - target), setting))
  return method, observed, selected


def _calibrate(sample, args, targets, state, output):
  path = state / 'settings.json'
  data = load_json(path) if path.exists() else dict(observations={}, settings={})
  if not all(str(rate) in data['settings'] for rate in targets):
    targets = tuple(rate for rate in targets if str(rate) not in data['settings'])
    jobs = [(method, sample, args, targets, data['observations'].get(method, {}))
            for method in (*BASELINES, *THRESHOLDS)]
    with ProcessPoolExecutor(min(args.workers, len(jobs)), mp_context=get_context('spawn')) as workers:
      for method, observed, selected in workers.map(_tune, jobs):
        data['observations'][method] = {str(setting): count for setting, count in observed.items()}
        for rate, setting in selected.items():
          data['settings'].setdefault(rate, {})[method] = setting
          print(f'Calibrated {method} at {float(rate):.0%} with setting {setting:.9g}', flush=True)
    save_json(path, data)

  n = sum(len(workout.timestamp) for workout in sample)
  rows = []
  for rate, settings in sorted(data['settings'].items(), key=lambda entry: float(entry[0])):
    fixed_count = sum(_budget(len(workout.timestamp), float(rate)) for workout in sample)
    for method in (*METHODS, *((ABLATION,) if rate == '0.2' else ())):
      if method in settings:
        parameter = 'theta' if method in THRESHOLDS else 'epsilon_multiplier'
        trials = sorted((float(s), k) for s, k in data['observations'][method].items())
      else:
        parameter = 'fixed_count_fraction'
        trials = [(float(rate), fixed_count)]
      for setting, kept in trials:
        rows.append(dict(method=method, target_retention=float(rate), parameter=parameter, setting=setting,
                         selected=int(setting == settings.get(method, float(rate))), calibration_workouts=len(sample),
                         input_count=n, retained_count=kept, achieved_retention=kept / n))
  write_csv(output / 'calibration.csv', CALIBRATION_FIELDS, rows)
  save_json(output / 'frozen_settings.json', data['settings'])
  return data['settings']


def _evaluate_chunk(task):
  cache, fragment, settings, calibration_keys, args = task
  if fragment.is_file():
    return pq.ParquetFile(fragment).metadata.num_rows
  rows = []
  beta = _gps_weight(args.gps_beta, args.gps_scale)
  rates = sorted(map(float, settings))
  count = 0
  temp = fragment.with_suffix('.tmp')
  with pq.ParquetWriter(temp, SCHEMA, compression='zstd') as writer:
    for record in read_cache(cache):
      data = record.workout
      signals, weights, route = _selectors(data, args)
      metrics = WorkoutMetrics(signals.times, data.speed, data.heart_rate, route, args)
      budgets = {rate: _budget(len(signals.times), rate) for rate in rates}
      greedy = signals.greedy_budgets(budgets.values(), weights)
      gps_greedy = signals.greedy_budgets(budgets.values(), weights, route, beta)
      identity = record.identifiers()
      split = 'calibration' if record.key in calibration_keys else 'evaluation'
      for rate, budget in budgets.items():
        tuned = settings[str(rate)]
        selections = {
          'uniform_fixed_count': _even_indices(len(signals.times), budget),
          'speed_hr_greedy': greedy[budget],
          'speed_hr_gps_greedy': gps_greedy[budget],
          THRESHOLDS[0]: signals.threshold(tuned[THRESHOLDS[0]], weights),
          THRESHOLDS[1]: signals.threshold(tuned[THRESHOLDS[1]], weights, route, beta),
          **{name: _ltc(name, data, tuned[name]) for name in BASELINES},
        }
        if rate == 0.2:
          selections[ABLATION] = signals.greedy(budget, [1.0] * len(signals.times))
        for method, kept in selections.items():
          rows.append(dict(identity, split=split, method=method, target_retention=rate, **metrics.score(kept)))
      if len(rows) >= 4096:
        writer.write_table(pa.Table.from_pylist(rows, schema=SCHEMA))
        count += len(rows)
        rows.clear()
    if rows:
      writer.write_table(pa.Table.from_pylist(rows, schema=SCHEMA))
      count += len(rows)
  temp.replace(fragment)
  return count


def _evaluate(stage, settings, manifest, keys, state, args):
  rates = STAGES[stage]
  active = {str(rate): settings[str(rate)] for rate in rates}
  tasks = []
  for i, chunk in enumerate(manifest):
    fragment = state / f'per_{stage}_{i:03}.parquet'
    tasks.append((state / chunk['cache'], fragment, active, keys, args))
  rate_count = len(rates) * len(METHODS) + int(0.2 in rates)
  with ProcessPoolExecutor(args.workers, mp_context=get_context('spawn')) as workers:
    for chunk, count in zip(manifest, workers.map(_evaluate_chunk, tasks), strict=True):
      if count != chunk['eligible'] * rate_count:
        raise ValueError(f'wrong row count for {chunk["chunk"]}')
      print(f'Verified fragment {stage} {chunk["chunk"]} with {count:,} rows', flush=True)
  return [task[1] for task in tasks]


def _publish(output, parts):
  path = output / 'per_workout.parquet'
  temporary = path.with_suffix('.tmp')
  with pq.ParquetWriter(temporary, SCHEMA, compression='zstd') as writer:
    for fragment in parts:
      for batch in pq.ParquetFile(fragment).iter_batches(batch_size=32768):
        writer.write_batch(batch)
  count = pq.ParquetFile(temporary).metadata.num_rows
  expected = sum(pq.ParquetFile(part).metadata.num_rows for part in parts)
  if count != expected:
    raise ValueError('published Parquet row count does not match verified fragments')
  temporary.replace(path)
  return path


def _summarize(path, output, manifest, keys, targets):
  from .benchmark_summary import summarize

  summarize(path, output, manifest, keys, targets)


def _run(chunks, output, state, args):
  cohort = state / 'cohort.json'
  cached = cohort.exists()
  manifest = load_json(cohort) if cached else build_cohort(chunks, state, args)
  if [chunk['chunk'] for chunk in manifest] != [path.name for path in chunks] or any(
    path.stat().st_size != chunk['size_bytes'] for path, chunk in zip(chunks, manifest)
  ):
    raise ValueError('input chunks differ from the prepared cohort. Use a fresh output folder.')
  if cached and any(_source_digest(path) != chunk['sha256'] for path, chunk in zip(chunks, manifest)):
    raise ValueError('input checksums differ from the prepared cohort. Use a fresh output folder.')
  if any(chunk.get('sport_filter') != args.sport for chunk in manifest):
    raise ValueError('the prepared cohort has a different sport filter. Use a fresh output folder.')
  save_json(cohort, manifest)
  config_path = output / 'run_config.json'
  config = {key: value for key, value in vars(args).items() if key not in ('source', 'output_dir', 'stage', 'workers')}
  config.update(source=str(args.source.resolve()), stages=STAGES, default_epsilon=DEFAULT_EPSILON,
                loader=asdict(DEFAULT_QUALITY_CRITERIA), chunks=manifest,
                python=sys.version.split()[0], numpy=np.__version__, pyarrow=pa.__version__, matplotlib=matplotlib.__version__,
                method_settings={'ablation': 'identical original greedy with all importance weights set to 1',
                                 'calibration': 'proportional allocation by chunk and sport, SHA-256 seeded selection',
                                 'bout_matching': 'one-to-one maximum-IoU-first with deterministic index ties',
                                 'hr_response': 'matched bouts with complete windows anchored at each bout onset',
                                 'confidence_intervals': '95% paired athlete-cluster delta-method intervals'})
  # Normalize tuple-valued settings for comparison with the saved JSON.
  config = json.loads(json.dumps(config))
  if config_path.exists() and load_json(config_path) != config:
    raise ValueError('benchmark settings changed. Use a fresh output folder.')
  save_json(config_path, config)
  ids_path = output / 'calibration_ids.csv'
  ids = calibration_ids(manifest, state, args.calibration_size, args.seed)
  write_csv(ids_path, ('chunk', 'record_index', 'sport', 'workout_id', 'athlete_id'), ids)
  keys = {(row['chunk'], row['record_index']) for row in ids}
  sample = list(sampled_workouts(manifest, state, ids))
  if len(sample) != len(keys):
    raise ValueError('calibration records do not align with the cached cohort')
  print(f'Calibration {len(keys):,} | primary evaluation {sum(x["eligible"] for x in manifest) - len(keys):,}', flush=True)

  parts = []
  marker = state / 'verified_20.json'
  verified_outputs = marker.exists() and all((output / name).is_file() for name in (
    'calibration.csv', 'per_workout.parquet', 'results_20pct.csv',
  ))
  if args.stage in ('20', 'all') and not verified_outputs:
    settings = _calibrate(sample, args, STAGES['20'], state, output)
    parts = _evaluate('20', settings, manifest, keys, state, args)
    path = _publish(output, parts)
    _summarize(path, output, manifest, keys, STAGES['20'])
    save_json(marker, {'parts': [part.name for part in parts]})
    print('Verified 20% outputs and the original-greedy weighting ablation', flush=True)
  elif args.stage == '20':
    print('The verified 20% stage is already available', flush=True)
  if args.stage in ('sweep', 'all'):
    if not marker.exists():
      raise ValueError('run and verify the 20% stage before starting the sweep')
    parts = [state / name for name in load_json(marker)['parts']]
    settings = _calibrate(sample, args, STAGES['sweep'], state, output)
    parts += _evaluate('sweep', settings, manifest, keys, state, args)
    path = _publish(output, parts)
    _summarize(path, output, manifest, keys, tuple(sorted((*STAGES['20'], *STAGES['sweep']))))
    print(f'Verified all five retention targets in {output}', flush=True)


def main():
  parser = argparse.ArgumentParser(description='Run the staged Endomondo matched-retention benchmark.')
  parser.add_argument('source', type=Path)
  parser.add_argument('--output-dir', type=Path, help='Override the default benchmark folder for this sport')
  parser.add_argument('--stage', choices=['20', 'sweep', 'all'], default='all')
  parser.add_argument('--workers', type=int, default=6)
  parser.add_argument('--calibration-size', type=int, default=768)
  parser.add_argument('--seed', type=int, default=705)
  parser.add_argument('--sport', help='Calibrate and evaluate only this sport, for example run or bike')
  parser.add_argument('--speed-scale', type=float, default=3.6)
  parser.add_argument('--hr-scale', type=float, default=10.0)
  parser.add_argument('--gps-scale', type=float, default=10.0)
  parser.add_argument('--gps-beta', type=float, default=1.0)
  parser.add_argument('--boost', type=float, default=1.0)
  parser.add_argument('--lag-seconds', type=float, default=20.0)
  parser.add_argument('--bout-speed', type=float, default=15.0)
  parser.add_argument('--min-bout-seconds', type=float, default=15.0)
  parser.add_argument('--bout-match-iou', type=float, default=0.5)
  parser.add_argument('--calibration-tolerance', type=float, default=0.001)
  args = parser.parse_args()
  if args.sport is not None:
    args.sport = args.sport.strip().casefold()
    sport_slug = re.sub(r'[^a-z0-9]+', '_', args.sport).strip('_')
    if not sport_slug:
      parser.error('--sport must contain a sport name')
  if args.workers < 1 or args.calibration_size < 1:
    parser.error('workers and calibration size must be positive')
  if not 0 < args.bout_match_iou <= 1 or not 0 < args.calibration_tolerance < 1:
    parser.error('bout match threshold must be in (0, 1] and calibration tolerance in (0, 1)')
  for name in ('speed_scale', 'hr_scale', 'min_bout_seconds', 'boost'):
    if not isfinite(getattr(args, name)) or getattr(args, name) <= 0:
      parser.error(f'{name} must be finite and positive')
  for name in ('bout_speed', 'lag_seconds'):
    if not isfinite(getattr(args, name)) or getattr(args, name) < 0:
      parser.error(f'{name} must be finite and nonnegative')
  _gps_weight(args.gps_beta, args.gps_scale)
  chunks = [args.source] if args.source.is_file() else sorted(args.source.glob('*.json'))
  if not chunks:
    parser.error(f'no JSON chunks at {args.source}')
  default_folder = 'endomondo_matched_retention'
  if args.sport is not None:
    default_folder += f'_{sport_slug}'
  output = (args.output_dir or RESULTS_DIR / default_folder).resolve()
  state = output / '_state'
  state.mkdir(parents=True, exist_ok=True)
  with (state / 'run.lock').open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    _run(chunks, output, state, args)


if __name__ == '__main__':
  main()
