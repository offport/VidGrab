"""PyInstaller entry point (and `python run_vidgrab.py` from a checkout)."""
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from vidgrab.ui.app import main  # noqa: E402

sys.exit(main())
