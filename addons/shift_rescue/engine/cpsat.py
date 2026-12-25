"""Model one snapshot for OR-Tools CP-SAT and prove or improve a plan.

OR-Tools is optional and is imported only when a search needs it. This module
never trusts the solver. Every plan passes ``check_plan`` and its metrics come
from there. A proof counts only after a second search, which is modelled and
configured differently, has failed to find anything better. docs/algorithm.md
describes the solver fault that made this second search necessary.

Time is counted in grid steps inside the model.
"""
from copy import copy
from dataclasses import dataclass, replace
from importlib.util import find_spec
import math
from pathlib import Path
import sys
import time

from .planner import Result, Slot, _validate, check_plan

SEED = 1
WALL_SECONDS = 60.0  # Safety net. The deterministic budget is meant to end first.
LATE, MINUTES, CHANGES, DRIFT = range(4)
PAIR_LIMIT = 4_000  # Above this the ordering model is too large to help.


@dataclass(frozen=True)
class Answer(Result):
    """``bounds`` is a proven lower limit, in order, for (late orders, late minutes).

    ``work`` is the deterministic time used, in the solver's own unit.
    """
    bounds: tuple[int, int] | None = None
    reproducible: bool = True
    work: float = 0.0


def available(solver_path) -> bool:
    """Tell whether OR-Tools is installed, without importing it.

    ``solver_path`` is a directory, or "" when OR-Tools is on the normal path.
    None means that CP-SAT is switched off.
    """
    if solver_path is None:
        return False
    if solver_path == "":
        return find_spec("ortools") is not None
    return (Path(solver_path) / "ortools" / "sat" / "python" / "cp_model.py").is_file()


def load(solver_path=""):
    """Import CP-SAT. The directory goes last, so it cannot shadow other modules."""
    if solver_path and solver_path not in sys.path:
        sys.path.append(solver_path)
    from ortools.sat.python import cp_model
    return cp_model


