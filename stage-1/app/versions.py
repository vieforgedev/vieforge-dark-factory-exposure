import re
import functools

VERSION_RE = re.compile(r"(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})")
PACKAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


@functools.lru_cache(maxsize=None)
def parse_version(text):
    if not isinstance(text, str):
        raise ValueError(f"not a version: {text!r}")
    m = VERSION_RE.fullmatch(text)
    if m is None:
        raise ValueError(f"not a version: {text!r}")
    return tuple(int(p) for p in m.groups())


def valid_version(text):
    try:
        parse_version(text)
        return True
    except ValueError:
        return False


def version_older(a, b):
    return parse_version(a) < parse_version(b)


def inside(v, ranges):
    at = parse_version(v)
    for r in ranges:
        lo = r.get("introduced")
        hi = r.get("fixed")
        if (lo is None or at >= parse_version(lo)) and (hi is None or at < parse_version(hi)):
            return True
    return False


def outside_all_ranges(v, ranges):
    at = parse_version(v)
    for r in ranges:
        lo = r.get("introduced")
        hi = r.get("fixed")
        if (lo is None or at >= parse_version(lo)) and (hi is None or at < parse_version(hi)):
            return False
    return True


_ranges_cache = {}


def parse_ranges(ranges):
    key = tuple((r.get("introduced"), r.get("fixed")) for r in ranges)
    cached = _ranges_cache.get(key)
    if cached is not None:
        return cached
    out = []
    for r in ranges:
        lo = parse_version(r["introduced"]) if r.get("introduced") is not None else None
        hi = parse_version(r["fixed"]) if r.get("fixed") is not None else None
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


def valid_range(r):
    if not isinstance(r, dict):
        return False
    if "introduced" not in r or "fixed" not in r:
        return False
    introduced = r.get("introduced")
    fixed = r.get("fixed")
    if introduced is not None:
        if not isinstance(introduced, str) or not valid_version(introduced):
            return False
    if fixed is not None:
        if not isinstance(fixed, str) or not valid_version(fixed):
            return False
    if introduced is not None and fixed is not None and not version_older(introduced, fixed):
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
