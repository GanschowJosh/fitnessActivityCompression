from loader import Workout


def uniform(data: Workout, step: int = 5) -> list[int]:
  """Keep every step-th sample by index, including both workout endpoints."""
  if step < 1:
    raise ValueError('step must be a positive integer')

  sample_count = len(data.timestamp)
  retained = list(range(0, sample_count, step))
  if retained and retained[-1] != sample_count - 1:
    retained.append(sample_count - 1)
  return retained
