# CSC705 workout downsampling project

This project asks how much workout data we can drop and still recover useful information about the workout. We tested whether the same small set of samples can preserve speed, heart rate, and the GPS route on Endomondo and University of Twente (TU) data.

The commands and data preparation steps are in the
[experiment guide](experiments/README.md).

## What the algorithms do

A **sample** is one point in a workout. It has a timestamp and may contain readings such as speed, heart rate, altitude, and GPS position. Every algorithm returns the positions of the samples it keeps in the original list. The first position is `0`. We apply the same list of positions to every signal.

To see what was lost, we fill each gap between retained samples with a straight line. A point halfway through the time gap gets a value halfway between the two retained readings. This works with uneven sampling because the calculation uses timestamps. **Retention** is the share of samples kept. At 20% retention, the algorithm keeps roughly one point in five.

### The four baselines

| Method | How it decides what to keep |
|---|---|
| Uniform | Keep every fifth sample by default. Always keep the first and last. |
| MD-LTC infinity norm | Check altitude, heart rate, latitude, and longitude against separate error limits. A proposed segment must fit within each limit. |
| MD-LTC Euclidean | Divide each channel's error by its limit and combine the scaled errors into one score. A proposed segment must fit within that combined limit. |
| Per-channel DLTC | Run the simpler DLTC method on the four channels separately. Keep any sample selected by at least one channel. |

The three error-based baselines use default limits of 1 m for altitude, 1 bpm for heart rate, and 0.00001 degrees for each GPS coordinate. They preserve rows with missing core readings and break the series at missing readings or non-increasing timestamps. The DLTC limits apply to each channel's own segments. The MD-LTC implementations run as small C programs called from Python. The per-channel method is based on Direct Lightweight Temporal Compression.
[Klus et al., 2021](https://doi.org/10.1109/LSENS.2021.3051809)

### The two speed and heart-rate methods

Both methods estimate what a skipped sample would look like if its speed and heart rate were reconstructed from two endpoints. They divide each error by its own scale, square it, and add the two. The scales let speeds and heart rates with different units contribute to one score. For example, a speed error of 3.6 with `speed_scale=3.6` contributes 1 before weighting.

The score gets extra weight when a speed increase is followed by a heart-rate increase, or when both decrease. The method compares the time-weighted average in the 15 seconds before a point with the average in the 15 seconds after it. It divides each change by its signal scale and caps it between −1 and 1. It uses a 20-second HR lag by default and applies the boost near both ends of the paired change. A window that falls outside the workout contributes zero change.
Setting `boost=0` gives every sample equal weight.

- **Greedy** takes a fixed sample budget. It starts with all points and repeatedly removes the one whose removal adds the least total error. It scores every original point between the affected endpoints, including points removed in earlier steps. It gives points with wider time spacing more influence. A priority queue tracks the next removal, and running sums let it score a segment quickly. It stops at exactly the requested count and keeps both ends.
- **Threshold** makes one pass through the workout. For each point, it draws a line from the last retained point to the next original point. It keeps the current point if its score exceeds `theta`. A higher threshold usually keeps fewer points. Later removals can change the final interpolation, so a point skipped early can end up with more error than the threshold.

### The GPS extensions

Speed and heart rate can stay steady while the runner turns. A selector that uses those two readings alone can drop the turn, and the reconstructed route can cut across the corner. We added GPS to both methods in a separate experiment. This brought the total to eight selectors.

The GPS versions convert latitude and longitude to local east/north meters. They compare the recorded position to the position on the time-based straight line. They divide that distance by `gps_scale`, square it, multiply by `beta`, and add it to the speed–HR score. The GPS term has its own weight. Larger `beta` values give the route more influence, and `beta=0` gives the original selection. The GPS scale defaults to 10 m.

## How we measure reconstruction

| Measure | What it tells us |
|---|---|
| Actual retention | The number of retained samples divided by the number of original samples. |
| Speed, HR, and GPS MAE | The average size of the reconstruction error. GPS MAE is a distance in meters. Time weighting gives samples with wider spacing more influence. |
| RMSE | A reconstruction score that gives large mistakes more influence. |
| Bout overlap | How much the original and reconstructed fast periods overlap, divided by the time covered by either set of periods. A bout lasts at least 15 seconds by default and stays at or above `bout_speed`. |
| HR-response error | How much the reconstruction changes the HR rise or fall around a bout. We compare a 15-second pre-bout average with a 15-second average starting after the lag. |

`bout_speed` sets the cutoff for evaluation. `speed_scale` controls how strongly speed affects sample selection. Both take the units of the dataset's speed field.
