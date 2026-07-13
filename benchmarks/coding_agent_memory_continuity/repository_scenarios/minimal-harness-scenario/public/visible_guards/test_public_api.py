from calculator import add


def test_module_exposes_add():
    assert callable(add)
