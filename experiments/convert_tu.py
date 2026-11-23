import argparse
from datetime import datetime
import json
from pathlib import Path
import xml.etree.ElementTree as ET


NS = {
  'tcx': 'http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2',
  'ext': 'http://www.garmin.com/xmlschemas/ActivityExtension/v2',
}
SESSION_IDS = {'5K': 1, 'END': 2, 'INT': 3}


def read_recording(path: Path, data_dir: Path) -> dict:
  userid = int(path.parent.parent.name.removeprefix('S'))
  session = path.parent.name
  record = {
    'id': userid * 10 + SESSION_IDS[session],
    'userId': userid,
    'sport': 'run',
    'dataset': 'tu',
    'session': session,
    'source_file': path.relative_to(data_dir).as_posix(),
  }
  fields = {
    'altitude': ('tcx:AltitudeMeters', float),
    'heart_rate': ('tcx:HeartRateBpm/tcx:Value', int),
    'latitude': ('tcx:Position/tcx:LatitudeDegrees', float),
    'longitude': ('tcx:Position/tcx:LongitudeDegrees', float),
    'distance': ('tcx:DistanceMeters', float),
    'speed': ('tcx:Extensions/ext:TPX/ext:Speed', float),
    'cadence': ('tcx:Extensions/ext:TPX/ext:RunCadence', int),
    'power': ('tcx:Extensions/ext:TPX/ext:Watts', float),
  }
  for name in (*fields, 'timestamp', 'timestamp_iso', 'lap'):
    record[name] = []

  root = ET.parse(path).getroot()
  for lap_number, lap in enumerate(root.findall('.//tcx:Lap', NS), start=1):
    for point in lap.findall('.//tcx:Trackpoint', NS):
      for name, (xml_path, convert) in fields.items():
        value = point.findtext(xml_path, namespaces=NS)
        record[name].append(convert(value) if value is not None and value.strip() else None)
      time = point.findtext('tcx:Time', namespaces=NS)
      record['timestamp_iso'].append(time)
      if time is not None and time.strip():
        instant = datetime.fromisoformat(time.replace('Z', '+00:00'))
        if instant.tzinfo is None:
          raise ValueError(f'{path}: timestamp has no timezone: {time}')
        seconds = instant.timestamp()
        record['timestamp'].append(int(seconds) if seconds.is_integer() else seconds)
      else:
        record['timestamp'].append(None)
      record['lap'].append(lap_number)
  return record


def main():
  parser = argparse.ArgumentParser(description='Convert University of Twente TCX workouts to a JSON chunk.')
  parser.add_argument('--input-dir', type=Path, default=Path('tu_dataset/Data'))
  parser.add_argument('--output-dir', type=Path, default=Path('tuHR_chunks'))
  args = parser.parse_args()

  files = sorted(args.input_dir.rglob('*.tcx'))
  if not files:
    parser.error(f'no TCX workouts found in {args.input_dir}')
  records = [read_recording(path, args.input_dir) for path in files]
  args.output_dir.mkdir(parents=True, exist_ok=True)
  output_path = args.output_dir / 'tuHR_0001.json'
  with output_path.open('w', encoding='utf-8') as output:
    json.dump(records, output, allow_nan=False)
    output.write('\n')
  print(f'Wrote {len(records)} workouts, {sum(len(r["timestamp"]) for r in records)} points to {output_path}')


if __name__ == '__main__':
  main()
