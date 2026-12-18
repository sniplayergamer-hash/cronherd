"""Allow running `python -m cronherd`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
