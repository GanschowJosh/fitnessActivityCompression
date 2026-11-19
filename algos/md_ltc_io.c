#include <math.h>
#include <stdint.h>
#include <stdlib.h>

#include "md_ltc.h"

int main(int argc, char **argv)
{
  if (argc != 3 + CHANNELS) {
    fprintf(stderr, "usage: %s input output altitude_eps hr_eps lat_eps lon_eps\n", argv[0]);
    return 1;
  }

  double epsilon[CHANNELS];
  for (int channel = 0; channel < CHANNELS; channel++) {
    char *end;
    const char *arg = argv[3 + channel];
    epsilon[channel] = strtod(arg, &end);
    if (end == arg || *end || !isfinite(epsilon[channel]) || epsilon[channel] < 0) {
      fprintf(stderr, "error limits must be finite and nonnegative\n");
      return 1;
    }
  }

  FILE *input = fopen(argv[1], "r");
  if (!input) {
    perror(argv[1]);
    return 1;
  }

  size_t count;
  struct Sample *samples = NULL;
  int ok = fscanf(input, "%zu", &count) == 1 && count <= SIZE_MAX / sizeof(*samples);
  if (ok && count) {
    samples = malloc(count * sizeof(*samples));
    ok = samples != NULL;
  }
  for (size_t i = 0; ok && i < count; i++) {
    struct Sample *sample = &samples[i];
    double *value = sample->value;
    ok = fscanf(input, "%lf %lf %lf %lf %lf", &sample->time,
                &value[0], &value[1], &value[2], &value[3]) == 5;
    if (ok) {
      sample->valid = isfinite(sample->time) != 0;
      for (int channel = 0; channel < CHANNELS; channel++)
        sample->valid &= isfinite(value[channel]) != 0;
    }
  }
  char extra;
  ok = ok && fscanf(input, " %c", &extra) == EOF && !ferror(input);
  fclose(input);
  if (!ok) {
    fprintf(stderr, "could not read workout from %s\n", argv[1]);
    free(samples);
    return 1;
  }

  FILE *output = fopen(argv[2], "w");
  if (!output) {
    perror(argv[2]);
    free(samples);
    return 1;
  }

  for (size_t start = 0; start < count;) {
    size_t end = start + 1;
    if (samples[start].valid) {
      while (end < count && samples[end].valid && samples[end].time > samples[end - 1].time)
        end++;
    }
    compress(samples, start, end, epsilon, output);
    start = end;
  }

  ok = !ferror(output);
  if (fclose(output) != 0 || !ok) {
    fprintf(stderr, "could not write indices to %s\n", argv[2]);
    free(samples);
    return 1;
  }
  free(samples);
  return 0;
}
