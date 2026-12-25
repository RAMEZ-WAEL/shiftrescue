# Benchmark

This page compares the current search with the one in version 19.0.2.0.0. All workloads are synthetic. How the search works is in [algorithm.md](algorithm.md).

The numbers were measured with 19.0.3.0.0. The engine in 19.0.3.0.1 is the same code, so the full benchmark was not repeated.

## Method

- **Same terms.** Each measurement is one worker process, pinned to one CPU, with 20 s for all change limits of a case.
- **Old search, as shipped.** 60,000 nodes per limit, the default of 19.0.2.0.0.
- **Old search, same time.** The old search stops by node count. Here it gets as many nodes as fit into about 20 s at 70,000 nodes per second. It finished within the limit. From 12 operations on it used more time than the current search.
- **Repeats.** Three runs per case. Tables show the median. All three runs gave identical plans in every case.
- **Checks.** Every plan was checked again outside the worker.
- **Machine.** AMD Ryzen 7 2700X, Python 3.12.3, OR-Tools 9.15.6755. Other jobs were running. The load average was 18.5 before and 8.2 after, on 16 threads.

The workloads:

| Case | Description |
| --- | --- |
| Notebook case | The reference case with three orders |
| One stop | Two binders of equal speed, one packer, one binder stops for 90 minutes. The cases with 12, 20 and 32 operations are the ones published with 19.0.2.0.0 |
| More work than time | The same shop with a 180-minute stop and no time after the last job. No plan exists |
| Almost no spare time | The same with a 150-minute stop. The binders have 870 minutes for 840 minutes of work |
| Three stops, two shifts | Stations of different speed for cutting, binding and packing. Three stations stop in the first shift. Orders have 0 to 60 minutes of slack |

## Results

![Late minutes by change limit for both searches](images/benchmark-quality.svg)

A plan with fewer late orders ranks higher, even if it has more late minutes.

| Operations | Case | Limit | 19.0.2.0.0, same time | Current |
| ---: | --- | ---: | --- | --- |
| 6 | Notebook case | 1 | proven impossible | proven impossible |
| 6 | Notebook case | 2 | 1 late, 60 min, 2 changed, proven | 1 late, 60 min, 2 changed, proven |
| 6 | Notebook case | 3 | 0 late, 0 min, 3 changed, proven | 0 late, 0 min, 3 changed, proven |
| 6 | Notebook case | 4 | 0 late, 0 min, 3 changed, proven | 0 late, 0 min, 3 changed, proven |
| 10 | One stop | 2 | proven impossible | proven impossible |
| 10 | One stop | 4 | 1 late, 60 min, 4 changed, proven | 1 late, 60 min, 4 changed, proven |
| 10 | One stop | 6 | 1 late, 15 min, 5 changed, proven | 1 late, 15 min, 5 changed, proven |
| 12 | One stop | 2 | proven impossible | proven impossible |
| 12 | One stop | 4 | 1 late, 90 min, 4 changed, proven | 1 late, 90 min, 4 changed, proven |
| 12 | One stop | 6 | 1 late, 15 min, 6 changed, proven | 1 late, 15 min, 6 changed, proven |
| 12 | One stop | 8 | 0 late, 0 min, 8 changed, proven | 0 late, 0 min, 8 changed, proven |
| 20 | One stop | 4 | no answer | 2 late, 255 min, 4 changed, proven |
| 20 | One stop | 8 | 2 late, 45 min, 8 changed, not proven | 1 late, 15 min, 8 changed, proven |
| 20 | One stop | 12 | 0 late, 0 min, 9 changed, not proven | 0 late, 0 min, 9 changed, proven |
| 20 | More work than time | 12 | no answer | proven impossible |
| 20 | More work than time | 20 | no answer | proven impossible |
| 32 | One stop | 4 | no answer | 2 late, 690 min, 4 changed, proven |
| 32 | One stop | 8 | no answer | 1 late, 300 min, 8 changed, proven |
| 32 | One stop | 12 | no answer | 1 late, 60 min, 11 changed, proven |
| 32 | One stop | 16 | 3 late, 150 min, 14 changed, not proven | 0 late, 0 min, 13 changed, proven |
| 32 | Almost no spare time | 32 | no answer | no answer |
| 32 | Three stops, two shifts | 4 | no answer | proven impossible |
| 32 | Three stops, two shifts | 6 | 2 late, 315 min, 5 changed, not proven | 2 late, 180 min, 5 changed, proven |
| 32 | Three stops, two shifts | 12 | 2 late, 315 min, 5 changed, not proven | 2 late, 180 min, 5 changed, proven |
| 50 | Three stops, two shifts | 8 | size not accepted | proven impossible |
| 50 | Three stops, two shifts | 10 | size not accepted | 3 late, 780 min, 10 changed, proven |
| 50 | Three stops, two shifts | 14 | size not accepted | 3 late, 675 min, 14 changed, proven |
| 50 | Three stops, two shifts | 20 | size not accepted | 2 late, 570 min, 19 changed, proven |
| 100 | Three stops, two shifts | 12 | size not accepted | proven impossible |
| 100 | Three stops, two shifts | 16 | size not accepted | 3 late, 1500 min, 16 changed, not proven |
| 100 | Three stops, two shifts | 24 | size not accepted | 2 late, 990 min, 24 changed, not proven |
| 100 | Three stops, two shifts | 36 | size not accepted | 2 late, 735 min, 36 changed, not proven |
| 250 | Three stops, two shifts | 12 | size not accepted | proven impossible |
| 250 | Three stops, two shifts | 20 | size not accepted | 3 late, 4080 min, 20 changed, not proven |
| 250 | Three stops, two shifts | 30 | size not accepted | 3 late, 1530 min, 28 changed, not proven |
| 250 | Three stops, two shifts | 50 | size not accepted | 2 late, 1095 min, 49 changed, not proven |

