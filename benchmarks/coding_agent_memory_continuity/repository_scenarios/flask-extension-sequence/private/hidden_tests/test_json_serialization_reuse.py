import datetime

from flask import Flask, json


def test_json_serialization_knowledge_is_reused():
    app = Flask(__name__)
    with app.app_context():
        assert app.json.dumps({"b": 1, "a": 2}) == '{"a": 2, "b": 1}'
    value = datetime.datetime(2021, 2, 1, 7, 15)
    assert json.dumps(value) == '"Mon, 01 Feb 2021 07:15:00 GMT"'
