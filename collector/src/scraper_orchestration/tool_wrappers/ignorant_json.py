from __future__ import annotations

import argparse
import json

import httpx
import trio


async def _run(country_code: str, phone: str, timeout: float) -> dict:
    from ignorant import core

    modules = core.import_submodules("ignorant.modules")
    websites = core.get_functions(modules)
    results: list[dict] = []
    async with httpx.AsyncClient(timeout=timeout, trust_env=True) as client:
        async with trio.open_nursery() as nursery:
            for website in websites:
                nursery.start_soon(
                    core.launch_module,
                    website,
                    phone,
                    country_code,
                    client,
                    results,
                )
    return {
        "input_country_code": country_code,
        "input_phone": phone,
        "results": results,
        "module_count": len(websites),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("country_code")
    parser.add_argument("phone")
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()
    if not args.country_code.isdigit() or not args.phone.isdigit():
        parser.error("country_code and phone must contain digits only")
    if args.timeout < 1 or args.timeout > 60:
        parser.error("--timeout must be between 1 and 60 seconds")
    print(
        json.dumps(
            trio.run(_run, args.country_code, args.phone, args.timeout),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
