import sys
import unittest


def main():
    # An import-breaking mutant would otherwise stop pytest during collection.
    tests = unittest.defaultTestLoader.discover('solr/tests/unittests', 'test_startup.py')
    result = unittest.TextTestRunner(verbosity=0).run(tests)
    if not result.wasSuccessful():
        return 1

    import pytest

    return pytest.main(['--ignore=solr/tests/unittests/test_startup.py', *sys.argv[1:]])


if __name__ == '__main__':
    sys.exit(main())
