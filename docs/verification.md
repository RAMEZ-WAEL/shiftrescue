# Verification

Run on 24 December 2026, on one Linux machine. All data is synthetic.

## Revision and environment

- Addon version 19.0.2.0.0
- Source SHA-256 `586fc0595df3097cbaa4885c9c382137a6f5de9547f95c49d420859648fb8c3c`. It covers every published file except this folder and the README. `tools/verify.py` computes it.
- Odoo 19.0-20261215 Community, PostgreSQL 17.12, nginx 1.29, Playwright 1.66.1. Digests are pinned in `compose.yaml` and `docker/browser.Dockerfile`.
- Ruff 0.17.8 and actionlint 1.7.7, pinned by tag
- Docker 29.10.1, Compose 5.8.1, AMD Ryzen 7 2700X, 23 GiB of memory

## Result

`make verify` passed in 262 seconds: 135 tests, 67 browser checks, no skips.

| Group | Count |
| --- | ---: |
| Engine tests, including 100 random cases against an exhaustive oracle | 43 |
| Tests inside Odoo (access 16, apply 15, compare 16, report 9, snapshot 23, wizard 5) | 84 |
| Transaction tests on independent database connections | 8 |
| Browser checks in Odoo | 67 |

The run also checks 40 scenarios in the offline demo, a clean installation, a second seed, an update and a restart. A suite that runs fewer tests than it defines, or skips one, fails the command.

[verify.json](evidence/verify.json) holds the raw summary with the name of every browser check. [benchmark.json](evidence/benchmark.json) holds the measurements.

## Release matrix

| ID | Requirement | Status | Evidence |
| --- | --- | --- | --- |
| S01 | Clean install, seed twice, restart, update, records kept | PASS | `tools/lifecycle.py`, restart step in `tools/verify.py` |
| S02 | Three orders, six work orders, source fields, scan without changes | PASS | `test_snapshot`, `test_wizard` |
| S03 | Limits 2 and 3 from live input, no outage, locked 103, changed deadline | PASS | `test_compare`, recovery journey |
| S04 | Oracle, durations, blocked time, cycle, break, timezone, conflict | PASS | `tests/`, `test_snapshot` |
| S05 | Approve, apply and re-read slots, dates, reservations, quantities, other work | PASS | `test_apply`, recovery journey |
| S06 | Refusal after work starts or a booking arrives, no writes | PASS | `test_apply`, stale journey |
| S07 | Concurrent approvals and applies, repeat, rollback | PASS | `tools/transactions.py`, `test_apply` |
| S08 | Roles, direct writes, ordinary user, two companies, report access | PASS | `test_access`, `test_report`, access journey |
| S09 | Browser journey, stale refusal, narrow screen, accessibility, PDF | PASS | `tests_browser/` |
| S10 | Benchmark against a baseline, explicit limits, no search in a web request | PASS | Table below, `test_compare` |
| S11 | Lint, test discovery, version pins, CI definition, local execution | PASS | `make verify` |
| S11 | Hosted CI | NOT RUN | The repository has not been published |
| S12 | Extract the archive, then demo and verify on new ports and volumes | Recorded outside | `rehearsal.json` beside the archive, written by `make rehearse` |

An archive cannot contain the result of its own rehearsal, so S12 has no status here.

## Benchmark

Python 3.14.10, AMD Ryzen 7 2700X Eight-Core Processor, 60000 nodes per limit, median of 3

| Case | Method | Limit | Status | Late orders | Late min | Changes | Nodes | ms |
| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| Notebook case, 6 operations | Delay in place | - | policy | 1 | 90 | 2 | 0 | - |
| Notebook case, 6 operations | Search | 2 | optimal | 1 | 60 | 2 | 51 | 0.6 |
| Notebook case, 6 operations | Search | 3 | optimal | 0 | 0 | 3 | 44 | 0.4 |
| Notebook case, 6 operations | Search | 4 | optimal | 0 | 0 | 3 | 44 | 0.4 |
| 12 operations | Delay in place | - | policy | 1 | 90 | 4 | 0 | - |
| 12 operations | Search | 2 | infeasible | - | - | - | 35 | 1.3 |
| 12 operations | Search | 4 | optimal | 1 | 90 | 4 | 15430 | 161.4 |
| 12 operations | Search | 6 | optimal | 1 | 15 | 6 | 25026 | 131.4 |
| 12 operations | Search | 8 | feasible | 1 | 15 | 6 | 38714 | 217.5 |
| 20 operations | Delay in place | - | policy | 3 | 90 | 9 | 0 | - |
| 20 operations | Search | 4 | unknown | - | - | - | 35000 | 429.7 |
| 20 operations | Search | 8 | feasible | 2 | 45 | 8 | 54352 | 633.3 |
| 20 operations | Search | 12 | feasible | 0 | 0 | 10 | 40297 | 340.5 |
| 32 operations | Delay in place | - | policy | 4 | 165 | 15 | 0 | - |
| 32 operations | Search | 4 | unknown | - | - | - | 35000 | 455.7 |
| 32 operations | Search | 8 | unknown | - | - | - | 35000 | 474.7 |
| 32 operations | Search | 12 | unknown | - | - | - | 35000 | 501.1 |
| 32 operations | Search | 16 | feasible | 3 | 150 | 14 | 60000 | 856.7 |

*Delay in place* keeps every station and starts work later. It is a simple policy for comparison, not Odoo's planner, and it has no change limit. *Feasible* means best found, not proven. *Unknown* means the search stopped without a plan, so one may still exist.

The search is weak at tight limits on large selections. With 32 operations it found nothing up to 12 changes.

## Not covered

- An axe-core scan and a screen reader test were not run. The browser checks cover names, target size, contrast, visible focus, keyboard use and overflow.
- Dark mode, right-to-left layout and other languages were not tested.
- The failed, connection-lost and own-proposal screens have no browser check. The server rules behind failed applies and own proposals are tested in Odoo.
- No production data, real plant or load with many simultaneous users was tested.

## Repeat it

```sh
make doctor
make verify
make package
make rehearse
```
