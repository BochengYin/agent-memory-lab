from flask import Flask


def test_config_loaders_match_flask_233(tmp_path):
    class Settings:
        UPPER = "kept"
        lower = "ignored"

    app = Flask(__name__)
    app.config.from_object(Settings)
    assert app.config["UPPER"] == "kept"
    assert "lower" not in app.config

    config_file = tmp_path / "settings.py"
    config_file.write_text('FROM_FILE = "loaded"\nignored = "no"\n', encoding="utf-8")
    assert app.config.from_pyfile(config_file) is True
    assert app.config["FROM_FILE"] == "loaded"
    assert "ignored" not in app.config
    assert app.config.from_pyfile(tmp_path / "missing.py", silent=True) is False
