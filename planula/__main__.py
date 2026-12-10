"""`python -m planula`, for environments where the console script is not on PATH.

Containers and `uv run --with` invocations often call the module directly; the
entry point is the same function.
"""

from .cli import main

if __name__ == "__main__":
    main()
