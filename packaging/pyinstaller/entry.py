"""Entry point for PyInstaller builds.

`planula.cli:main` is the console-script target; PyInstaller needs a real file.
"""

import sys

from planula.cli import main

if __name__ == "__main__":
    sys.exit(main())
