from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from loader import Workout

DEFAULT_EPSILON = (1.0, 1.0, 0.00001, 0.00001)


def run_md_ltc(binary: str, data: Workout, epsilon) -> list[int]:
  executable = Path(__file__).with_name(binary)
  if not executable.is_file():
    raise FileNotFoundError(f'Run make to build {binary}')

  with TemporaryDirectory() as directory:
    input_path = Path(directory) / 'workout.txt'
    output_path = Path(directory) / 'retained.txt'
    with input_path.open('w') as file:
      file.write(f'{len(data.timestamp)}\n')
      for time, altitude, heart_rate, (lat, lon) in zip(
        data.timestamp, data.altitude, data.heart_rate, data.coordinate,
      ):
        row = (time, altitude, heart_rate, lat, lon)
        file.write(' '.join('nan' if value is None else str(value) for value in row) + '\n')

    subprocess.run([executable, input_path, output_path, *map(str, epsilon)], check=True)
    return [int(line) for line in output_path.read_text().splitlines()]
