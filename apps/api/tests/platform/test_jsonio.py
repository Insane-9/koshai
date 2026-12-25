"""Our JSON must keep producing the bytes that stored hashes were made from."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from koshai.core import jsonio


def test_the_bytes_that_stored_hashes_depend_on():
    value = {"b": [1, None, True, 2.5, "₹ \u2028 \"q\" \n\x01"], "a": date(2026, 12, 25), "at": datetime(2026, 12, 25, 9, 30, tzinfo=UTC),
             "id": uuid.UUID(int=1), "d": Decimal("1.10")}
    assert jsonio.dumps(value, sort_keys=True, default=str) == (
        '{"a":"2026-12-25","at":"2026-12-25T09:30:00+00:00","b":[1,null,true,2.5,"₹ \u2028 \\"q\\" \\n\\u0001"],"d":"1.10",'
        '"id":"00000000-0000-0000-0000-000000000001"}').encode()
    assert jsonio.dumps({"a": [1], "b": {}}, indent=True) == b'{\n  "a": [\n    1\n  ],\n  "b": {}\n}'
    with pytest.raises(TypeError):
        jsonio.dumps({"d": Decimal(1)})


@pytest.mark.parametrize("raw", [b"", b"{", b"NaN", b"[Infinity]", b"\xff", b"[" * 200_000, b'{"a":1}x'])
def test_what_is_not_json_is_a_value_error(raw):
    with pytest.raises(ValueError):
        jsonio.loads(raw)
