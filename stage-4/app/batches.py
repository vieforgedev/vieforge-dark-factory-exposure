"""Lazy marginal-cost queue for bundles sharing already-paid slots."""

from collections import defaultdict
from heapq import heappop, heappush
from itertools import count


class Batches:
    def __init__(self):
        self.groups = {}
        self.by_slot = defaultdict(set)
        self.by_dep = defaultdict(set)
        self.dirty = set()
        self.queued = {}
        self.heap = []
        self.sequence = count()

    def add(self, dep, keys, choice):
        if keys not in self.groups:
            self.groups[keys] = {}
            for slot in keys:
                self.by_slot[slot].add(keys)
        group = self.groups[keys]
        if dep not in group or choice > group[dep]:
            group[dep] = choice
            self.by_dep[dep].add(keys)
            self.dirty.add(keys)

    def _drop(self, keys):
        group = self.groups.pop(keys)
        self.queued.pop(keys, None)
        self.dirty.discard(keys)
        for dep in group:
            self.by_dep[dep].discard(keys)
        for slot in keys:
            self.by_slot[slot].discard(keys)
        return group

    def remove(self, dep):
        for keys in self.by_dep.pop(dep, set()):
            group = self.groups[keys]
            del group[dep]
            if group:
                self.dirty.add(keys)
            else:
                self._drop(keys)

    def pay(self, slots):
        affected = set().union(*(self.by_slot[slot] for slot in slots))
        # Remove all old groups before merging: a reduced key cannot contain a newly paid slot.
        moved = [(keys - slots, self._drop(keys)) for keys in affected]
        for keys, group in moved:
            for dep, choice in group.items():
                self.add(dep, keys, choice)

    def choose(self, limit):
        for keys in self.dirty:
            if len(keys) > limit:
                self.queued.pop(keys, None)
                continue
            serial = next(self.sequence)
            self.queued[keys] = serial
            value = sum(v for v, _, _ in self.groups[keys].values())
            heappush(self.heap, (bool(keys), -value / max(len(keys), 1), len(keys), tuple(sorted(keys)), serial, keys))
        self.dirty.clear()
        while self.heap:
            *_, serial, keys = heappop(self.heap)
            if self.queued.get(keys) == serial and len(keys) <= limit:
                return keys, self.groups[keys]
        return None
