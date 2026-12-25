"""Run inside the Compose network. The key never appears on the command line."""

import argparse
import os

import httpx

from services.tools.faults import Fault


def configure(service: str, fault: Fault) -> None:
    if service not in {"banking", "fraud", "evidence"}:
        raise ValueError("Unknown service")
    response = httpx.post(
        f"http://{service}:8000/admin/fault",
        json=fault.model_dump(),
        headers={"x-admin-key": os.environ["FAULT_ADMIN_KEY"]},
        trust_env=False,
    )
    if response.status_code != 204:
        raise RuntimeError(f"{service} fault configuration failed ({response.status_code})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("service", choices=["banking", "fraud", "evidence"])
    parser.add_argument("mode")
    parser.add_argument("--tool", default="all")
    parser.add_argument("--count", type=int)
    parser.add_argument("--duration", type=float)
    parser.add_argument("--delay", type=float, help="seconds per call, with mode slow (default 0.5)")
    args = {name: value for name, value in vars(parser.parse_args()).items() if value is not None}
    configure(args.pop("service"), Fault.model_validate(args))
