"""Cross-platform: run the main ETL workflow once with Apache Hop (Windows/macOS/Linux)."""
from __future__ import annotations

import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from etl.config import load_settings  # noqa: E402


def main() -> int:
    s = load_settings()
    hop_home = Path(s.hop_home)
    exe = hop_home / ("hop-run.bat" if platform.system() == "Windows" else "hop-run.sh")
    cmd = [
        str(exe), "-j", s.hop_project_name, "-r", s.hop_run_config,
        "-f", str(ROOT / "workflows" / "main_etl.hwf"), *sys.argv[1:],
    ]
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
