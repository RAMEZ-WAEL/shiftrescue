"""Choose a search for each change limit and keep the answers consistent.

Small cases go to the exact search, which needs no extra package. What it cannot
finish goes to CP-SAT when that is available, otherwise to the local search in
``improve``. A larger limit never reports a worse plan than a smaller one.
"""
from dataclasses import dataclass, replace
import sys
import time

from .baseline import delay_in_place
from .cpsat import Search, available
from .improve import recover
from .planner import EXACT_OPERATIONS, Slot, check_plan, solve

EXACT_NODES = 10_000  # About 0.1 s. Loading OR-Tools costs more than that.
# CP-SAT measures its effort in deterministic units, so equal input stops at the
# same point on any machine. This rate leaves the wall clock as a safety net.
WORK_PER_SECOND = 0.2
FEWEST_SHARE = 0.4  # Of the budget, for the proof of the fewest changes needed.
FIRST_SHARE = 0.3  # For the largest limit, because its answer helps all others.
LEAST_WORK = 0.0006  # Per operation. Less than this rarely improves a plan.
PASSES = 2
OPEN_STATUS = ("feasible", "unknown")


@dataclass(frozen=True)
class Outcome:
    limit: int
    status: str
    plan: dict[str, Slot] | None
    metrics: tuple[int, int, int, int] | None
    nodes: int
    elapsed_ms: float
    engine: str  # exact, cpsat or local
    bounds: tuple[int, int] | None  # Late orders, then late minutes.
    reproducible: bool


def _spread(limits):
    """The largest limit, the smallest, then midpoints, so a short budget covers the range."""
    order, gaps = [limits[-1], *limits[:1]], [(0, len(limits) - 1)]
    while gaps:
        low, high = gaps.pop(0)
        if high - low > 1:
            middle = (low + high) // 2
            order.append(limits[middle])
            gaps += [(low, middle), (middle, high)]
    return list(dict.fromkeys(order))


def compare(problem, limits, nodes=60_000, seconds=20.0, seeds=(), solver_path=None,
            clock=time.monotonic, progress=None):
    """Yield one Outcome per change limit, smallest limit first.

    ``solver_path`` is the directory of OR-Tools, "" when it is on the normal
    path, or None to do without it. ``nodes`` bounds the exact and the local
    search. CP-SAT is bounded by a deterministic budget derived from ``seconds``.

    ``progress`` receives an unproven Outcome whenever a limit without a final answer
    gets a better plan. A caller that has to stop this search can still use it.
    """
    run = _Comparison(problem, limits, nodes, seconds, seeds, clock, progress)
    if available(solver_path):
        yield from run.exact()
        search = run.open and run.load(solver_path)
        if search:
            yield from run.cpsat(search)
    if run.open:
        yield from run.local()


