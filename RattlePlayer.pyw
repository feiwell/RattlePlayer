"""Double-click on Windows after building the Rattle core in WSL."""
from pathlib import Path
import os
import sys
if (Path(__file__).resolve().parents[1] / 'python314._pth').is_file():
    for name in ('TCL_LIBRARY', 'TK_LIBRARY'):
        os.environ.pop(name, None)
import tkinter as tk
from tkinter import messagebox


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        from desktop.app import Player
        from desktop.session import location
        root.deiconify()
        player = Player(root, session_path=location(), restore=len(sys.argv) == 1)
        if len(sys.argv) > 1:
            player.add([Path(p) for p in sys.argv[1:]])
        root.mainloop()
    except Exception as error:
        messagebox.showerror('RattlePlayer', f'无法启动：{error}\n请检查 Python、Tk、Pillow 和 NumPy。')
        raise


if __name__ == '__main__':
    if sys.argv[1:] == ['--self-test'] and Path(__file__).with_name('portable_smoke.py').is_file():
        from portable_smoke import run
        run()
    else:
        main()
