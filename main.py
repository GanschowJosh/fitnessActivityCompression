from collections.abc import Callable

from loader import parse_all,Workout

#algos
from algos import md_ltc_euclid, md_ltc_norm, per_channel_dltc, trajic, uniform

test_algorithms: dict[str, Callable[[Workout], list]] = {
  'md_ltc_euclid': md_ltc_euclid,
  'md_ltc_norm': md_ltc_norm,
  'per_channel_dltc': per_channel_dltc,
  'trajic': trajic,
  'uniform': uniform,
}

if __name__ == '__main__':
  chunk_dir = './endomondoHR_chunks'
  for i,chunk in enumerate(parse_all(chunk_dir)):
    print(f'parsed chunk {i}')
    for j,workout in enumerate(chunk):
      for algo_name, algo in test_algorithms.items():
        print(f'running algorithm {algo_name} on chunk {i}, workout {j}')
        algo(workout)
        print(f'done running')
