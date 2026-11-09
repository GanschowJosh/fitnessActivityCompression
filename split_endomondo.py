import ast
import json
from itertools import islice
from pathlib import Path


input_path=Path('./endomondoHR.json')
output_dir=Path('endomondoHR_chunks')
records_per_file=10_000
output_dir.mkdir(exist_ok=True)

with input_path.open('r', encoding='utf-8') as source:
  for i,line in enumerate(source, start=1):
    path=output_dir/f'endomondoHR_{i:04d}.json'
    with path.open('w', encoding='utf-8') as output:
      output.write('[\n')
      json.dump(ast.literal_eval(line),output)
      for line in islice(source,records_per_file-1):
        output.write(',\n')
        json.dump(ast.literal_eval(line),output)
      output.write('\n]\n')
    print(f'wrote {path}')

