import argparse
import ast
from itertools import islice
import json
from pathlib import Path


def main():
  parser = argparse.ArgumentParser(description='Split a line-oriented Endomondo source into JSON chunks.')
  parser.add_argument('--input', type=Path, default=Path('endomondoHR.json/endomondoHR.json'))
  parser.add_argument('--output-dir', type=Path, default=Path('endomondoHR_chunks'))
  parser.add_argument('--records-per-file', type=int, default=10_000)
  args = parser.parse_args()
  if args.records_per_file < 1:
    parser.error('--records-per-file must be positive')

  with args.input.open(encoding='utf-8') as source:
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for i, line in enumerate(source, start=1):
      path = args.output_dir / f'endomondoHR_{i:04d}.json'
      with path.open('w', encoding='utf-8') as output:
        output.write('[\n')
        json.dump(ast.literal_eval(line), output)
        for line in islice(source, args.records_per_file - 1):
          output.write(',\n')
          json.dump(ast.literal_eval(line), output)
        output.write('\n]\n')
      print(f'Wrote {path}')


if __name__ == '__main__':
  main()
