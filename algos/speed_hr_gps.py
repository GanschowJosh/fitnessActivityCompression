from math import cos, isfinite, radians, sin

from loader import Workout, _is_missing

from .speed_hr import DEFAULT_LAG_SECONDS, _SpeedHR


DEFAULT_GPS_SCALE = 10.0
EARTH_RADIUS_METERS = 6_371_000.0


class _GPSRoute:
  def __init__(self, times, coordinates):
    if any(
      _is_missing(lat) or _is_missing(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180
      for lat, lon in coordinates
    ):
      raise ValueError('finite, valid GPS coordinates are required at every sample')

    self.times = times
    self.east, self.north = [], []
    if not coordinates:
      return
    lat0, lon0 = coordinates[0]
    sin_lat0, cos_lat0 = sin(radians(lat0)), cos(radians(lat0))
    for latitude, longitude in coordinates:
      lat, delta_lon = radians(latitude), radians(longitude - lon0)
      cos_lat = cos(lat)
      # Project onto the east and north axes of the first sample's tangent plane.
      self.east.append(EARTH_RADIUS_METERS * cos_lat * sin(delta_lon))
      self.north.append(EARTH_RADIUS_METERS * (
        cos_lat0 * sin(lat) - sin_lat0 * cos_lat * cos(delta_lon)
      ))

  def squared_error(self, point, left, right):
    fraction = (self.times[point] - self.times[left]) / (self.times[right] - self.times[left])
    east = fraction * (self.east[right] - self.east[left]) - (self.east[point] - self.east[left])
    north = fraction * (self.north[right] - self.north[left]) - (self.north[point] - self.north[left])
    return east * east + north * north


def _gps_weight(beta, gps_scale):
  if not isfinite(beta) or beta < 0:
    raise ValueError('beta must be finite and nonnegative')
  if not isfinite(gps_scale) or gps_scale <= 0:
    raise ValueError('gps_scale must be finite and positive')
  weight = beta / gps_scale / gps_scale
  if not isfinite(weight):
    raise ValueError('beta divided by gps_scale squared must be finite')
  return weight


def speed_hr_gps_greedy(
  data: Workout, k: int, *, speed_scale: float, hr_scale: float,
  gps_scale: float = DEFAULT_GPS_SCALE, beta: float = 1.0,
  lag_seconds: float = DEFAULT_LAG_SECONDS, boost: float = 1.0,
) -> list[int]:
  """Return k indices using speed, HR, and local position interpolation errors."""
  signals = _SpeedHR(data, speed_scale, hr_scale)
  gps_weight = _gps_weight(beta, gps_scale)
  route = _GPSRoute(signals.times, data.coordinate) if gps_weight else None
  return signals.greedy(k, signals.weights(lag_seconds, boost), route, gps_weight)


def speed_hr_gps_threshold(
  data: Workout, theta: float, *, speed_scale: float, hr_scale: float,
  gps_scale: float = DEFAULT_GPS_SCALE, beta: float = 1.0,
  lag_seconds: float = DEFAULT_LAG_SECONDS, boost: float = 1.0,
) -> list[int]:
  """Return indices whose combined speed, HR, and position score exceeds theta."""
  signals = _SpeedHR(data, speed_scale, hr_scale)
  gps_weight = _gps_weight(beta, gps_scale)
  route = _GPSRoute(signals.times, data.coordinate) if gps_weight else None
  return signals.threshold(theta, signals.weights(lag_seconds, boost), route, gps_weight)
