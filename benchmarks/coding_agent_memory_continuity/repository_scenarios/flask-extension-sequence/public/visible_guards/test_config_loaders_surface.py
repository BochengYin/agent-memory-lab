from flask.config import Config


def test_config_loaders_surface():
    assert callable(Config.from_object)
    assert callable(Config.from_pyfile)
