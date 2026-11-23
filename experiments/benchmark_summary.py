from collections import defaultdict
from itertools import groupby
from math import isfinite, sqrt

import numpy as np
import pyarrow.parquet as pq

from loader import DEFAULT_QUALITY_CRITERIA

from .endomondo_benchmark import ABLATION, METHODS, write_csv


TOTAL_FIELDS = (
  'input_count', 'retained_count', 'duration_seconds', 'gps_weighted_abs_error',
  'speed_weighted_abs_error', 'hr_weighted_abs_error', 'bout_intersection_seconds', 'bout_union_seconds',
  'original_bout_count', 'detected_bout_count', 'matched_bout_count', 'hr_response_eligible_count',
  'hr_response_match_count', 'hr_response_abs_error_sum_bpm',
)
RATIOS = (
  ('achieved_retention', 'retained_count', 'input_count'),
  ('gps_mae_m', 'gps_weighted_abs_error', 'duration_seconds'),
  ('speed_mae', 'speed_weighted_abs_error', 'duration_seconds'),
  ('hr_mae_bpm', 'hr_weighted_abs_error', 'duration_seconds'),
  ('bout_overlap', 'bout_intersection_seconds', 'bout_union_seconds'),
  ('hr_response_match_coverage', 'hr_response_match_count', 'hr_response_eligible_count'),
  ('hr_response_mae_bpm', 'hr_response_abs_error_sum_bpm', 'hr_response_match_count'),
)
SUMMARY_FIELDS = ('scope', 'sport', 'method', 'target_retention', 'workouts', *TOTAL_FIELDS,
                  *(name for name, _, _ in RATIOS))
PAIR_FIELDS = ('row_type', 'reference_method', 'reference_achieved_retention', 'metric', 'paired_workouts', 'clusters', 'paired_hr_bouts',
               'difference', 'ci_95_low', 'ci_95_high')
REFERENCES = ('uniform_fixed_count', 'md_ltc_euclid')
ROW_FIELDS = ('chunk', 'record_index', 'athlete_id', 'sport', 'split', 'method', 'target_retention',
              *TOTAL_FIELDS, 'hr_response_matches')
METHOD_LABELS = ('Uniform', 'Original greedy', 'GPS greedy', 'Original threshold', 'GPS threshold',
                 'MD-LTC Euclidean', 'MD-LTC infinity norm', 'Per-channel DLTC')


class _Paired:
  def __init__(self):
    self.clusters = defaultdict(lambda: np.zeros((len(RATIOS), 4)))
    self.counts = np.zeros(len(RATIOS), dtype=int)

  def add(self, athlete, left, right, left_response, right_response):
    differences = [(left[num], left[den], right[num], right[den]) for _, num, den in RATIOS[:-1]]
    common = sorted(left_response.keys() & right_response.keys())
    differences.append((sum(left_response[i] for i in common), len(common),
                        sum(right_response[i] for i in common), len(common)))
    values = np.asarray(differences)
    self.clusters[athlete] += values
    self.counts += (values[:, 1] + values[:, 3]) > 0

  def rows(self, **settings):
    values = np.asarray(list(self.clusters.values()))
    for i, (metric, _, _) in enumerate(RATIOS):
      clusters = values[:, i, :]
      clusters = clusters[(clusters[:, 1] + clusters[:, 3]) > 0]
      n = len(clusters)
      a, wa, b, wb = clusters.sum(axis=0)
      diff = lo = hi = None
      if wa > 0 and wb > 0:
        first, second = a / wa, b / wb
        diff = float(first - second)
        if n > 1:
          influence = (clusters[:, 0] - first * clusters[:, 1]) / wa - (clusters[:, 2] - second * clusters[:, 3]) / wb
          interval = 1.95996398454 * sqrt(n / (n - 1) * float(np.dot(influence, influence)))
          lo, hi = diff - interval, diff + interval
      yield dict(**settings, row_type='paired_difference', metric=metric, paired_workouts=int(self.counts[i]),
                 clusters=n, paired_hr_bouts=int(wa) if metric == 'hr_response_mae_bpm' else '',
                 difference=diff, ci_95_low=lo, ci_95_high=hi)


