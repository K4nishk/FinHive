"""`python -m finhive_app.infrastructure.seed --db <a folder of its own>/demo.db`"""

from __future__ import annotations

import sys

from finhive_app.infrastructure.seed.demo_seed import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
