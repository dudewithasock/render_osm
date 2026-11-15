"""Render OSM entry point.

    python main.py                 start the GUI
    python main.py render ...      render headless (see: python main.py render --help)
"""
import sys


def _main():
    if len(sys.argv) > 1 and sys.argv[1] == "render":
        from cli import main as cli_main
        cli_main(sys.argv[2:])
    else:
        from gui.app import main
        main(sys.argv[1:])


if __name__ == "__main__":  # required: the render engine runs in a spawned subprocess
    _main()
