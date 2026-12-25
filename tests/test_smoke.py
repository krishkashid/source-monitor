import source_monitor


def test_package_imports():
    assert callable(source_monitor.main)


def test_deliberately_fails() -> None:
    assert False
