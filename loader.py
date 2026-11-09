from dataclasses import dataclass, field
from pathlib import Path
import json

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


def parse_workouts(json: list[dict]):
  out=[]
  for i,item in enumerate(json):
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
      out.append(c_workout)
    except Exception as e:
      print(f'Encountered error in loading item {i}: {e}')
  return out

def parse_all(directory: str):
  files=[p for p in Path(directory).iterdir() if p.is_file() and p.suffix.lower()=='.json']
  for file in files:
    with file.open('r') as f:
      yield parse_workouts(json.load(f))