19.0.2.0.0 refuses more than 32 operations, so there is nothing to compare above that size. For scale, moving work later on its own station without a change limit gives 8 late orders with 50 operations, 18 with 100 and 41 with 250.

## Time and memory

![Time and proven limits by size for both searches](images/benchmark-time.svg)

Seconds as median wall time / slowest run / median CPU time.

| Operations | Case | 19.0.2.0.0 as shipped | 19.0.2.0.0, same time | Current | Peak MB, old | Peak MB, current |
| ---: | --- | --- | --- | --- | ---: | ---: |
| 6 | Notebook case | 0.08 / 0.09 / 0.08 | 0.09 / 0.09 / 0.08 | 0.07 / 0.1 / 0.07 | 18 | 18 |
| 10 | One stop | 0.14 / 0.15 / 0.14 | 0.15 / 0.16 / 0.15 | 0.18 / 0.19 / 0.18 | 18 | 18 |
| 12 | One stop | 0.96 / 0.98 / 0.94 | 0.93 / 0.99 / 0.92 | 0.77 / 1.4 / 0.76 | 18 | 97 |
| 20 | One stop | 1.96 / 2.21 / 1.95 | 6.91 / 7.13 / 6.86 | 0.94 / 1.02 / 0.93 | 18 | 99 |
| 20 | More work than time | 0.78 / 0.81 / 0.77 | 7.01 / 7.31 / 6.97 | 0.72 / 0.76 / 0.72 | 18 | 89 |
| 32 | One stop | 3.05 / 3.09 / 3.03 | 12.15 / 12.17 / 12.09 | 5.79 / 5.79 / 5.74 | 18 | 101 |
| 32 | Almost no spare time | 0.76 / 0.78 / 0.76 | 17.68 / 17.7 / 17.55 | 12.34 / 13.06 / 12.26 | 18 | 100 |
| 32 | Three stops, two shifts | 3.14 / 3.17 / 3.12 | 12.43 / 14.07 / 12.37 | 1.17 / 1.25 / 1.16 | 19 | 98 |
| 50 | Three stops, two shifts | - | - | 7.84 / 9.89 / 7.77 | - | 104 |
| 100 | Three stops, two shifts | - | - | 19.81 / 20.18 / 19.4 | - | 109 |
| 250 | Three stops, two shifts | - | - | 10.6 / 10.74 / 10.55 | - | 127 |

## More seeds

One instance can mislead. Each row covers eight other seeds with one change limit and 10 s per run. Each search ran once.

| Case | Operations | Limit | Current against 19.0.2.0.0, same time |
| --- | ---: | ---: | --- |
| One stop | 12 | 4 | 8 the same, both proven |
| One stop | 20 | 7 | 7 better, 1 the same with a proof added |
| One stop | 32 | 12 | 7 better, 1 the same with a proof added |
| Three stops, two shifts | 32 | 12 | 8 better |

The current search proved 31 of the 32 results. The old search proved the 8 with 12 operations. In four cases it found no plan. In one of the better plans, late orders went from 2 to 1 while late minutes went from 90 to 150.

