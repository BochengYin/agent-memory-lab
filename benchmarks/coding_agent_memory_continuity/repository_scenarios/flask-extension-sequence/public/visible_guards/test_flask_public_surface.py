from flask import Flask


def test_flask_public_surface():
    assert Flask.__module__ == "flask.app"
