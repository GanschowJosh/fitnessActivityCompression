from heapq import heapify, heappop, heappush
from math import fsum, isfinite
from operator import index

from loader import Workout, _is_missing


WINDOW_SECONDS = 15.0
DEFAULT_LAG_SECONDS = 20.0


class _LinearIntegral:
  """Integrate the piecewise-linear signal through its samples."""

  def __init__(self, times, values):
    self.times = times
    self.values = values
    self.areas = [0.0]
    for i in range(1, len(times)):
      area = (times[i] - times[i - 1]) * (values[i - 1] + values[i]) / 2
      self.areas.append(self.areas[-1] + area)

  def at(self, queries):
    """Yield cumulative areas for a nondecreasing sequence of queries."""
    i = 0
    last = len(self.times) - 1
    for time in queries:
      while i < last and self.times[i + 1] <= time:
        i += 1
      if i == last or time <= self.times[0]:
        yield self.areas[i]
        continue
      elapsed = time - self.times[i]
      fraction = elapsed / (self.times[i + 1] - self.times[i])
      change = self.values[i + 1] - self.values[i]
      yield self.areas[i] + elapsed * (self.values[i] + fraction * change / 2)


def _signed_changes(integral, offset):
  times = integral.times
  centers = [time + offset for time in times]
  left = (time - WINDOW_SECONDS for time in centers)
  right = (time + WINDOW_SECONDS for time in centers)
  for time, before, middle, after in zip(
    centers, integral.at(left), integral.at(centers), integral.at(right),
  ):
    if time - WINDOW_SECONDS < times[0] or time + WINDOW_SECONDS > times[-1]:
      yield 0.0
    else:
      change = ((after - middle) - (middle - before)) / WINDOW_SECONDS
      yield max(-1.0, min(1.0, change))


class _SpeedHR:
  def __init__(self, data: Workout, speed_scale: float, hr_scale: float):
    if any(not isfinite(scale) or scale <= 0 for scale in (speed_scale, hr_scale)):
      raise ValueError('speed_scale and hr_scale must be finite and positive')
    if any(_is_missing(time) for time in data.timestamp) or any(
      right <= left for left, right in zip(data.timestamp, data.timestamp[1:])
    ):
      raise ValueError('timestamps must be finite and strictly increasing')

    self.times = []
    self.speed = []
    self.hr = []
    if data.timestamp:
      if data.speed is None or any(_is_missing(value) for value in data.speed):
        raise ValueError('speed must be present and finite at every sample')
      if any(_is_missing(value) for value in data.heart_rate):
        raise ValueError('heart rate must be finite at every sample')
      self.times = [time - data.timestamp[0] for time in data.timestamp]
      self.speed = [(value - data.speed[0]) / speed_scale for value in data.speed]
      self.hr = [(value - data.heart_rate[0]) / hr_scale for value in data.heart_rate]

  def weights(self, lag_seconds, boost):
    if any(not isfinite(value) or value < 0 for value in (lag_seconds, boost)):
      raise ValueError('lag_seconds and boost must be finite and nonnegative')
    if not boost or not self.times or self.times[-1] < 2 * WINDOW_SECONDS + lag_seconds:
      return [1.0] * len(self.times)

    speed = _LinearIntegral(self.times, self.speed)
    hr = _LinearIntegral(self.times, self.hr)
    return [
      1.0 + boost * max(0.0, dv * later_dh, earlier_dv * dh)
      for dv, later_dh, earlier_dv, dh in zip(
        _signed_changes(speed, 0), _signed_changes(hr, lag_seconds),
        _signed_changes(speed, -lag_seconds), _signed_changes(hr, 0),
      )
    ]

  def squared_error(self, point, left, right):
    times = self.times
    fraction = (times[point] - times[left]) / (times[right] - times[left])
    speed_error = fraction * (self.speed[right] - self.speed[left]) - (self.speed[point] - self.speed[left])
    hr_error = fraction * (self.hr[right] - self.hr[left]) - (self.hr[point] - self.hr[left])
    return speed_error * speed_error + hr_error * hr_error

  def threshold(self, theta, weights, route=None, gps_weight=0.0):
    if not isfinite(theta):
      raise ValueError('theta must be finite')
    n = len(self.times)
    if n < 2:
      return list(range(n))

    retained = [0]
    for i in range(1, n - 1):
      left, right = retained[-1], i + 1
      score = weights[i] * self.squared_error(i, left, right)
      if gps_weight:
        score += gps_weight * route.squared_error(i, left, right)
      if score > theta:
        retained.append(i)
    retained.append(n - 1)
    return retained

  def greedy(self, k, weights, route=None, gps_weight=0.0):
    k = index(k)
    return self.greedy_budgets((k,), weights, route, gps_weight)[k]

  def greedy_budgets(self, budgets, weights, route=None, gps_weight=0.0):
    """Get several sample budgets from the same deterministic removal path."""
    requested = {index(k) for k in budgets}
    n = len(self.times)
    if any(not min(n, 2) <= k <= n for k in requested):
      raise ValueError('k must leave both endpoints and cannot exceed the number of samples')
    results = {n: list(range(n))} if n in requested else {}
    if not requested or requested == {n}:
      return results

    segment_cost = _SegmentCosts(self, weights, route, gps_weight)
    previous = list(range(-1, n - 1))
    following = list(range(1, n + 1))

    def candidate(i):
      left, right = previous[i], following[i]
      change = segment_cost(left, right) - segment_cost(left, i) - segment_cost(i, right)
      return change, i, left, right

    heap = [candidate(i) for i in range(1, n - 1)]
    heapify(heap)
    for remaining in range(n - 1, min(requested) - 1, -1):
      while True:
        _, i, left, right = heappop(heap)
        if previous[i] == left and following[i] == right:
          break

      following[left], previous[right] = right, left
      following[i] = -1
      if left != 0:
        heappush(heap, candidate(left))
      if right != n - 1:
        heappush(heap, candidate(right))
      if remaining in requested:
        results[remaining] = [i for i, next_index in enumerate(following) if next_index != -1]

    return results