def _verify_group(key, rows, calibration_keys):
  chunk, record, target = key
  expected = {*METHODS, *((ABLATION,) if target == 0.2 else ())}
  methods = {row['method']: row for row in rows}
  if len(rows) != len(expected) or set(methods) != expected:
    raise ValueError(f'methods for {key} do not match the protocol')
  expected_split = 'calibration' if (chunk, record) in calibration_keys else 'evaluation'
  first = rows[0]
  for row in rows:
    if row['split'] != expected_split or any(row[name] != first[name] for name in (
      'sport', 'athlete_id', 'input_count', 'duration_seconds', 'original_bout_count', 'hr_response_eligible_count',
    )):
      raise ValueError(f'rows for {key} do not share the same split and inputs')
    duration = row['duration_seconds']
    if not 2 <= row['retained_count'] <= row['input_count'] or not 0 < duration <= DEFAULT_QUALITY_CRITERIA.max_duration_seconds:
      raise ValueError(f'invalid retained count or duration for {key}')
    if not 0 <= row['hr_response_match_count'] <= min(row['matched_bout_count'], row['hr_response_eligible_count']):
      raise ValueError(f'invalid response match count for {key}')
    if row['matched_bout_count'] > min(row['original_bout_count'], row['detected_bout_count']) or (
      row['bout_intersection_seconds'] > row['bout_union_seconds'] + 1e-9
    ):
      raise ValueError(f'invalid bout overlap or pairs for {key}')
    if len(row['hr_response_matches']) != row['hr_response_match_count'] or any(
      not isfinite(row[name]) or row[name] < 0 for name in TOTAL_FIELDS
    ):
      raise ValueError(f'invalid metric weights or denominators for {key}')
  fixed = [methods[name]['retained_count'] for name in expected if 'greedy' in name or name == METHODS[0]]
  if len(set(fixed)) != 1:
    raise ValueError(f'fixed-count selectors disagree for {key}')
  return methods, expected_split


def _collect(parquet, manifest, keys, targets):
  expected_counts = {chunk['chunk']: chunk['eligible'] for chunk in manifest}
  seen = defaultdict(set)
  calibration_seen = defaultdict(set)
  counts = defaultdict(int)
  totals = defaultdict(lambda: np.zeros(len(TOTAL_FIELDS)))
  paired = defaultdict(_Paired)
  file = pq.ParquetFile(parquet)
  stream = (row for batch in file.iter_batches(columns=ROW_FIELDS, batch_size=16384) for row in batch.to_pylist())
  for key, items in groupby(stream, key=lambda row: (row['chunk'], row['record_index'], row['target_retention'])):
    chunk, index, target = key
    if target not in targets or index in seen[chunk, target]:
      raise ValueError(f'unexpected or duplicate workout and rate {key}')
    seen[chunk, target].add(index)
    rows, split = _verify_group(key, list(items), keys)
    if split != 'evaluation':
      calibration_seen[target].add((chunk, index))
      continue

    first = rows[METHODS[0]]
    scopes = (('pooled', ''), ('sport', first['sport']))
    for method, row in rows.items():
      values = np.asarray([row[field] for field in TOTAL_FIELDS])
      for scope in scopes:
        counts[target, scope, method] += 1
        totals[target, scope, method] += values
    if target == 0.2:
      responses = {name: {match['original_bout_index']: match['abs_error_bpm'] for match in row['hr_response_matches']}
                   for name, row in rows.items()}
      athlete = ('athlete', first['athlete_id']) if first['athlete_id'] is not None else ('workout', chunk, index)
      for reference in REFERENCES:
        for name, row in rows.items():
          if name == reference:
            continue
          for scope in scopes:
            paired[scope, name, reference].add(athlete, row, rows[reference], responses[name], responses[reference])
      original = 'speed_hr_greedy'
      for scope in scopes:
        paired[scope, original, ABLATION].add(athlete, rows[original], rows[ABLATION],
                                              responses[original], responses[ABLATION])

  for chunk, expected in expected_counts.items():
    for target in targets:
      bucket = seen[chunk, target]
      if len(bucket) != expected or bucket != seen[chunk, 0.2]:
        raise ValueError(f'{chunk} has an incomplete or different cohort at {target:g}')
  if any(calibration_seen[target] != keys for target in targets):
    raise ValueError('Parquet rows do not contain the complete calibration split at each target')
  if set(chunk for chunk, _ in seen) != set(expected_counts):
    raise ValueError('Parquet chunks differ from the source manifest')
  return counts, totals, paired


