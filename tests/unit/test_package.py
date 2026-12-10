import rftest


def test_version_is_a_string() -> None:
    assert isinstance(rftest.__version__, str)
    assert rftest.__version__.count(".") == 2
