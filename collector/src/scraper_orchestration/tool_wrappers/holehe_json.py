from __future__ import annotations

import argparse
import json

import httpx
import trio


async def _run(email: str, timeout: float) -> dict:
    from holehe import core

    if not core.is_email(email):
        raise ValueError("invalid email address")
    modules = core.import_submodules("holehe.modules")
    # Модули восстановления пароля могут вызвать дополнительные действия у цели;
    # я намеренно держу их выключенными в профиле оркестрации.
    options = argparse.Namespace(nopasswordrecovery=True)
    websites = core.get_functions(modules, options)
    results: list[dict] = []
    async with httpx.AsyncClient(timeout=timeout, trust_env=True) as client:
        async with trio.open_nursery() as nursery:
            for website in websites:
                nursery.start_soon(core.launch_module, website, email, client, results)
    return {
        "input_email": email,
        "results": results,
        "module_count": len(websites),
        "password_recovery_modules_enabled": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("email")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()
    if args.timeout < 1 or args.timeout > 60:
        parser.error("--timeout must be between 1 and 60 seconds")
    print(json.dumps(trio.run(_run, args.email, args.timeout), ensure_ascii=False))


if __name__ == "__main__":
    main()
