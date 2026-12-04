"""python -m vidgrab -> the GUI. (The CLI is python -m vidgrab.cli.)"""
import sys

from .ui.app import main

sys.exit(main())
