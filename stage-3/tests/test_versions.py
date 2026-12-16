import pytest
import json
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.versions import (
    parse_version, valid_version, version_older, inside,
    outside_all_ranges, valid_range, fix_by, valid_name, valid_id,
)


class TestVersions:
    def test_parse_version_valid(self):
        assert parse_version("0.0.0") == (0, 0, 0)
        assert parse_version("1.2.3") == (1, 2, 3)
        assert parse_version("999999999.999999999.999999999") == (999999999, 999999999, 999999999)

    def test_parse_version_invalid(self):
        invalid = ["", "1", "1.0", "01.0.0", "1.00.0", "1.0.00", "1.0.0-pre",
                   "1.0.0\n", "a.b.c", "1.0.0.0"]
        for v in invalid:
            with pytest.raises(ValueError):
                parse_version(v)

    def test_parse_version_non_string(self):
        with pytest.raises(ValueError):
            parse_version(5)
        with pytest.raises(ValueError):
            parse_version(None)

    def test_valid_version(self):
        assert valid_version("1.0.0")
        assert not valid_version("01.0.0")
        assert not valid_version("")
        assert not valid_version("1.0.0\n")

    def test_version_older(self):
        assert version_older("1.0.0", "2.0.0")
        assert version_older("1.9.0", "1.10.0")
        assert not version_older("2.0.0", "1.0.0")
        assert not version_older("1.0.0", "1.0.0")

    def test_inside(self):
        ranges = [{"introduced": "1.0.0", "fixed": "2.0.0"}]
        assert inside("1.0.0", ranges)
        assert inside("1.5.0", ranges)
        assert not inside("2.0.0", ranges)
        assert not inside("0.9.0", ranges)

    def test_inside_null_bounds(self):
        ranges = [{"introduced": None, "fixed": "2.0.0"}]
        assert inside("0.9.0", ranges)
        assert not inside("2.0.0", ranges)

        ranges = [{"introduced": "1.0.0", "fixed": None}]
        assert inside("1.0.0", ranges)
        assert inside("99.0.0", ranges)
        assert not inside("0.9.0", ranges)

    def test_inside_multiple(self):
        ranges = [
            {"introduced": "1.0.0", "fixed": "2.0.0"},
            {"introduced": "3.0.0", "fixed": "4.0.0"},
        ]
        assert inside("1.5.0", ranges)
        assert inside("3.5.0", ranges)
        assert not inside("2.5.0", ranges)

    def test_outside_all_ranges(self):
        ranges = [{"introduced": "1.0.0", "fixed": "2.0.0"}]
        assert not outside_all_ranges("1.5.0", ranges)
        assert outside_all_ranges("2.5.0", ranges)

    def test_valid_range(self):
        assert valid_range({"introduced": "1.0.0", "fixed": "2.0.0"})
        assert valid_range({"introduced": None, "fixed": "2.0.0"})
        assert valid_range({"introduced": "1.0.0", "fixed": None})
        assert valid_range({"introduced": None, "fixed": None})
        assert not valid_range({"introduced": "2.0.0", "fixed": "1.0.0"})
        assert not valid_range({"introduced": "01.0.0", "fixed": "2.0.0"})
        assert not valid_range("not a dict")
        assert not valid_range({})

    def test_fix_by(self):
        assert fix_by(10, 90) == 17
        assert fix_by(10, 70) == 40
        assert fix_by(10, 40) == 100
        assert fix_by(10, 0) == 190

    def test_valid_name(self):
        assert valid_name("libz")
        assert valid_name("a")
        assert valid_name("a-b-c")
        assert valid_name("a" * 64)
        assert not valid_name("A")
        assert not valid_name("-abc")
        assert valid_name("abc-")
        assert not valid_name("abc\n")
        assert not valid_name("")

    def test_valid_id(self):
        assert valid_id("d1")
        assert valid_id("ADV-0001")
        assert valid_id("a.b:c_d-e")
        assert not valid_id("")
        assert not valid_id("a" * 65)
        assert not valid_id("a\nb")