def _plot(rows, path):
  import matplotlib
  matplotlib.use('Agg')
  import matplotlib.pyplot as plt
  from matplotlib.ticker import PercentFormatter

  fig, axes = plt.subplots(1, 3, figsize=(14, 5.1), layout='constrained')
  colors = plt.get_cmap('tab10').colors
  for method, label, color in zip(METHODS, METHOD_LABELS, colors):
    curve = sorted((row for row in rows if row['scope'] == 'pooled' and row['method'] == method),
                   key=lambda row: row['achieved_retention'])
    for ax, field in zip(axes, ('bout_overlap', 'hr_response_mae_bpm', 'gps_mae_m')):
      points = [(row['achieved_retention'], row[field]) for row in curve if row[field] is not None]
      if points:
        x, y = zip(*points)
        ax.plot(x, y, label=label, color=color, marker='o', markersize=3, linewidth=1.3)
  for ax, label in zip(axes, ('Bout overlap', 'Matched HR-response MAE (bpm)', 'GPS MAE (m)')):
    ax.set_xlabel('Achieved retention')
    ax.set_ylabel(label)
    ax.xaxis.set_major_formatter(PercentFormatter(1))
    ax.grid(alpha=.22)
  axes[0].yaxis.set_major_formatter(PercentFormatter(1))
  axes[2].set_yscale('symlog', linthresh=.05)
  handles, labels = axes[0].get_legend_handles_labels()
  if handles:
    fig.legend(handles, labels, loc='outside upper center', ncol=4, frameon=False)
  fig.savefig(path, dpi=180)
  plt.close(fig)


def summarize(parquet, output, manifest, keys, targets):
  counts, totals, paired = _collect(parquet, manifest, keys, targets)
  summaries = []
  for (target, (scope, sport), method), values in sorted(totals.items()):
    total = {key: float(value) for key, value in zip(TOTAL_FIELDS, values)}
    for field in ('input_count', 'retained_count', 'original_bout_count', 'detected_bout_count',
                  'matched_bout_count', 'hr_response_eligible_count', 'hr_response_match_count'):
      total[field] = int(total[field])
    rows = {name: total[num] / total[den] if total[den] else None for name, num, den in RATIOS}
    summaries.append(dict(scope=scope, sport=sport, method=method, target_retention=target,
                          workouts=counts[target, (scope, sport), method], **total, **rows))
  summary_20 = [dict(row, row_type='aggregate') for row in summaries if row['target_retention'] == 0.2]
  retention = {(row['scope'], row['sport'], row['method']): row['achieved_retention'] for row in summary_20}
  for ((scope, sport), method, reference), accumulator in sorted(paired.items()):
    summary_20.extend(accumulator.rows(scope=scope, sport=sport, method=method, reference_method=reference,
                                      target_retention=0.2, achieved_retention=retention[scope, sport, method],
                                      reference_achieved_retention=retention[scope, sport, reference]))
  write_csv(output / 'results_20pct.csv', (*SUMMARY_FIELDS, *PAIR_FIELDS), summary_20)
  write_csv(output / 'results_by_retention.csv', SUMMARY_FIELDS, summaries)
  if len(targets) > 1:
    _plot(summaries, output / 'retention_curves.png')
