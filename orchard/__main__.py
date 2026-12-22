import sys

if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
    from .selftest import main as selftest
    sys.exit(selftest(sys.argv[2:]))

from .app import main  # noqa: E402

sys.exit(main())
