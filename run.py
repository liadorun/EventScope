"""Start the local application from any working directory."""
from pathlib import Path
import sys

if __name__ == "__main__":
    if sys.version_info < (3, 9):
        raise SystemExit("需要 Python 3.9 或更新版本，建议使用 3.12。")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent / "app"))
    from start import main
    main()
