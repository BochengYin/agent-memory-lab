from calculator import add


def test_hidden_module_exposes_add():
    assert callable(add)
