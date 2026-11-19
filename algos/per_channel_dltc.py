from math import inf, isfinite

from loader import Workout, _is_missing

from ._md_ltc import DEFAULT_EPSILON


def _sample_runs(samples):
  start = 0
  previous_time = None
  for index, sample in enumerate(samples):
    time = sample[0]
    if any(_is_missing(value) for value in sample):
      if start < index:
        yield start, index
      yield index, index + 1
      start = index + 1
      previous_time = None
      continue

    if previous_time is not None and time <= previous_time:
      yield start, index
      start = index
    previous_time = time

  if start < len(samples):
    yield start, len(samples)


def _channel_cutoffs(samples, start, end, channel, epsilon):
  anchor_time = samples[start][0]
  anchor_value = samples[start][channel]
  lower, upper = -inf, inf

  for index in range(start + 1, end):
    time = samples[index][0]
    value = samples[index][channel]
    elapsed = time - anchor_time
    change = value - anchor_value
    slope = change / elapsed

    if slope < lower or slope > upper:
      yield index - 1
      anchor_time = samples[index - 1][0]
      anchor_value = samples[index - 1][channel]
      elapsed = time - anchor_time
      change = value - anchor_value
      lower, upper = -inf, inf

    lower = max(lower, (change - epsilon) / elapsed)
    upper = min(upper, (change + epsilon) / elapsed)


def per_channel_dltc(data: Workout, epsilon=DEFAULT_EPSILON) -> list[int]:
  epsilon = tuple(epsilon)
  if len(epsilon) != len(DEFAULT_EPSILON) or any(
    not isfinite(limit) or limit < 0 for limit in epsilon
  ):
    raise ValueError('epsilon must contain four finite, nonnegative error limits')

  samples = [
    (time, altitude, heart_rate, lat, lon)
    for time, altitude, heart_rate, (lat, lon) in zip(
      data.timestamp, data.altitude, data.heart_rate, data.coordinate,
    )
  ]
  retained = bytearray(len(samples))
  for start, end in _sample_runs(samples):
    retained[start] = retained[end - 1] = 1
    if end - start > 2:
      for channel, limit in enumerate(epsilon, start=1):
        for index in _channel_cutoffs(samples, start, end, channel, limit):
          retained[index] = 1

  return [index for index, keep in enumerate(retained) if keep]
