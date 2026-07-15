import pytest

from flask import Flask, jsonify


def test_json_responses_match_flask_233():
    app = Flask(__name__)
    with app.app_context():
        assert app.json.response().data == b"null\n"
        assert app.json.response({"b": 2, "a": 1}).data == b'{"a":1,"b":2}\n'
        assert app.json.response({"a": 1}).mimetype == "application/json"
        assert jsonify(value=42).get_json() == {"value": 42}
        with pytest.raises(TypeError, match="either args or kwargs, not both"):
            app.json.response(1, value=2)

    app.debug = True
    with app.app_context():
        assert app.json.response({"b": 2, "a": 1}).data == (
            b'{\n  "a": 1,\n  "b": 2\n}\n'
        )
    with pytest.raises(RuntimeError, match="application context"):
        jsonify(value=42)
