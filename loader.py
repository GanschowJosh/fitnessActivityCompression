from dataclasses import dataclass, field
from pathlib import Path
import json
import math
import statistics


@dataclass
class WorkoutQualityCriteria:
  max_null_fraction: float = 0.20
  max_nonpositive_spacing_fraction: float = 0.02
  max_large_gap_fraction: float = 0.10
  large_gap_multiplier: float = 3.0
  max_duration_seconds: float = 5 * 3600

@dataclass
class Workout:
  workout_id: int
  userid: int
  sport: str

  # compressable/time-series data  
  altitude: list[float | None]
  heart_rate: list[int | None]
  timestamp: list[int | float | None]
  coordinate: list[tuple[float | None, float | None]]

  distance: list[float | None] | None = None
  speed: list[float | None] | None = None
  cadence: list[int | None] | None = None
  power: list[float | None] | None = None
  lap: list[int | None] | None = None
  timestamp_iso: list[str | None] | None = None

  initial_size: float = field(init=False)

  def __post_init__(self)->None:
    compressable=[(self.altitude,'altitude'),(self.heart_rate,'heart rate'),(self.timestamp,'timestamp'),(self.coordinate,'coordinate')]
    for name in ('distance', 'speed', 'cadence', 'power', 'lap', 'timestamp_iso'):
      values = getattr(self, name)
      if values is not None:
        compressable.append((values, name))
    l=len(self.altitude)
    if not all(len(a)==l for a,_ in compressable):
      raise ValueError('number of measurements differs between compressable data', [f'{name}: {len(a)} measurements' for a,name in compressable])
    else:
      self.initial_size=l


DEFAULT_QUALITY_CRITERIA = WorkoutQualityCriteria()


def _is_missing(value: object) -> bool:
  return value is None or isinstance(value, float) and not math.isfinite(value)


def quality_issues(workout: Workout, criteria: WorkoutQualityCriteria = DEFAULT_QUALITY_CRITERIA) -> list[str]:
  issues = []
  sample_count = int(workout.initial_size)
  signals = [(workout.altitude,'altitude'),(workout.heart_rate,'heart_rate'),(workout.timestamp,'timestamp')]

  for values,name in signals:
    missing_count = sum(_is_missing(value) for value in values)
    null_fraction = missing_count / sample_count if sample_count else 1.0
    if null_fraction > criteria.max_null_fraction:
      issues.append(f'{name} is {null_fraction:.1%} null (maximum {criteria.max_null_fraction:.1%})')

  missing_coords = sum(_is_missing(lat) or _is_missing(lon) for lat,lon in workout.coordinate)
  null_fraction = missing_coords / sample_count if sample_count else 1.0
  if null_fraction > criteria.max_null_fraction:
    issues.append(f'coordinate is {null_fraction:.1%} null (maximum {criteria.max_null_fraction:.1%})')

  valid_timestamps = [timestamp for timestamp in workout.timestamp if not _is_missing(timestamp)]
  if len(valid_timestamps) < 2:
    issues.append('fewer than two valid timestamps')
    return issues

  duration = max(valid_timestamps) - min(valid_timestamps)
  if duration > criteria.max_duration_seconds:
    issues.append(f'workout duration of {duration / 3600:g} hours exceeds {criteria.max_duration_seconds / 3600:g} hours')

  spacings = [current-previous for previous,current in zip(valid_timestamps,valid_timestamps[1:])]
  nonpositive_fraction = sum(spacing <= 0 for spacing in spacings) / len(spacings)
  if nonpositive_fraction > criteria.max_nonpositive_spacing_fraction:
    issues.append(f'{nonpositive_fraction:.1%} of timestamp spacings are non-positive (maximum {criteria.max_nonpositive_spacing_fraction:.1%})')

  positive_spacings = [spacing for spacing in spacings if spacing > 0]
  if not positive_spacings:
    return issues

  median_spacing = statistics.median(positive_spacings)
  large_gap_limit = median_spacing * criteria.large_gap_multiplier
  large_gap_fraction = sum(spacing > large_gap_limit for spacing in positive_spacings) / len(positive_spacings)
  if large_gap_fraction > criteria.max_large_gap_fraction:
    issues.append(f'{large_gap_fraction:.1%} of positive timestamp spacings exceed {criteria.large_gap_multiplier:g}x the median (maximum {criteria.max_large_gap_fraction:.1%})')

  return issues


def parse_workouts(records: list[dict], quality_criteria: WorkoutQualityCriteria | None = DEFAULT_QUALITY_CRITERIA):
  out=[]
  for i,item in enumerate(records):
    try:
      workout_id,user_id,sport,altitude,heart_rate,timestamp,latitude,longitude=item['id'],item['userId'],item['sport'],item['altitude'],item['heart_rate'],item['timestamp'],item['latitude'],item['longitude']
      coords = list(zip(latitude,longitude))
      c_workout = Workout(
        workout_id,user_id,sport,altitude,heart_rate,timestamp,coords,
        distance=item.get('distance'),
        speed=item.get('speed'),
        cadence=item.get('cadence'),
        power=item.get('power'),
        lap=item.get('lap'),
        timestamp_iso=item.get('timestamp_iso'),
      )
      if quality_criteria is not None:
        issues = quality_issues(c_workout, quality_criteria)
        if issues:
          print(f'Dropped workout {workout_id}: {"; ".join(issues)}')
          continue
      out.append(c_workout)
    except Exception as e:
      print(f'Encountered error in loading item {i}: {e}')
  return out

def parse_all(directory: str, quality_criteria: WorkoutQualityCriteria | None = DEFAULT_QUALITY_CRITERIA):
  files=sorted(p for p in Path(directory).iterdir() if p.is_file() and p.suffix.lower()=='.json')
  for file in files:
    with file.open('r') as f:
      yield parse_workouts(json.load(f), quality_criteria)
