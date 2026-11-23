import numpy as np
import pyarrow as pa

from algos.speed_hr import WINDOW_SECONDS

from .compare_speed_hr import _bouts, _hr_responses


SCHEMA = pa.schema([
  ('chunk', pa.string()), ('record_index', pa.int32()), ('workout_id', pa.string()),
  ('athlete_id', pa.string()), ('sport', pa.string()), ('split', pa.string()), ('method', pa.string()),
  ('target_retention', pa.float64()), ('input_count', pa.int32()), ('retained_count', pa.int32()),
  ('duration_seconds', pa.float64()), ('gps_weighted_abs_error', pa.float64()),
  ('speed_weighted_abs_error', pa.float64()), ('hr_weighted_abs_error', pa.float64()),
  ('gps_mae_m', pa.float64()), ('speed_mae', pa.float64()), ('hr_mae_bpm', pa.float64()),
  ('bout_intersection_seconds', pa.float64()), ('bout_union_seconds', pa.float64()),
  ('bout_overlap', pa.float64()), ('original_bout_count', pa.int32()), ('detected_bout_count', pa.int32()),
  ('matched_bout_count', pa.int32()), ('hr_response_eligible_count', pa.int32()),
  ('hr_response_match_count', pa.int32()), ('hr_response_abs_error_sum_bpm', pa.float64()),
  ('hr_response_mae_bpm', pa.float64()),
  ('hr_response_matches', pa.list_(pa.struct([('original_bout_index', pa.int32()), ('abs_error_bpm', pa.float64())]))),
])


def _matched_bouts(original, detected, minimum_iou):
  """Find interval intersection and greedily pair bouts by descending IoU."""
  overlap = 0.0
  candidates = []
  i = j = 0
  while i < len(original) and j < len(detected):
    a, b = original[i]
    c, d = detected[j]
    seconds = min(b, d) - max(a, c)
    if seconds > 0:
      overlap += seconds
      iou = seconds / (b - a + d - c - seconds)
      if iou >= minimum_iou:
        candidates.append((-iou, i, j))
    if b <= d:
      i += 1
    else:
      j += 1
  used_original, used_detected = set(), set()
  pairs = []
  for _, i, j in sorted(candidates):
    if i not in used_original and j not in used_detected:
      pairs.append((i, j))
      used_original.add(i)
      used_detected.add(j)
  return overlap, sorted(pairs)


class WorkoutMetrics:
  def __init__(self, times, speed, hr, route, args):
    self.times, self.speed, self.hr = times, speed, hr
    self.args = args
    self.duration = times[-1] - times[0]
    spacings = np.diff(np.asarray(times, dtype=float))
    self.spacing = np.concatenate(([spacings[0]], spacings[:-1] + spacings[1:], [spacings[-1]])) / 2
    self.time_array = np.asarray(times, dtype=float)
    self.values = np.asarray((route.east, route.north, speed, hr), dtype=float)
    self.original = _bouts(times, speed, args.bout_speed, args.min_bout_seconds)
    self.original_duration = sum(end - start for start, end in self.original)
    eligible = [(i, start) for i, (start, _) in enumerate(self.original) if self._has_windows(start)]
    reference = _hr_responses(times, hr, [start for _, start in eligible], args.lag_seconds)
    self.reference_hr = dict(zip((i for i, _ in eligible), reference, strict=True))

  def _has_windows(self, start):
    return start >= WINDOW_SECONDS and start + self.args.lag_seconds + WINDOW_SECONDS <= self.duration

  def score(self, kept):
    if not kept or kept[0] != 0 or kept[-1] != len(self.times) - 1 or any(
      left >= right for left, right in zip(kept, kept[1:])
    ):
      raise ValueError('invalid retained indices')
    indices = np.asarray(kept, dtype=np.intp)
    kept_times = self.time_array[indices]
    east, north, speed, hr = (
      np.interp(self.time_array, kept_times, channel[indices]) - channel for channel in self.values
    )
    gps_error = float(np.dot(self.spacing, np.hypot(east, north)))
    speed_error = float(np.dot(self.spacing, np.abs(speed)))
    hr_error = float(np.dot(self.spacing, np.abs(hr)))

    times = [self.times[i] for i in kept]
    detected = _bouts(times, [self.speed[i] for i in kept], self.args.bout_speed, self.args.min_bout_seconds)
    overlap, pairs = _matched_bouts(self.original, detected, self.args.bout_match_iou)
    union = self.original_duration + sum(end - start for start, end in detected) - overlap
    eligible_pairs = [(i, detected[j][0]) for i, j in pairs
                      if i in self.reference_hr and self._has_windows(detected[j][0])]
    detected_hr = _hr_responses(times, [self.hr[i] for i in kept], [start for _, start in eligible_pairs],
                                self.args.lag_seconds)
    response = [dict(original_bout_index=i, abs_error_bpm=abs(predicted - self.reference_hr[i]))
                for (i, _), predicted in zip(eligible_pairs, detected_hr, strict=True)]
    response_error = sum(item['abs_error_bpm'] for item in response)
    return dict(
      input_count=len(self.times), retained_count=len(kept), duration_seconds=self.duration,
      gps_weighted_abs_error=gps_error, speed_weighted_abs_error=speed_error, hr_weighted_abs_error=hr_error,
      gps_mae_m=gps_error / self.duration, speed_mae=speed_error / self.duration, hr_mae_bpm=hr_error / self.duration,
      bout_intersection_seconds=overlap, bout_union_seconds=union, bout_overlap=overlap / union if union else None,
      original_bout_count=len(self.original), detected_bout_count=len(detected), matched_bout_count=len(pairs),
      hr_response_eligible_count=len(self.reference_hr), hr_response_match_count=len(response),
      hr_response_abs_error_sum_bpm=response_error, hr_response_mae_bpm=response_error / len(response) if response else None,
      hr_response_matches=response,
    )
