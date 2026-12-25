from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path


def _wait_for_engine(process: subprocess.Popen, timeout_seconds: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Amass engine exited early with code {process.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", 4000), timeout=0.5):
                return
        except OSError:
            time.sleep(0.25)
    raise TimeoutError("Amass engine did not become ready within 60 seconds")


def _tail(path: Path, maximum_bytes: int = 32_000) -> str:
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(size - maximum_bytes, 0))
        return handle.read().decode(errors="replace")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--amass-binary", required=True)
    parser.add_argument("--domain", required=True)
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--idle-timeout-minutes", type=int, default=10)
    parser.add_argument("--active", action="store_true")
    args = parser.parse_args()

    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    xdg_home = workdir / "xdg"
    data_dir = xdg_home / "amass"
    data_dir.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    environment["XDG_CONFIG_HOME"] = str(xdg_home)
    environment["HOME"] = str(workdir)

    engine_log = workdir / "amass-engine.log"
    enum_log = workdir / "amass-enum.log"
    result_file = workdir / "subdomains.txt"
    with engine_log.open("wb") as engine_output:
        engine = subprocess.Popen(
            [args.amass_binary, "engine", "-nocolor", "-log-dir", str(workdir)],
            stdin=subprocess.DEVNULL,
            stdout=engine_output,
            stderr=subprocess.STDOUT,
            env=environment,
        )
        try:
            _wait_for_engine(engine)
            enum_command = [
                args.amass_binary,
                "enum",
                "-d",
                args.domain,
                "-dir",
                str(data_dir),
                "-engine",
                "http://127.0.0.1:4000",
                "-nocolor",
                "-timeout",
                str(args.idle_timeout_minutes),
            ]
            if args.active:
                enum_command.append("-active")
            with enum_log.open("wb") as enum_output:
                enum_result = subprocess.run(
                    enum_command,
                    stdin=subprocess.DEVNULL,
                    stdout=enum_output,
                    stderr=subprocess.STDOUT,
                    env=environment,
                    check=False,
                )
            if enum_result.returncode != 0:
                print(_tail(enum_log), file=sys.stderr)
                return enum_result.returncode

            subs_result = subprocess.run(
                [
                    args.amass_binary,
                    "subs",
                    "-names",
                    "-d",
                    args.domain,
                    "-dir",
                    str(data_dir),
                    "-nocolor",
                    "-o",
                    str(result_file),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=environment,
                check=False,
                text=True,
            )
            if subs_result.returncode != 0:
                print(subs_result.stderr[-32_000:], file=sys.stderr)
                return subs_result.returncode
            if result_file.is_file():
                for line in result_file.read_text(encoding="utf-8").splitlines():
                    name = line.strip()
                    if name:
                        print(json.dumps({"name": name}, separators=(",", ":")))
            return 0
        finally:
            engine.terminate()
            try:
                engine.wait(timeout=5)
            except subprocess.TimeoutExpired:
                engine.kill()
                engine.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
