"""Запуск JClarity: ``python run.py [--open] [--port 8420] [--no-reload] [--check]``."""

import sys

from jclarity.cli import main

if __name__ == "__main__":
    sys.exit(main())
