# Verification

Run on 25 December 2026, on one Linux machine that also ran other work. All data is synthetic.

## Revision and environment

- Addon version 19.0.3.0.0
- Source SHA-256 `267069d2982053ccb54bd45eae6ec07989fab8be681f59b1b93f7e40f61a27ac`. It covers every published file except this folder and the README. `tools/verify.py` computes it.
- Odoo 19.0-20261215 Community, PostgreSQL 17.12, nginx 1.29, OR-Tools 9.15.6755, Playwright 1.66.1, axe-core 4.14.1
- Images are pinned by digest, Python packages by hash and GitHub Actions by commit
- Docker 29.10.1, Compose 5.8.1, AMD Ryzen 7 2700X, 23 GiB of memory

## Result

`make verify` passed in 589 seconds: 207 tests, 166 browser checks, no skips.

| Group | Count |
| --- | ---: |
| Engine tests, including an exhaustive oracle and 250 operations | 77 |
| Tests inside Odoo (access 16, apply 15, compare 19, factory 19, report 13, snapshot 23, wizard 5) | 110 |
| Transaction tests on independent database connections | 20 |
| Browser checks in Odoo | 166 |

The run also covers a clean installation, a second seed, an update, an uninstall, a restart, 40 scenarios in the offline demo and a short benchmark. It upgrades a database of release 19.0.2.0.0 and compares 55 records. A suite that runs fewer tests than it defines, or skips one, fails the command.

A browser journey that fails is repeated once, and only if the disk of the machine stood still for more than 10 seconds while it ran. No journey was repeated in this run.

[verify.json](evidence/verify.json) holds the raw summary with the name of every browser check.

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
| S10 | Benchmark against a baseline, explicit limits, no search in a web request | PASS | [Benchmark](benchmark.md), `test_compare` |
| S11 | Lint, test discovery, version pins, CI definition, local execution | PASS | `make verify` |
| S11 | Hosted CI | NOT RUN | The repository has not been published |
| S12 | Extract the archive, then demo and verify on new ports and volumes | Recorded outside | `rehearsal.json` beside the archive, written by `make rehearse` |

An archive cannot contain the result of its own rehearsal, so S12 has no status here.

Added in this release:

| Requirement | Status | Evidence |
| --- | --- | --- |
| Booking during an apply or just before its commit | PASS | `tools/transactions.py`, with two counterexamples |
| Upgrade from 19.0.2.0.0, old plan readable, new plan applied | PASS | `run_upgrade` in `tools/verify.py` |
| Several stops, maintenance, material shortage, station speed, started work, conflicting deadlines | PASS | `test_factory` on native records |
| 250 operations within the limits for time and memory | PASS | `tests/`, `run_scale` in `tools/verify.py`, [benchmark](benchmark.md) |
| axe-core without violations in 16 states | PASS | `tests_browser/` |
| Arabic, right-to-left layout, dark palette, 390 px width | PASS | languages and layout journeys |

## Odoo side by size

Synthetic print shop, one run. Queries are exact. Times vary with the load of the machine.

| Operations | Snapshot queries | ms | Page queries | ms | Approve queries | ms | Apply queries | ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 32 | 41 | 85 | 24 | 52 | 48 | 60 | 146 | 298 |
| 248 | 41 | 176 | 16 | 132 | 48 | 255 | 154 | 715 |

`make verify` fails when a step needs more queries than its fixed limit.

## Not covered

- No session with a real screen reader took place. Accessible names, roles and live regions are checked by axe-core and in the accessibility tree.
- axe-core checks the recovery page, not Odoo's own menu bar around it.
- Odoo Community has no dark theme. The dark check adds a dark palette in a test database. Enterprise's theme was not tested.
- The Arabic text has not been reviewed by a second person.
- CI has never run on GitHub.
- No production data, real plant or load with many simultaneous users was tested.

## Repeat it

```sh
make doctor
make verify
make package
make rehearse
```

The upgrade check needs the archive of release 19.0.2.0.0 in `releases/19.0.2.0.0/`. Without it, `make verify` prints *NOT RUN* for that step and continues.
