// Uses the slope-space error balls from stream-summarization/Experiment1/Euclidean-norm.c.
#include <math.h>

#include "md_ltc.h"

static double error_squared(const struct Sample *start, const struct Sample *end,
                            const struct Sample *sample, double fraction,
                            const double epsilon[CHANNELS])
{
  double error = 0;
  for (int channel = 0; channel < CHANNELS; channel++) {
    double change = end->value[channel] - start->value[channel];
    double residual = fraction * change - (sample->value[channel] - start->value[channel]);
    if (epsilon[channel] == 0) {
      if (residual != 0)
        return INFINITY;
    } else {
      double scaled = residual / epsilon[channel];
      error += scaled * scaled;
    }
  }
  return error;
}

void compress(const struct Sample *samples, size_t start, size_t end,
              const double epsilon[CHANNELS], FILE *output)
{
  fprintf(output, "%zu\n", start);
  while (start + 1 < end) {
    size_t last = start + 1;
    for (size_t i = start + 2; i < end; i++) {
      double elapsed = samples[i].time - samples[start].time;
      int endpoint_fits = 1;
      int disjoint = 0;
      for (size_t j = start + 1; j < i; j++) {
        double fraction = (samples[j].time - samples[start].time) / elapsed;
        double error = error_squared(&samples[start], &samples[i], &samples[j], fraction, epsilon);
        if (!(error <= 1))
          endpoint_fits = 0;

        // In sample j's units, the two slope balls have radii 1 and fraction.
        double radius_sum = 1 + fraction;
        if (error > radius_sum * radius_sum) {
          disjoint = 1;
          break;
        }
      }
      if (endpoint_fits)
        last = i;
      if (disjoint)
        break;
    }
    fprintf(output, "%zu\n", last);
    start = last;
  }
}
