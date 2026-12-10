import subprocess
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent
HUB_DIR = ROOT / "hub"
PYTHON = HUB_DIR / "venv" / "Scripts" / "python.exe"
PYTHONW = HUB_DIR / "venv" / "Scripts" / "pythonw.exe"
HUD = ROOT / "spoke_windows" / "nova_hud.py"


def start_hidden(command: list[str]) -> subprocess.Popen:
    return subprocess.Popen(
        command,
        cwd=str(HUB_DIR if command[0] == str(PYTHON) else ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def main() -> None:
    hub_process: subprocess.Popen | None = None
    hud_process: subprocess.Popen | None = None

    while True:
        if hub_process is None or hub_process.poll() is not None:
            hub_process = start_hidden([
                str(PYTHON),
                "-u",
                "-m",
                "uvicorn",
                "main:app",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
            ])

        time.sleep(5)

        if hud_process is None or hud_process.poll() is not None:
            hud_process = start_hidden([
                str(PYTHONW),
                "-u",
                str(HUD),
            ])

        time.sleep(10)


if __name__ == "__main__":
    main()
