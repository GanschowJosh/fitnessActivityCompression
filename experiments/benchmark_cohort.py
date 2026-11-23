from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
import json
from multiprocessing import get_context
from pathlib import Path
import pickle

from algos.speed_hr import _SpeedHR
from algos.speed_hr_gps import _GPSRoute
from loader import DEFAULT_QUALITY_CRITERIA, Workout, parse_workouts


@dataclass
class Record:
  chunk: str
  record_index: int
  workout: Workout

  @property
  def key(self):
    return self.chunk, self.record_index

  def identifiers(self):
    return dict(chunk=self.chunk, record_index=self.record_index, sport=self.workout.sport or 'unknown',
                workout_id=None if self.workout.workout_id is None else str(self.workout.workout_id),
                athlete_id=None if self.workout.userid is None else str(self.workout.userid))


def save_json(path, payload):
  temp = path.with_suffix('.tmp')
  temp.write_text(json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + '\n', encoding='utf-8')
  temp.replace(path)


def read_cache(path):
  with Path(path).open('rb') as file:
    return pickle.load(file)


def _cache_chunk(task):
  path, cache, speed_scale, hr_scale, sport = task
  skipped = Counter()
  content = path.read_bytes()
  digest = sha256(content).hexdigest()
  raw = json.loads(content)
  del content
  if not isinstance(raw, list):
    raise ValueError(f'{path} must contain an array of workouts')

  eligible = []
  recorded = len(raw)
  for i, item in enumerate(raw):
    if sport is not None and isinstance(item, dict) and item.get('sport') != sport:
      skipped['sport filter'] += 1
      continue
    with redirect_stdout(StringIO()) as log:
      parsed = parse_workouts([item])
    if not parsed:
      skipped['duration above loader limit' if 'workout duration of' in log.getvalue() else 'loader rejected'] += 1
      continue
    data, = parsed
    try:
      signals = _SpeedHR(data, speed_scale, hr_scale)
      _GPSRoute(signals.times, data.coordinate)
    except (TypeError, ValueError) as error:
      skipped[str(error)] += 1
      continue
    if signals.times[-1] > DEFAULT_QUALITY_CRITERIA.max_duration_seconds:
      raise ValueError('eligible duration exceeds the loader limit')
    eligible.append(Record(path.name, i, data))
  temp = cache.with_suffix('.tmp')
  with temp.open('wb') as file:
    pickle.dump(eligible, file, protocol=pickle.HIGHEST_PROTOCOL)
  temp.replace(cache)
  return dict(chunk=path.name, sha256=digest, cache=cache.name, input_workouts=recorded, sport_filter=sport,
              eligible=len(eligible), skipped=dict(skipped), size_bytes=path.stat().st_size)


def build_cohort(chunks, state, args):
  tasks = [(path, state / f'cohort_{i:03}.pkl', args.speed_scale, args.hr_scale, args.sport)
           for i, path in enumerate(chunks)]
  manifest = []
  with ProcessPoolExecutor(args.workers, mp_context=get_context('spawn')) as workers:
    for item in workers.map(_cache_chunk, tasks):
      manifest.append(item)
      print(f'Prepared {item["chunk"]} with {item["eligible"]:,} eligible workouts', flush=True)
  return manifest


def calibration_ids(manifest, state, size, seed):
  strata = defaultdict(list)
  for chunk in manifest:
    for record in read_cache(state / chunk['cache']):
      identity = record.identifiers()
      score = sha256(f'{seed}/{record.chunk}/{record.record_index}'.encode()).digest()
      strata[record.chunk, identity['sport']].append((score, identity))
  population = sum(map(len, strata.values()))
  if population < 2:
    raise ValueError('at least two eligible workouts are needed for calibration and evaluation')
  size = min(size, population - 1)
  selected = []
  # Largest-remainder proportional allocation by chunk and sport.
  allocations = []
  for key, records in sorted(strata.items()):
    records.sort(key=lambda record: record[0])
    count, remainder = divmod(size * len(records), population)
    allocations.append((remainder, key, count))
    selected.extend(identity for _, identity in records[:count])
  remaining = size - len(selected)
  for _, key, count in sorted(allocations, key=lambda entry: (-entry[0], entry[1]))[:remaining]:
    selected.append(strata[key][count][1])
  return sorted(selected, key=lambda row: (row['chunk'], row['record_index']))


def sampled_workouts(manifest, state, ids):
  keys = {(row['chunk'], row['record_index']) for row in ids}
  for chunk in manifest:
    for record in read_cache(state / chunk['cache']):
      if record.key in keys:
        yield record.workout