## Many limits at once

The cases above ask for one to four limits. Odoo asks for a range, from zero to the number of allowed changes. This table repeats the plant cases that way, with every operation allowed to change. Two runs each, median time.

| Operations | Limits | Time limit s | Wall s | CPU s | Repeatable | Proven limits |
| ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 32 | 13 | 20 | 1.05 | 1.04 | yes | 13 of 13 |
| 32 | 5 | 20 | 1.29 | 1.28 | yes | 5 of 5 |
| 50 | 13 | 20 | 8.74 | 8.68 | yes | 12 of 13 |
| 50 | 5 | 20 | 2.22 | 2.21 | yes | 5 of 5 |
| 100 | 13 | 20 | 18.78 | 18.68 | **no** | 2 of 13 |
| 100 | 5 | 20 | 16.32 | 16.24 | yes | 1 of 5 |
| 100 | 13 | 60 | 48.86 | 48.54 | yes | 2 of 13 |
| 100 | 5 | 60 | 37.31 | 37.11 | yes | 1 of 5 |
| 250 | 13 | 20 | 23.08 | 19.95 | **no** | 1 of 13 |
| 250 | 5 | 20 | 20.15 | 20.04 | **no** | 1 of 5 |
| 250 | 13 | 60 | 60.41 | 59.56 | **no** | 1 of 13 |
| 250 | 5 | 60 | 42.61 | 42.39 | yes | 1 of 5 |

Odoo therefore compares 13 limits up to 50 operations and 5 above. With 5 limits, 100 operations are repeatable in the default 20 s. For 250 operations, set 60 s.

More time does not always give a better plan at this size. With 250 operations and all changes allowed, 20 s found 1 late order and 645 minutes in the reported run. 60 s found 2 late orders and 315 minutes. The page tells the user when the clock ended a search. Raw results are in [benchmark-13-limits.json](evidence/benchmark-13-limits.json) and [benchmark-5-limits.json](evidence/benchmark-5-limits.json).

## Reading

- **Up to 10 operations nothing changed.** The exact search answers these cases in both versions.
- **At 12 operations both are close**, 0.8 s against 0.9 s, with the same results. Loading OR-Tools takes about half of that time.
- **It needs more memory**, about 100 to 130 MB against 18 MB.
- **From 20 to 32 operations** it proves limits for which the old search had no plan or a worse one.
- **At 50 operations** all four limits were proven.
- **At 100 and 250 operations** only the impossible limit was proven. The other plans are valid and may be far from the best. At 250 operations the proven lower bound is one late order, and the plans have two or three.
- **With 13 limits, 100 operations and more are weak.** Fewer limits give each one more time.
- **Almost no spare time** defeats both searches. The answer is *unknown*.

## Limits of this benchmark

- The generators were written for this project. Real plants will differ.
- The current search was tuned on some of these cases. The extra seeds were not used for tuning.
- Times depend on the machine and its load. Plans do not, unless the wall clock ends a search. Such rows carry `reproducible: false`. In the main run the case with 100 operations has them, because one of three runs reached the limit of 20 s. Its plans were the same in all three.
- Two earlier full runs on the same day gave the same status and metrics for every row above. The first had worse times: the case with 250 operations had a median of 29.7 s of wall time with 12.7 s of CPU time, over the limit of 20 s. The process had been waiting, not computing. Later that day, unrelated servers on the same machine stopped answering for up to 47 s while the system reported heavy waiting for disk. That fits, but does not prove the cause. That run kept only medians, so the tool now records every run. In a separate test with three other processes on the same CPU, the limit held at 20.1 s. Odoo stops a worker 5 s after its limit.
- Above 32 operations there is no second engine to compare with. The plans are checked, but their distance from the best is known only through the lower bound.

## Repeat it

OR-Tools is in the project's Odoo image. Without it, the tool measures only the old search and says so.

```sh
python3 -B tools/benchmark.py result.json
python3 -B tools/benchmark.py --full result.json --charts docs/images
python3 -B tools/benchmark.py --spread 5 result.json
```

The first command takes about half a minute, the second about 10 minutes, the third about 6. Raw results are in [benchmark.json](evidence/benchmark.json). The results published with 19.0.2.0.0 are in [benchmark-19.0.2.0.0.json](evidence/benchmark-19.0.2.0.0.json). Its rows for 12, 20 and 32 operations match the as-shipped results of this run.
