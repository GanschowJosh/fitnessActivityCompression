#ifndef MD_LTC_H
#define MD_LTC_H

#include <stdio.h>

enum { CHANNELS = 4 };

struct Sample {
  double time;
  double value[CHANNELS];
  int valid;
};

void compress(const struct Sample *samples, size_t start, size_t end,
              const double epsilon[CHANNELS], FILE *output);

#endif
