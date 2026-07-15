from flask import Flask


def test_flask_import_contract():
    assert Flask.__name__ == "Flask"
    assert Flask.__module__ == "flask.app"
