# Semantic Feature Preservation in Multivariate Fitness Activity Compression

Done for my Design and Analysis of Computer Algorithms class. 

How much data can you remove from a recorded workout and still tell when a runner sped up and how their heart rate responded? This project compares ways to retain a subset of workout samples and reconstruct speed, heart rate, and GPS position from them. It includes two sample-selection methods that prioritize sustained changes in speed and the heart-rate response that follows, plus variants that also account for the GPS route.

## What we found

On 17,519 FitRec running workouts, the speed and heart-rate greedy method achieved 85.23% overlap between original and reconstructed periods of sustained effort at a 20% sample-retention target. The Euclidean version of the Multi-Dimensional Lightweight Temporal Compression (MD-LTC) baseline reached 76.68%. Adding GPS to the greedy method reduced mean position error from 19.41 m to 3.25 m, with effort-period overlap of 79.19%.

## Run the experiments

Use Python 3.10 or later, `make`, and a C compiler. From the repository root, run `make` to build the two native MD-LTC baselines. The [experiment guide](experiments/README.md) covers preparing the workout data, installing benchmark dependencies, and running the comparisons. The datasets are stored separately from the repository.

## AI Usage Disclosure

OpenAI Codex was used to help create and debug scripts for running experiments throughout the project. It also was used to generate the README file for the experiments. No form of AI was used to write substantial portions of the paper nor for the work of designing our algorithms.