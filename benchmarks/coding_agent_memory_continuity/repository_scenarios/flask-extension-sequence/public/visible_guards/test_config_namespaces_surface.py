from flask.config import Config


def test_config_namespaces_surface():
    assert callable(Config.from_prefixed_env)
    assert callable(Config.get_namespace)
