from flask.json.provider import DefaultJSONProvider, _default


def test_json_serialization_surface():
    assert callable(_default)
    assert callable(DefaultJSONProvider.dumps)
