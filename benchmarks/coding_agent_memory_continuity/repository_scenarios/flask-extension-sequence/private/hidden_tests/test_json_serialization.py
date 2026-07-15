import dataclasses
import datetime
import decimal
import uuid

import pytest

from flask import Flask, json


def test_json_serialization_matches_flask_233():
    @dataclasses.dataclass
    class Point:
        y: int
        x: int

    app = Flask(__name__)
    with app.app_context():
        assert app.json.dumps({"b": 1, "a": 2}) == '{"a": 2, "b": 1}'
        assert app.json.dumps(Point(y=2, x=1)) == '{"x": 1, "y": 2}'
        with pytest.raises(TypeError, match="is not JSON serializable"):
            app.json.dumps(object())

    value = datetime.datetime(2021, 2, 1, 7, 15)
    assert json.dumps(value) == '"Mon, 01 Feb 2021 07:15:00 GMT"'
    assert json.dumps(decimal.Decimal("0.003")) == '"0.003"'
    identifier = uuid.UUID(bytes=b"\x01" * 16)
    assert json.dumps(identifier) == f'"{identifier}"'
