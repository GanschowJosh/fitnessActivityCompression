/*
 * Slope bounds adapted from stream-summarization/Experiment1/Infinity-norm.c.
 *
 * MIT License
 *
 * Copyright (c) 2018 /bin
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

#include <math.h>

#include "md_ltc.h"

void compress(const struct Sample *samples, size_t start, size_t end,
              const double epsilon[CHANNELS], FILE *output)
{
  fprintf(output, "%zu\n", start);
  while (start + 1 < end) {
    double lower[CHANNELS] = {-INFINITY, -INFINITY, -INFINITY, -INFINITY};
    double upper[CHANNELS] = {INFINITY, INFINITY, INFINITY, INFINITY};
    size_t last = start + 1;

    for (size_t i = start + 1; i < end; i++) {
      double elapsed = samples[i].time - samples[start].time;
      int endpoint_fits = 1;
      int bounds_overlap = 1;
      for (int channel = 0; channel < CHANNELS; channel++) {
        double change = samples[i].value[channel] - samples[start].value[channel];
        double slope = change / elapsed;
        if (slope < lower[channel] || slope > upper[channel])
          endpoint_fits = 0;
        lower[channel] = fmax(lower[channel], (change - epsilon[channel]) / elapsed);
        upper[channel] = fmin(upper[channel], (change + epsilon[channel]) / elapsed);
        if (lower[channel] > upper[channel])
          bounds_overlap = 0;
      }

      // The fitted line must end at an actual sample to return its index.
      if (endpoint_fits)
        last = i;
      if (!bounds_overlap)
        break;
    }

    fprintf(output, "%zu\n", last);
    start = last;
  }
}
