from flask.json import jsonify
from flask.json.provider import DefaultJSONProvider, JSONProvider


def test_json_responses_surface():
    assert callable(JSONProvider._prepare_response_obj)
    assert callable(DefaultJSONProvider.response)
    assert callable(jsonify)
