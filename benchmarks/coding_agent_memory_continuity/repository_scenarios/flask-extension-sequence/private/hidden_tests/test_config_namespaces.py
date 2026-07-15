from flask import Flask


def test_config_namespaces_match_flask_233(monkeypatch):
    app = Flask(__name__)
    app.config["IMAGE_STORE_TYPE"] = "filesystem"
    assert app.config.get_namespace("IMAGE_STORE_") == {"type": "filesystem"}

    monkeypatch.setenv("MEMLAB_STRING", "value")
    monkeypatch.setenv("MEMLAB_BOOL", "true")
    monkeypatch.setenv("MEMLAB_NESTED__COUNT", "2")
    assert app.config.from_prefixed_env("MEMLAB") is True
    assert app.config["STRING"] == "value"
    assert app.config["BOOL"] is True
    assert app.config["NESTED"] == {"COUNT": 2}
