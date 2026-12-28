"""Start the web page when Sparta.exe is double-clicked. There is no console window."""
import ctypes
import os
import sys
from pathlib import Path

from sparta import gui

UNUSED_LIMIT = 180   # seconds without an open page before the program ends


def results_folder():
    """Documents\\Sparta, also when Windows keeps Documents somewhere else."""
    path = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, path)   # 5 = Documents
    return Path(path.value or Path.home()) / "Sparta"


def main():
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        folder = results_folder()
        folder.mkdir(parents=True, exist_ok=True)
        os.chdir(folder)
        gui.serve(unused_limit=UNUSED_LIMIT)
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(None, f"Sparta could not start: {exc}", "Sparta", 0x10)


if __name__ == "__main__":
    main()
