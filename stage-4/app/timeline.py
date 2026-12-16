"""Indexed projections of accepted requests, queried in moment order."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from math import inf

from app.versions import fix_by, inside_parsed, parse_ranges, parse_version


@dataclass(slots=True)
class Exposure:
    deployment_id: str
    advisory_id: str
    package: str
    version: str
    opened_day: int
    fix_by: int
    severity: int
    exploited: bool
    accepted_until: int | None

    def overdue(self, day):
        return self.accepted_until is None and day > self.fix_by


def at(rows, day):
    return len(rows) - 1 if day is None else bisect_right(rows, (day, inf)) - 1


def project(changes, previous, scan):
    day, seq, running = scan
    for package, version in running.items():
        if previous.get(package) != version:
            changes[package].append((day, seq, version))
    for package in previous.keys() - running.keys():
        changes[package].append((day, seq, None))


class ScanIndex:
    def __init__(self, scans=()):
        self.scans = list(map(tuple, scans))
        self.prefix_max = []
        self.changes = defaultdict(list)
        previous = {}
        maximum = 0
        for scan in self.scans:
            project(self.changes, previous, scan)
            previous = scan[2]
            maximum = max(maximum, scan[1])
            self.prefix_max.append(maximum)
        self._prefix = None

    def insert(self, scan):
        if self.scans and scan[:2] < self.scans[-1][:2]:
            self.scans.insert(bisect_right(self.scans, scan), scan)
            self.__init__(self.scans)
        else:
            project(self.changes, self.scans[-1][2] if self.scans else {}, scan)
            self.scans.append(scan)
            self.prefix_max.append(max(self.prefix_max[-1] if self.prefix_max else 0, scan[1]))
        self._prefix = None

    def view(self, day, cut):
        i = at(self.scans, day)
        if i < 0:
            return None, {}, self.changes
        if cut < self.prefix_max[i]:
            if self._prefix is None or self._prefix[0] != cut:
                self._prefix = cut, ScanIndex(s for s in self.scans if s[1] <= cut)
            return self._prefix[1].view(day, inf)
        scan = self.scans[i]
        return scan[0], scan[2], self.changes


def opened(versions, i, revisions, j, eco):
    """Walk the current open interval backwards to the first uncovered moment."""
    while True:
        scan, revision = versions[i], revisions[j]
        if scan[:2] > revision[:2]:
            start = scan[0]
            i -= 1
        else:
            start = revision[0]
            j -= 1
        if i < 0 or j < 0 or versions[i][2] is None or revisions[j][2] is None:
            return start
        if not inside_parsed(parse_version(versions[i][2], eco), revisions[j][2]):
            return start


class Timeline:
    def __init__(self, events=(), scans=None, revisions=None, flags=None, acceptances=None, advisories=None):
        self.events = list(events)
        self.watermarks = []
        self.crossings = []
        for seq, day, *_ in self.events:
            self._crossing(seq, day)
        self.scans = {dep: ScanIndex(rows) for dep, rows in (scans or {}).items()}
        self.revisions = revisions or {}
        self.parsed = {}
        for aid, rows in self.revisions.items():
            eco = advisories[aid]["ecosystem"]
            self.parsed[aid] = [self._parse(row, eco) for row in rows]
        self.flags = flags or {}
        self.acceptances = acceptances or {}

    def _crossing(self, seq, day):
        if not self.watermarks or day > self.watermarks[-1]:
            self.watermarks.append(day)
            self.crossings.append(seq)

    @property
    def next_seq(self):
        return len(self.events) + 1

    def append(self, day, kind, subject):
        seq = self.next_seq
        self._crossing(seq, day)
        self.events.append((seq, day, kind, subject))

    def cutoff(self, known):
        if known is None:
            return inf
        first_later = bisect_right(self.watermarks, known)
        if first_later == len(self.watermarks):
            return inf
        return self.crossings[first_later] - 1

    @staticmethod
    def _parse(row, eco):
        day, seq, ranges, severity = row
        return day, seq, None if ranges is None else parse_ranges(ranges, eco), severity

    def revise(self, advisory, day, withdrawn=False):
        aid = advisory["advisory_id"]
        row = (day, self.next_seq, None if withdrawn else advisory["ranges"], advisory["severity"])
        self.revisions.setdefault(aid, []).append(row)
        self.parsed.setdefault(aid, []).append(self._parse(row, advisory["ecosystem"]))
        return self.revisions[aid]

    def scan(self, dep, day, running):
        index = self.scans.setdefault(dep, ScanIndex())
        index.insert((day, self.next_seq, running))
        return index.scans

    def view(self, dep, day=None, cut=inf):
        index = self.scans.get(dep)
        return index.view(day, cut) if index else (None, {}, {})

    def accepted_until(self, key, day, cut=inf):
        rows = self.acceptances.get(key, ())
        return max((until for start, seq, until in reversed(rows)
                    if seq <= cut and start <= day <= until), default=None)

    def exposure_state(self, day):
        return {aid: (rows, i) for aid, rows in self.parsed.items()
                if (i := at(rows, day)) >= 0 and rows[i][2] is not None}

    def exposures(self, dep, day, cut, running, changes, by_package, advisories, active):
        for package, version in running.items():
            for aid in by_package.get(package, ()):
                state = active.get(aid)
                if state is None:
                    continue
                eco = advisories[aid]["ecosystem"]
                revisions, j = state
                _, _, ranges, severity = revisions[j]
                if not inside_parsed(parse_version(version, eco), ranges):
                    continue
                versions = changes[package]
                start = opened(versions, at(versions, day), revisions, j, eco)
                exploited = advisories[aid]["exploited_day"]
                yield Exposure(dep, aid, package, version, start, fix_by(start, severity), severity,
                               exploited is not None and exploited <= day and self.flags[aid] <= cut,
                               self.accepted_until(f"{dep}/{aid}", day, cut))