class _SegmentCosts:
  def __init__(self, signals, weights, route=None, gps_weight=0.0):
    self.signals = signals
    self.route = route
    self.gps_weight = gps_weight
    times = signals.times
    normalized_times = [time / times[-1] for time in times]
    self.spacing = [0.0] + [
      (times[i + 1] - times[i - 1]) / 2 for i in range(1, len(times) - 1)
    ] + [0.0]
    self.mass = [weight * spacing for weight, spacing in zip(weights, self.spacing)]
    self.motion_cost = _ResidualMoments(normalized_times, signals.speed, signals.hr, self.mass)
    if gps_weight:
      self.route_cost = _ResidualMoments(normalized_times, route.east, route.north, self.spacing)

  def __call__(self, left, right):
    if right - left <= 8:
      # Direct evaluation avoids cancellation for short segments.
      motion = fsum(
        self.mass[i] * self.signals.squared_error(i, left, right)
        for i in range(left + 1, right)
      )
      if self.gps_weight:
        route = fsum(
          self.spacing[i] * self.route.squared_error(i, left, right)
          for i in range(left + 1, right)
        )
        motion += self.gps_weight * route
      return motion

    motion = self.motion_cost(left, right)
    if self.gps_weight:
      motion += self.gps_weight * self.route_cost(left, right)
    return motion


class _ResidualMoments:
  """Prefix sums for weighted squared residuals of two interpolated signals."""

  def __init__(self, times, first, second, masses):
    self.times, self.first, self.second = times, first, second
    self.moments = [(0.0,) * 8]
    for mass, time, x, y in zip(masses, times, first, second):
      row = (
        mass, mass * time, mass * time * time,
        mass * x, mass * time * x, mass * y, mass * time * y,
        mass * (x * x + y * y),
      )
      self.moments.append(tuple(total + value for total, value in zip(self.moments[-1], row)))

  def __call__(self, left, right):
    mass, time, time_sq, x, time_x, y, time_y, signal_sq = (
      end - start for start, end in zip(self.moments[left + 1], self.moments[right])
    )
    start = self.times[left]
    elapsed = self.times[right] - start
    x_slope = (self.first[right] - self.first[left]) / elapsed
    y_slope = (self.second[right] - self.second[left]) / elapsed
    x_intercept = self.first[left] - x_slope * start
    y_intercept = self.second[left] - y_slope * start

    # Expand the squared residuals of the two fitted lines over (left, right).
    cost = fsum((
      signal_sq,
      (x_intercept ** 2 + y_intercept ** 2) * mass,
      2 * (x_intercept * x_slope + y_intercept * y_slope) * time,
      (x_slope ** 2 + y_slope ** 2) * time_sq,
      -2 * x_intercept * x, -2 * x_slope * time_x,
      -2 * y_intercept * y, -2 * y_slope * time_y,
    ))
    return max(0.0, cost)


def speed_hr_greedy(
  data: Workout, k: int, *, speed_scale: float, hr_scale: float,
  lag_seconds: float = DEFAULT_LAG_SECONDS, boost: float = 1.0,
) -> list[int]:
  """Return k indices by removing samples in order of interpolation cost."""
  signals = _SpeedHR(data, speed_scale, hr_scale)
  return signals.greedy(k, signals.weights(lag_seconds, boost))


def speed_hr_threshold(
  data: Workout, theta: float, *, speed_scale: float, hr_scale: float,
  lag_seconds: float = DEFAULT_LAG_SECONDS, boost: float = 1.0,
) -> list[int]:
  """Return indices selected by the speed–HR decision threshold."""
  signals = _SpeedHR(data, speed_scale, hr_scale)
  return signals.threshold(theta, signals.weights(lag_seconds, boost))
