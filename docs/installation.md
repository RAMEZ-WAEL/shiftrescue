# Installation and troubleshooting

## Local demo

Linux, Docker with Compose, Python 3.10 or later, 3 GiB of free memory and 12 GB of disk. The first build downloads about 1.5 GB.

```sh
make doctor
make demo
make credentials
```

| Command | What it does |
| --- | --- |
| `make incident` | Opens a fresh disruption. Uses new orders if the last plan was decided |
| `make shop` | Adds a print shop with 48 work orders and four prepared scenarios. A comparison takes about half a minute. `python3 tools/stack.py shop 62` builds 248 |
| `make stop` | Stops everything and keeps the demo database |

The demo listens on `127.0.0.1` only. It prefers port 38069 and takes the next free one if needed. Logins are generated per checkout in `.local/`, which Git and the package exclude.

### Small or shared machines

`make verify` runs one check at a time below 8 CPUs, two below 12 and three from there on. Two CPUs are enough, it only takes longer. Every check is the same.

To leave room for other work, limit the CPUs. The containers then stay on them too:

```sh
taskset -c 0,1 make verify
```

Building the images is not covered by this limit.

## An existing Odoo 19 server

1. Copy `addons/shift_rescue` to your addons path. The only dependency is Manufacturing (`mrp`).
2. Update the apps list and install ShiftRescue. Give people the role Viewer, Planner or Supervisor.
3. Optional: install OR-Tools for selections above 32 operations. Keep it apart from Odoo's own packages:

```sh
python3 -m pip install --require-hashes --only-binary=:all: \
    --target /opt/solver -r docker/requirements/solver.txt
```

Set `SHIFT_RESCUE_SOLVER_PATH=/opt/solver` in the environment of the Odoo service. The path is a server setting on purpose. No user can change which code runs.

4. Set `limit_time_real_cron` to 300 or more. The search runs in a scheduled job for up to 120 seconds.
5. Allow at least one cron thread. The search process used up to 130 MB in the benchmark. It may map 2 GB of address space, so do not set a lower limit on that.

The database user needs the right to create triggers on its own tables. The usual Odoo owner has it.

**Update:** replace the directory and run `odoo -u shift_rescue`. Stored scenarios, plans and the audit trail stay as they are. A plan approved with 19.0.2.0.0 is refused as out of date, because the input format changed. Compare again. The step from 19.0.3.0.0 to 19.0.3.0.1 changes texts only.

**Uninstall:** use the Apps menu. Work orders stay as they are. The addon's own records are deleted.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| *does not start and end on the 15-minute grid* | Choose a finer grid, or correct the dates |
| *is not planned yet* | Plan the manufacturing order first |
| *has no dated supply for the required quantity* | Confirm the receipt, or leave out the order |
| *Dependencies outside the selected orders are not supported* | Also select the order it depends on |
| *Compare at most 32 at a time* | OR-Tools was not found. Check `SHIFT_RESCUE_SOLVER_PATH` |
| The page says a repeat can give another plan | The clock ended the search. Raise the search time. 60 seconds is enough for 250 operations |
| `all predefined address pools have been fully subnetted` | Docker has no address range left for new networks. Each environment needs two. Stop a Compose project you no longer need with `docker compose down` |
| The search never starts | No cron thread. Set `max_cron_threads` to 1 or more |
| *The search was stopped at its resource limit* | Finished limits are shown. Raise the search time or select fewer orders |
| *Someone is changing these work orders right now* | Another transaction is open. Try again |
| *Out of date* | The list names what changed. Choose **Start a revision** |
| The demo port is taken | The next free port is used and printed |
| An image cannot be built | The first build needs internet access to Docker Hub, PyPI and npm |

Logs are in `.local/<stack>/`. A failed command names the file.

## Updating pinned dependencies

Nothing is resolved at build time. `make lint` fails on an image without a digest, an action without a commit or a package without a hash.

| Dependency | Where | How to update |
| --- | --- | --- |
| Images | `compose.yaml`, `docker/*.Dockerfile`, `tools/verify.py` | Pull the new tag, copy the digest from `docker inspect --format '{{index .RepoDigests 0}}' IMAGE` |
| Python packages | `docker/requirements/*.in` | Edit the version, then run `pip-compile --generate-hashes --strip-extras -o solver.txt solver.in` with Python 3.12 |
| axe-core | `docker/browser.Dockerfile` | Compare the archive with the integrity value of the npm registry, then set its SHA-256 |
| GitHub Actions | `.github/workflows/ci.yml` | `git ls-remote https://github.com/actions/checkout 'refs/tags/v4*'`, then use the full commit |

Run `make verify` afterwards. A new OR-Tools version may return a different plan of equal quality, so also run `python3 tools/benchmark.py --full` and review the result.
