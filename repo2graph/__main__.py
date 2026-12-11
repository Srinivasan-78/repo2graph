"""`python -m repo2graph`: the CLI, for when its script is not on PATH."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