def start_ranges(p, op, center, length):
    """Allowed starts on one station as inclusive ranges, in grid steps.

    Closed time, breaks and stops are removed here, so the model needs no
    intervals for them.
    """
    ranges = []
    for w in p.windows:
        if w.center != center:
            continue
        free = [(max(op.release, w.start), w.end - length)]
        for gap in p.blocked:
            if gap.center == center:
                free = [part for low, high in free for part in (
                    (low, min(high, gap.start - length)), (max(low, gap.end), high))]
        ranges += [[low // p.step, high // p.step] for low, high in free if low <= high]
    if op.fixed:
        start = op.original.start // p.step
        return [[start, start]] if any(low <= start <= high for low, high in ranges) else []
    return ranges


def overloaded(p):
    """Whether some work needs more time than its stations have left. Plain counting.

    CP-SAT is slow to see this, because no single station is overloaded for sure.
    """
    free = {}
    for w in p.windows:
        free.setdefault(w.center, set()).update(range(w.start // p.step, w.end // p.step))
    for gap in p.blocked:
        free[gap.center].difference_update(range(gap.start // p.step, gap.end // p.step))
    rows = [(frozenset((op.original.center,) if op.fixed else dict(op.durations)), op)
            for op in p.operations]
    for group in {centers for centers, _ in rows}:
        needed = sum(min(dict(op.durations)[center] for center in centers) // p.step
                     for centers, op in rows if centers <= group)
        if needed > sum(len(free[center]) for center in group):
            return True
    return False


class _Model:
    """Variables and constraints shared by all change limits and stages.

    Each station an operation may use has a start variable of its own. The usual
    model shares one variable, but OR-Tools 9.15 then reports false proofs more
    often. See docs/algorithm.md.

    ``pairwise`` replaces the solver's machine constraint with one ordering
    choice per pair of operations. The confirming search uses it, so both
    searches do not rely on the same part of the solver.
    """

    def __init__(self, cp, p, pairwise=False):
        self.p, self.step = p, p.step
        self.m = m = cp.CpModel()
        self.start, self.at, self.stay, self.shift, self.impossible = {}, {}, {}, {}, False
        self.late, self.overrun, self.pairs = {}, {}, 0
        horizon = max(w.end for w in p.windows) // p.step
        lanes, end = {}, {}
        for op in p.operations:
            options = {center: (length // p.step, start_ranges(p, op, center, length))
                       for center, length in op.durations
                       if not op.fixed or center == op.original.center}
            options = {center: row for center, row in options.items() if row[1]}
            if not options:
                self.impossible = True
                return
            every = cp.Domain.from_intervals([r for _, ranges in options.values() for r in ranges])
            start = self.start[op.key] = m.new_int_var_from_domain(every, "")
            at = self.at[op.key] = {}
            for center, (length, ranges) in options.items():
                chosen, own = None, start
                if len(options) > 1:
                    chosen = m.new_bool_var("")
                    own = m.new_int_var_from_domain(cp.Domain.from_intervals(ranges), "")
                    m.add(own == start).only_enforce_if(chosen)
                at[center] = (chosen, own, ranges[0][0])
                hull = min(r[0] for r in ranges), max(r[1] for r in ranges)
                lanes.setdefault(center, []).append((op.key, length, chosen, hull))
            shortest = min(length for length, _ in options.values())
            end[op.key] = start + shortest
            if len(options) > 1:
                m.add_exactly_one(chosen for chosen, _, _ in at.values())
                end[op.key] = start + shortest + sum(
                    (length - shortest) * at[center][0]
                    for center, (length, _) in options.items() if length > shortest)
            self._stability(op, options, horizon)
        for op in p.operations:
            for key in op.after:
                m.add(self.start[op.key] >= end[key])
        if pairwise:
            self._ordered(lanes, end)
        else:
            self._machine(lanes)
        order = {op.key: op.order for op in p.operations}
        followed = {key for op in p.operations for key in op.after if order[key] == op.order}
        for key, deadline in p.deadlines.items():
            due = deadline // p.step
            late = self.late[key] = m.new_bool_var("")
            overrun = self.overrun[key] = m.new_int_var(0, max(0, horizon - due), "")
            m.add(overrun == 0).only_enforce_if(~late)
            m.add(overrun >= 1).only_enforce_if(late)
            for op in p.operations:
                if op.order == key and op.key not in followed:
                    m.add(end[op.key] <= due + overrun)
        # Each goal in the shared order of priority. Drift is counted in steps.
        moved = sum(1 - stay for stay in self.stay.values())
        self.goals = (
            sum(self.late.values()),
            sum(p.step * self.overrun[key] - deadline % p.step * self.late[key]
                for key, deadline in p.deadlines.items()),
            moved,
            sum(self.shift.values()),
        )

    def within(self, cap):
        """A copy for one change limit. Copying is far cheaper than building."""
        copied = copy(self)
        copied.m = self.m.clone()
        if cap < len(self.p.operations):
            copied.m.add(self.goals[CHANGES] <= cap)
        return copied

    def _machine(self, lanes):
        m = self.m
        for center, lane in lanes.items():
            starts = [self.at[key][center][1] for key, _, _, _ in lane]
            m.add_no_overlap(
                m.new_fixed_size_interval_var(start, length, "") if chosen is None else
                m.new_optional_fixed_size_interval_var(start, length, chosen, "")
                for start, (_, length, chosen, _) in zip(starts, lane, strict=True))

    def _ordered(self, lanes, end):
        """State for each pair that may share a station which one goes first."""
        m, pairs = self.m, {}
        for lane in lanes.values():
            for index, (key, length, chosen, hull) in enumerate(lane):
                for other, size, picked, reach in lane[index + 1:]:
                    if hull[1] + length > reach[0] and reach[1] + size > hull[0]:
                        pairs.setdefault((key, other), []).append(
                            [~literal for literal in (chosen, picked) if literal is not None])
        self.pairs = len(pairs)
        if self.pairs > PAIR_LIMIT:
            return
        for (key, other), unshared in pairs.items():
            before, after = m.new_bool_var(""), m.new_bool_var("")
            m.add(end[key] <= self.start[other]).only_enforce_if(before)
            m.add(end[other] <= self.start[key]).only_enforce_if(after)
            for literals in unshared:
                m.add_bool_or(before, after, *literals)

    def _stability(self, op, options, horizon):
        """Tie "stays" to the original slot and drift to the distance from it."""
        m, origin = self.m, op.original.start // self.step
        start, center = self.start[op.key], op.original.center
        possible = center in options and any(
            low <= origin <= high for low, high in options[center][1])
        if op.fixed or not possible:
            self.stay[op.key] = int(possible)
        else:
            stay = self.stay[op.key] = m.new_bool_var("")
            m.add(start == origin).only_enforce_if(stay)
            if self.at[op.key][center][0] is not None:
                m.add_implication(stay, self.at[op.key][center][0])
        if not op.fixed:
            shift = self.shift[op.key] = m.new_int_var(0, horizon, "")
            m.add(shift >= start - origin)
            m.add(shift >= origin - start)

    def hint(self, plan):
        """Offer a complete assignment, so the search starts from this plan."""
        m, step, finish = self.m, self.step, {}
        for op in self.p.operations:
            slot = plan[op.key]
            finish[op.order] = max(finish.get(op.order, 0), slot.end)
            m.add_hint(self.start[op.key], slot.start // step)
            for center, (chosen, own, unused) in self.at[op.key].items():
                if chosen is not None:
                    m.add_hint(chosen, center == slot.center)
                    m.add_hint(own, slot.start // step if center == slot.center else unused)
            if not isinstance(self.stay[op.key], int):
                m.add_hint(self.stay[op.key], slot == op.original)
            if not op.fixed:
                m.add_hint(self.shift[op.key], abs(slot.start - op.original.start) // step)
        for key, deadline in self.p.deadlines.items():
            m.add_hint(self.late[key], finish[key] > deadline)
            m.add_hint(self.overrun[key], max(0, finish[key] // step - deadline // step))

    def plan(self, solver):
        plan = {}
        for op in self.p.operations:
            center = next(center for center, (chosen, _, _) in self.at[op.key].items()
                          if chosen is None or solver.boolean_value(chosen))
            start = solver.value(self.start[op.key]) * self.step
            plan[op.key] = Slot(center, start, start + dict(op.durations)[center])
        return plan


class _Refuted(Exception):
    """The solver contradicted a plan that the independent check accepts."""


# The first search looks for plans and proofs. The second only repeats proofs.
# Presolve, linear relaxation and clause inprocessing stay off. They gave no
# measurable gain on these models and took part in most false proofs we saw.
_PLAIN = {
    "cp_model_presolve": False, "cp_model_probing_level": 0, "linearization_level": 0,
    "use_sat_inprocessing": False, "use_dual_scheduling_heuristics": False,
}
FIRST = {**_PLAIN, "random_seed": SEED}
SECOND = {**_PLAIN, "random_seed": SEED + 1}
# Too many pairs for the ordering model. Same model again, propagated differently.
SECOND_LARGE = {**SECOND, "use_precedences_in_disjunctive_constraint": False,
                "use_strong_propagation_in_disjunctive": True}
STAGE_SHARE = (0.35, 0.5, 0.4, 0.5)  # Of the work still left when a stage starts.
ROUNDS = 3  # Fresh starts after the second search has found a better plan.


def _canonical(p):
    """The same problem in one fixed order, so input order cannot change a result."""
    return replace(
        p, operations=tuple(replace(op, durations=tuple(sorted(op.durations)),
                                    after=tuple(sorted(op.after)))
                            for op in sorted(p.operations, key=lambda op: op.key)),
        deadlines=dict(sorted(p.deadlines.items())),
        windows=tuple(sorted(p.windows)), blocked=tuple(sorted(p.blocked)))


class Search:
    """Searches on one snapshot for one or more change limits.

    ``cut`` turns true once a wall-clock stop has shaped a result. ``used`` and
    ``branches`` add up over all searches.
    """

    def __init__(self, problem, solver_path="", clock=time.monotonic):
        _validate(problem)
        self.cp, self.p, self.clock = load(solver_path), _canonical(problem), clock
        self.used, self.branches, self.cut = 0.0, 0, False
        self.left = self.stop_at = 0.0
        self.model = _Model(self.cp, self.p)
        self.model.impossible |= overloaded(self.p)
        self.second = None

    def _open(self, work, seconds):
        self.left, self.stop_at = work, self.clock() + seconds

    def _over(self):
        """Whether the budget is used up. Asked before any model is prepared."""
        late = self.stop_at - self.clock() < 0.05
        self.cut |= late
        return late or self.left < 0.001

    def _run(self, model, share, settings):
        """Search once. Returns (status, solver)."""
        cp, work = self.cp, self.left * share
        seconds = max(0.01, self.stop_at - self.clock())
        solver = cp.CpSolver()
        solver.parameters.num_workers = 1  # One thread keeps the search repeatable.
        solver.parameters.max_deterministic_time = work
        solver.parameters.max_time_in_seconds = seconds
        for name, value in settings.items():
            setattr(solver.parameters, name, value)
        status = solver.solve(model.m)
        if status == cp.MODEL_INVALID:
            raise RuntimeError(f"Invalid model: {model.m.validate()}")
        self.left -= solver.deterministic_time
        self.used += solver.deterministic_time
        self.branches += solver.num_branches
        if status not in (cp.OPTIMAL, cp.INFEASIBLE) and solver.wall_time >= seconds - 0.01:
            self.cut = True
        return status, solver

    def _checked(self, model, solver, cap):
        plan = model.plan(solver)
        return check_plan(self.p, plan, cap), plan

    def _units(self, metrics):
        """Metrics as the model counts them. Drift is a whole number of steps."""
        return (*metrics[:DRIFT], metrics[DRIFT] // self.p.step)

    def _improve(self, cap, goal, best, pin=True, share=1.0):
        """Minimize one goal without losing on those before it.

        Returns the best plan known and a claimed lower limit of the goal. The
        limit is None when the solver claims that no plan exists.
        """
        if self.model.impossible:
            return best, None
        if self._over():
            return best, 0
        model = self.model.within(cap)
        if best is not None:
            model.hint(best[1])
            for index, value in enumerate(self._units(best[0])[:goal] if pin else ()):
                model.m.add(model.goals[index] <= value)
        model.m.minimize(model.goals[goal])
        status, solver = self._run(model, share, FIRST)
        if status == self.cp.UNKNOWN:
            return best, 0
        if status == self.cp.INFEASIBLE:
            if best is not None:
                raise _Refuted
            return None, None

        def rank(row):
            return row[0] if pin else (row[0][goal], row[0])

        best = min((row for row in (best, self._checked(model, solver, cap)) if row), key=rank)
        lower = math.ceil(solver.best_objective_bound - 1e-6)
        if self._units(best[0])[goal] < lower:
            raise _Refuted
        return best, lower

    def _confirm(self, cap, target=None, floor=()):
        """Search again for any plan inside the limit, or for one below ``target``.

        A better plan improves some goal while those before it do not get worse,
        which is one yes-or-no question for each goal. Returns (True when nothing
        is possible, else False, and the plan that was found, if any).
        """
        if self.model.impossible:
            return True, None
        questions = [()]
        if target is not None:
            # A goal already at its lower limit needs no question.
            questions = [(*target[:goal], value - 1) for goal, value in enumerate(target)
                         if value > (floor[goal] if target[:goal] == floor[:goal] else 0)]
        for index, ceiling in enumerate(questions):
            if self._over():
                return False, None
            if self.second is None:
                self.second = _Model(self.cp, self.p, pairwise=True)
            ordered = self.second.pairs <= PAIR_LIMIT
            model = (self.second if ordered else self.model).within(cap)
            for goal, value in enumerate(ceiling):
                model.m.add(model.goals[goal] <= value)
            status, solver = self._run(
                model, 1 / (len(questions) - index), SECOND if ordered else SECOND_LARGE)
            if status in (self.cp.OPTIMAL, self.cp.FEASIBLE):
                return False, self._checked(model, solver, cap)
            if status != self.cp.INFEASIBLE:
                return False, None
        return True, None

    def fewest_changes(self, work, seconds, plan=None):
        """Return (a proven minimum number of changes, a plan with few changes or None).

        The minimum exceeds the number of operations when no plan exists at all.
        """
        self._open(work, seconds)
        cap = len(self.p.operations)
        best = None if plan is None else (check_plan(self.p, plan, cap), plan)
        try:
            best, lower = self._improve(cap, CHANGES, best, pin=False, share=0.6)
        except _Refuted:
            return 0, best[1]
        if best is None:
            impossible, best = self._confirm(cap) if lower is None else (False, None)
            return (cap + 1 if impossible else 0), best and best[1]
        if lower:
            impossible, better = self._confirm(lower - 1)
            if better is not None:
                return 0, better[1]
            lower = lower if impossible else 0
        return lower, best[1]

    def solve(self, cap, work, seconds, hint=None, floor=(0, 0, 0, 0)):
        """Return an Answer for one change limit.

        ``hint`` is a valid plan inside the limit. ``floor`` holds the metrics of
        a proven optimum for a larger limit, which no smaller limit can beat.
        """
        self._open(work, seconds)
        used, branches, floor = self.used, self.branches, self._units(floor)
        best = None if hint is None else (check_plan(self.p, hint, cap), hint)
        status, bounds = "unknown", None
        try:
            for _round in range(ROUNDS):
                best, bounds, claimed = self._stages(cap, best, floor)
                if not claimed:
                    break
                proven, better = (self._confirm(cap) if best is None else
                                  self._confirm(cap, self._units(best[0]), floor))
                if proven:
                    status = "infeasible" if best is None else "optimal"
                    break
                if better is None:
                    break
                bounds = None  # The first search was wrong. Start again from the better plan.
                best = min((row for row in (best, better) if row), key=lambda row: row[0])
        except _Refuted:
            bounds = None
        if status == "unknown" and best is not None:
            status = "feasible"
        if status == "infeasible":
            bounds = None
        metrics, plan = best or (None, None)
        return Answer(status, plan, metrics, self.branches - branches, bounds,
                      not self.cut, self.used - used)

    def _stages(self, cap, best, floor):
        """One goal after the other. Returns (best, bounds, whether all is claimed proven)."""
        claimed, bounds = True, tuple(floor[:2])
        for goal in range(4):
            values = best and self._units(best[0])
            known = floor[goal] if best and claimed and values[:goal] == floor[:goal] else 0
            if goal == LATE:
                known = floor[LATE]
            if best is not None and values[goal] <= known:
                lower = known
            else:
                best, lower = self._improve(cap, goal, best, share=STAGE_SHARE[goal])
                if best is None:
                    return None, None, lower is None
                lower = max(lower or 0, known)
            if claimed and goal <= MINUTES:
                bounds = max(bounds, (lower, 0) if goal == LATE else (best[0][LATE], lower))
            claimed = claimed and self._units(best[0])[goal] == lower
        return best, bounds, claimed


def solve_cpsat(problem, cap, *, work=8.0, seconds=WALL_SECONDS, hint=None, solver_path=""):
    """Solve one change limit on its own. ``engine.strategy`` shares work across limits."""
    if type(cap) is not int or cap < 0:
        raise ValueError("Invalid change limit")
    return Search(problem, solver_path).solve(cap, work, seconds, hint)
