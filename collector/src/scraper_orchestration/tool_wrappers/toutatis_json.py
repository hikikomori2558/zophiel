from __future__ import annotations

import argparse
import json
import socket
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--username")
    target.add_argument("--id")
    parser.add_argument("--session-file", required=True)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--advanced", action="store_true")
    args = parser.parse_args()
    if args.timeout < 5 or args.timeout > 60:
        parser.error("--timeout must be between 5 and 60 seconds")

    session_path = Path(args.session_file)
    if session_path.is_symlink() or not session_path.is_file():
        parser.error("--session-file must be a regular non-symlink file")
    session_id = session_path.read_text(encoding="utf-8").strip()
    if not session_id or session_id == "REPLACE_ME" or len(session_id) > 4096:
        parser.error("session file is empty, still a placeholder, or too large")

    socket.setdefaulttimeout(args.timeout)

    from toutatis import core

    search = args.id or args.username
    search_type = "id" if args.id else "username"
    profile_response = core.getInfo(search, session_id, searchType=search_type)
    advanced_response = None
    profile = profile_response.get("user") if isinstance(profile_response, dict) else None
    if args.advanced and isinstance(profile, dict) and profile.get("username"):
        advanced_response = core.advanced_lookup(profile["username"])
    print(
        json.dumps(
            {
                "input": {"value": search, "type": search_type},
                "advanced_lookup_enabled": args.advanced,
                "profile_response": profile_response,
                "advanced_lookup_response": advanced_response,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
