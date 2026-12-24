"""Trace selected downstream dependencies. A dependency is a risk, not a delay."""
from collections import defaultdict, deque


def dependent_risks(parents, direct):
    direct = set(direct)
    if not direct <= parents.keys():
        raise ValueError("Unknown affected operation")
    children = defaultdict(set)
    for child, previous in parents.items():
        for parent in previous:
            if parent in parents:
                children[parent].add(child)
    seen = direct.copy()
    todo = deque(direct)
    while todo:
        new = children[todo.popleft()] - seen
        seen.update(new)
        todo.extend(new)
    return seen - direct
