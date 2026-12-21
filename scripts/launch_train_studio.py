#!/usr/bin/env python3
"""Launch the local SwingCapture train studio."""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Start the SwingCapture desktop train studio.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--video-dir", type=Path, default=Path(r"D:\Photos\Swing-Capture"))
    parser.add_argument("--open-browser", action="store_true")
    return parser.parse_args()


def venv_python(project_root: Path, name: str) -> Path | None:
    windows = project_root / name / "Scripts" / "python.exe"
    unix = project_root / name / "bin" / "python"
    if windows.exists():
        return windows
    if unix.exists():
        return unix
    return None


def port_taken(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def choose_port(host: str, preferred: int) -> int:
    if not port_taken(host, preferred):
        return preferred
    for port in range(preferred + 1, preferred + 20):
        if not port_taken(host, port):
            print(
                f"Port {preferred} is already in use. "
                f"Starting the train studio on {port} instead.",
                flush=True,
            )
            return port
    raise SystemExit(
        f"Port {preferred} is already in use, and no nearby fallback port is free."
    )


def main() -> None:
    args = parse_args()
    project_root = Path(__file__).resolve().parent.parent
    args.port = choose_port(args.host, args.port)

    pose_python = venv_python(project_root, ".venv-pose") or Path(sys.executable)
    tf_python = venv_python(project_root, ".venv-tf")
    server = project_root / "scripts" / "serve_train_studio.py"
    command = [
        str(pose_python),
        str(server),
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--video-dir",
        str(args.video_dir),
        "--pose-python",
        str(pose_python),
    ]
    if tf_python is not None:
        command.extend(["--tf-python", str(tf_python)])

    process = subprocess.Popen(command, cwd=project_root)
    url = f"http://{args.host}:{args.port}"
    print(f"Starting train studio at {url}")
    if args.open_browser:
        time.sleep(1.2)
        webbrowser.open(url)
    try:
        raise SystemExit(process.wait())
    except KeyboardInterrupt:
        process.terminate()
        raise SystemExit(0)


if __name__ == "__main__":
    main()