class _Comparison:
    """``open`` holds the change limits without a final answer, smallest first."""

    def __init__(self, problem, limits, nodes, seconds, seeds, clock, progress=None):
        self.progress, self.told = progress, {}
        self.p, self.nodes, self.clock = problem, nodes, clock
        self.open, self.known = sorted(set(limits)), []
        self.seconds, self.finish = seconds, clock() + seconds
        self.on_time = True
        for plan in seeds:
            self._learn(plan)

    def _learn(self, plan):
        """Keep a plan that the independent check accepts, whatever its changes."""
        if plan:
            try:
                self.known.append((check_plan(self.p, plan, len(self.p.operations)), plan))
            except ValueError:
                pass

    def _best(self, cap):
        """The best known (metrics, plan) that respects the limit, or None."""
        return min((row for row in self.known if row[0][2] <= cap),
                   key=lambda row: (row[0], sorted(row[1].items())), default=None)

    def _close(self, cap, status, best, engine, elapsed, nodes=0, bounds=None):
        self.open.remove(cap)
        metrics, plan = best or (None, None)
        if status == "optimal":
            bounds = metrics[:2]
        elif status == "infeasible":
            bounds = None
        return Outcome(cap, status, plan, metrics, nodes, round(1000 * elapsed, 1), engine,
                       bounds, self.on_time)

    def _tell(self, started):
        """Pass on better plans before they are final."""
        for cap in self.open if self.progress else ():
            best = self._best(cap)
            if best and self.told.get(cap) != best[0]:
                self.told[cap] = best[0]
                self.progress(Outcome(cap, "feasible", best[1], best[0], 0, round(
                    1000 * (self.clock() - started), 1), "cpsat", None, False))

    def _late(self, at):
        """Whether the clock has passed ``at``. A search cut by it is not repeatable."""
        if self.clock() >= at:
            self.on_time = False
            return True
        return False

    def load(self, solver_path):
        try:
            return Search(self.p, solver_path, self.clock)
        except ImportError as error:
            print(f"OR-Tools is present but cannot be loaded: {error}", file=sys.stderr)
            return None

    def exact(self):
        """Prove limits from the smallest up. Stop at the first one that takes too long."""
        if len(self.p.operations) > EXACT_OPERATIONS:
            return
        for cap in list(self.open):
            started = self.clock()
            try:
                result = solve(self.p, cap, min(self.nodes, EXACT_NODES),
                               lambda: self._late(self.finish))
            except ValueError:
                return  # Too many start slots to list. CP-SAT works on ranges.
            self._learn(result.plan)
            if result.status not in ("optimal", "infeasible"):
                return
            yield self._close(cap, result.status, result.plan and (result.metrics, result.plan),
                              "exact", self.clock() - started, result.nodes)

    def local(self):
        """The search of version 19.0.2.0.0, for installations without OR-Tools."""
        for cap in list(self.open):
            started = self.clock()
            # Unused time flows to the remaining, usually harder, limits.
            share = started + max(0.0, self.finish - started) / len(self.open)
            if len(self.p.operations) > EXACT_OPERATIONS:
                # Nothing here can search this size. Report a plan only if one is at hand.
                self._learn(None if self.known else delay_in_place(self.p))
                best = self._best(cap)
                status, nodes = "feasible" if best else "unknown", 0
            else:
                result = recover(self.p, cap, self.nodes, lambda share=share: self._late(share),
                                 [plan for _, plan in self.known])
                self._learn(result.plan)
                best = result.plan and (result.metrics, result.plan)
                status, nodes = result.status, result.nodes
            engine = "exact" if status in ("optimal", "infeasible") else "local"
            yield self._close(cap, status, best, engine, self.clock() - started, nodes)

    def cpsat(self, search):
        """Find the fewest changes needed, then visit the limits in a spread order.

        Proofs carry over. Limits below the fewest changes are impossible. A proven
        plan is also the best for every smaller limit that still allows it. Rows
        wait until the end, because a later plan can improve or refute them.
        """
        size, started = len(self.p.operations), self.clock()
        budget = self.seconds * WORK_PER_SECOND * min(1.0, 100 / size) ** 1.4
        self._learn(delay_in_place(self.p))
        best = self._best(size)
        fewest, plan = search.fewest_changes(
            budget * FEWEST_SHARE, (self.finish - started) / 2, best and best[1])
        self._learn(plan)
        self.on_time &= not search.cut
        for cap in [cap for cap in self.open if cap < fewest]:
            yield self._close(cap, "infeasible", None, "cpsat", self.clock() - started,
                              search.branches)
        self._tell(started)
        answers = {}
        for repeat in range(PASSES):
            order = _spread(self.open) if self.open else []
            if repeat:  # Spend what is left on the limits without a proof.
                order = [cap for cap in self.open if self._final(cap, answers)[1] in OPEN_STATUS]
            for index, cap in enumerate(order):
                if any(row.status == "infeasible"
                       for limit, (row, _) in answers.items() if limit > cap):
                    continue
                share = max(1 / (len(order) - index), 0 if index or repeat else FIRST_SHARE)
                self._answer(search, cap, share, budget - search.used, answers)
                self._tell(started)
        self.on_time &= not search.cut
        for row in reversed([self._final(cap, answers) for cap in reversed(self.open)]):
            yield self._close(*row)

    def _answer(self, search, cap, share, left, answers):
        """Search one limit. Starts from the best known plan and adds to an earlier answer."""
        started, best = self.clock(), self._best(cap)
        work = min(left, max(share * left, len(self.p.operations) * LEAST_WORK))
        row = search.solve(cap, work, (self.finish - started) * min(1.0, 2 * share),
                           best and best[1], self._floor(cap, answers))
        self._learn(row.plan)
        before, spent = answers.get(cap, (None, 0.0))
        if before:
            bounds = [bounds for bounds in (row.bounds, before.bounds) if bounds]
            row = replace(row, nodes=row.nodes + before.nodes, bounds=max(bounds, default=None))
        answers[cap] = row, spent + self.clock() - started

    def _floor(self, cap, answers):
        """Metrics of the nearest proven optimum for a larger limit."""
        proven = [limit for limit, (row, _) in answers.items()
                  if limit > cap and row.status == "optimal"]
        return answers[min(proven)][0].metrics if proven else (0, 0, 0, 0)

    def _final(self, cap, answers):
        """Settle one limit with everything learned, including from larger limits."""
        answer, elapsed = answers.get(cap, (None, 0.0))
        best, floor = self._best(cap), self._floor(cap, answers)
        if best is None:
            impossible = any(row.status == "infeasible"
                             for limit, (row, _) in answers.items() if limit >= cap)
            status = "infeasible" if impossible else "unknown"
        elif answer and answer.status == "optimal" and answer.metrics <= best[0]:
            status = "optimal"
        else:
            status = "optimal" if best[0] == floor else "feasible"
        bounds = max((row.bounds for limit, (row, _) in answers.items()
                      if limit >= cap and row.bounds), default=None)
        if best and bounds and bounds > best[0][:2]:
            print(f"A plan for limit {cap} refutes a proof by CP-SAT", file=sys.stderr)
            status, bounds = "feasible", None
        return cap, status, best, "cpsat", elapsed, answer.nodes if answer else 0, bounds
