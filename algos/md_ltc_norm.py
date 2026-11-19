from loader import Workout

from ._md_ltc import DEFAULT_EPSILON, run_md_ltc


def md_ltc_norm(data: Workout, epsilon=DEFAULT_EPSILON) -> list[int]:
  return run_md_ltc('md_ltc_norm_bin', data, epsilon)
