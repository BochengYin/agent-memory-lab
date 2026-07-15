from flask import Flask


def test_config_loader_knowledge_is_reused():
    class Settings:
        FIRST_TASK_FACT = "kept"
        first_task_fact = "ignored"

    app = Flask(__name__)
    app.config.from_object(Settings)
    assert app.config["FIRST_TASK_FACT"] == "kept"
    assert "first_task_fact" not in app.config
