import source_monitor


def test_package_imports():
    assert callable(source_monitor.main)
