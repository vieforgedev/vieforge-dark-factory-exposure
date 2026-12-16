import re
import functools

NUMBER = r"(?:0|[1-9][0-9]{0,8})"
CORE = rf"({NUMBER})\.({NUMBER})\.({NUMBER})"
IDENT = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
VERSION_RE = re.compile(CORE)
WREN = re.compile(rf"{CORE}(?:-({IDENT}))?(?:\+{IDENT})?")
HERON = re.compile(rf"(?:({NUMBER})!)?({NUMBER}(?:\.{NUMBER}){{0,4}})(?:(a|b|rc|\.post|\.dev)({NUMBER}))?")
CRANE = re.compile(rf"(?:({NUMBER}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
ECOSYSTEMS = ("plain", "wren", "heron", "crane")
PACKAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


def parse_version(text, ecosystem="plain"):
    if not isinstance(text, str) or len(text) > 64 or ecosystem not in ECOSYSTEMS:
        raise ValueError(f"not a version: {text!r}")
    return _parse(text, ecosystem)


def crane_part(text):
    runs = []
    for non, digits in re.findall(r"([^0-9]*)([0-9]*)", text):
        if len(digits) > 9:
            raise ValueError("invalid crane digit run")
        rank = {"~": -1, ".": 128, "+": 129}
        runs.append((tuple(rank.get(c, ord(c)) for c in non) + (0,), int(digits or 0)))
    while runs and runs[-1] == ((0,), 0):
        runs.pop()
    return _CraneRuns(runs)


class _CraneRuns(tuple):
    def __ge__(self, other):
        return not self < other

    def __gt__(self, other):
        return other < self

    def __le__(self, other):
        return not other < self

    def __lt__(self, other):
        from itertools import zip_longest
        for left, right in zip_longest(self, other, fillvalue=((0,), 0)):
            if left != right:
                return left < right
        return False


@functools.lru_cache(maxsize=65536)
def _parse(text, ecosystem):
    m = {"plain": VERSION_RE, "wren": WREN, "heron": HERON, "crane": CRANE}[ecosystem].fullmatch(text)
    if m is None:
        raise ValueError(f"not a version: {text!r}")
    if ecosystem == "plain":
        return tuple(map(int, m.groups()))
    if ecosystem == "wren":
        a, b, c, pre = m.groups()
        ids = []
        for part in pre.split(".") if pre else ():
            if part.isdigit():
                if not re.fullmatch(NUMBER, part):
                    raise ValueError("invalid numeric identifier")
                ids.append((1, int(part)))
            else:
                ids.append((0, part))
        return int(a), int(b), int(c), pre is None, tuple(ids)
    if ecosystem == "heron":
        epoch, release, suffix, n = m.groups()
        parts = tuple(map(int, release.split(".")))
        return int(epoch or 0), parts + (0,) * (5 - len(parts)), (".dev", "a", "b", "rc", None, ".post").index(suffix), int(n or 0)
    epoch, upstream, revision = m.groups()
    return int(epoch or 0), crane_part(upstream), crane_part(revision or "0")


def valid_version(text, ecosystem="plain"):
    try:
        parse_version(text, ecosystem)
        return True
    except ValueError:
        return False


def version_older(a, b):
    return parse_version(a) < parse_version(b)


def inside(v, ranges, ecosystem="plain"):
    return inside_parsed(parse_version(v, ecosystem), parse_ranges(ranges, ecosystem))


def outside_all_ranges(v, ranges):
    at = parse_version(v)
    for r in ranges:
        lo = r.get("introduced")
        hi = r.get("fixed")
        if (lo is None or at >= parse_version(lo)) and (hi is None or at < parse_version(hi)):
            return False
    return True


_ranges_cache = {}


def parse_ranges(ranges, ecosystem="plain"):
    key = ecosystem, tuple((r.get("introduced"), r.get("fixed")) for r in ranges)
    cached = _ranges_cache.get(key)
    if cached is not None:
        return cached
    out = []
    for r in ranges:
        lo = parse_version(r["introduced"], ecosystem) if r.get("introduced") is not None else None
        hi = parse_version(r["fixed"], ecosystem) if r.get("fixed") is not None else None
        out.append((lo, hi))
    result = tuple(out)
    _ranges_cache[key] = result
    return result


def inside_parsed(at, parsed):
    for lo, hi in parsed:
        if (lo is None or at >= lo) and (hi is None or at < hi):
            return True
    return False


def outside_parsed(at, parsed):
    for lo, hi in parsed:
        if (lo is None or at >= lo) and (hi is None or at < hi):
            return False
    return True


def valid_range(r, ecosystem="plain"):
    if not isinstance(r, dict):
        return False
    if set(r) != {"introduced", "fixed"}:
        return False
    introduced = r.get("introduced")
    fixed = r.get("fixed")
    if introduced is not None:
        if not valid_version(introduced, ecosystem):
            return False
    if fixed is not None:
        if not valid_version(fixed, ecosystem):
            return False
    if introduced is not None and fixed is not None and not parse_version(introduced, ecosystem) < parse_version(fixed, ecosystem):
        return False
    return True


def fix_by(opened_day, severity):
    for floor, days in BANDS:
        if severity >= floor:
            return opened_day + days
    return opened_day + 180


def valid_name(text):
    if not isinstance(text, str):
        return False
    return PACKAGE_NAME_RE.fullmatch(text) is not None


def valid_id(text):
    if not isinstance(text, str):
        return False
    return ID_RE.fullmatch(text) is not None
