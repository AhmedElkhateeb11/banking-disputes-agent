"""Runs on the Colab machine: fetch one pinned model, check it, and serve it on localhost.

    python colab_serve.py qwen      stop whatever is running and serve this model
    python colab_serve.py --stop    stop the server

Only one model is loaded at a time. The server listens on 127.0.0.1, so it is reachable only through SSH.
Weights come from Drive when a copy is there, otherwise from Hugging Face.
"""

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import tarfile
import time
import urllib.request
from pathlib import Path
from typing import Any

import yaml

WORK = Path("/content/niletrust")
DRIVE = Path("/content/drive/MyDrive")
CACHE = DRIVE / "niletrust" / "models"
PORT = 8000


def sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def download(url: str, target: Path, expected: str) -> None:
    """Download to a temporary name; the final name only ever holds a checked file."""
    partial = target.with_name(target.name + ".part")
    subprocess.run(  # noqa: S603 - the URL comes from our own pinned config
        ["/usr/bin/curl", "-fsSL", "--retry", "3", "-o", str(partial), url], check=True
    )
    if sha256(partial) != expected:
        partial.unlink()
        raise SystemExit(f"Checksum mismatch: {target.name}")
    partial.rename(target)


def install_engine(engine: dict[str, Any]) -> Path:
    """Return the folder that holds the prebuilt server and its CUDA libraries."""
    folder = WORK / f"engine-{engine['version']}"
    if not (folder / "ready").exists():
        folder.mkdir(parents=True, exist_ok=True)
        for archive in engine["archives"]:
            packed = WORK / archive["file"]
            download(f"{engine['base_url']}/{archive['file']}", packed, archive["sha256"])
            with tarfile.open(packed) as tar:
                tar.extractall(folder, filter="data")
            packed.unlink()
        (folder / "ready").touch()
    return folder


def fetch_model(model: dict[str, Any]) -> tuple[Path, str]:
    target = WORK / model["file"]
    if target.exists():
        return target, "local disk"
    saved = CACHE / model["file"]
    if saved.exists():
        shutil.copyfile(saved, target)
        if sha256(target) == model["sha256"]:
            return target, "drive"
        target.unlink()
    url = f"https://huggingface.co/{model['repo']}/resolve/main/{model['file']}"
    download(url, target, model["sha256"])
    return target, "hugging face"


def stop() -> None:
    pid_file = WORK / "server.pid"
    if not pid_file.exists():
        return
    pid = int(pid_file.read_text())
    try:
        os.kill(pid, signal.SIGTERM)
        while Path(f"/proc/{pid}").exists() and "Z" not in Path(f"/proc/{pid}/stat").read_text().split()[2]:
            time.sleep(0.5)
    except (ProcessLookupError, FileNotFoundError):
        pass
    pid_file.unlink()


def gpu() -> dict[str, str]:
    query = "name,memory.total,memory.used,driver_version"
    out = subprocess.run(  # noqa: S603
        ["/usr/bin/env", "nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return dict(zip(query.split(","), (part.strip() for part in out.split(",")), strict=True))


def serve(name: str, engine: Path, weights: Path, model: dict[str, Any]) -> float:
    server = next(engine.rglob("llama-server"))
    command = [str(server), "-m", str(weights), "--alias", name, "--host", "127.0.0.1", "--port", str(PORT)]
    command += ["-ngl", "999", "-c", str(model["context"]), "-np", str(model["parallel"])]
    command += ["--jinja", "--metrics", *model.get("server_options", [])]
    libraries = {str(path.parent) for path in engine.rglob("*.so*")}
    environment = os.environ | {"LD_LIBRARY_PATH": ":".join([*sorted(libraries), "/usr/lib64-nvidia"])}
    started = time.monotonic()
    with (WORK / f"server-{name}.log").open("w") as log:
        process = subprocess.Popen(  # noqa: S603
            command, stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=environment, start_new_session=True
        )
    (WORK / "server.pid").write_text(str(process.pid))
    while time.monotonic() - started < 300:
        if process.poll() is not None:
            break
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2):
                return time.monotonic() - started
        except OSError:
            time.sleep(1)
    print((WORK / f"server-{name}.log").read_text()[-3000:])
    stop()
    raise SystemExit(f"{name} did not start")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model", nargs="?")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--save-to-drive", action="store_true", help="keep a copy of the weights on Drive")
    args = parser.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    stop()
    if args.stop:
        return
    config = yaml.safe_load(Path(__file__).with_name("models.yaml").read_text())
    model = config["models"][args.model]
    engine = install_engine(config["engine"])
    before = gpu()
    started = time.monotonic()
    weights, source = fetch_model(model)
    fetch_seconds = time.monotonic() - started
    load_seconds = serve(args.model, engine, weights, model)
    save_seconds = None
    if args.save_to_drive and not (CACHE / model["file"]).exists():
        if not DRIVE.is_dir():
            raise SystemExit("Drive is not mounted")
        if shutil.disk_usage(DRIVE).free < model["bytes"] * 1.1:
            print("Not enough free space on Drive, so the weights were not saved")
        else:
            CACHE.mkdir(parents=True, exist_ok=True)
            started = time.monotonic()
            partial = CACHE / f"{model['file']}.part"
            shutil.copyfile(weights, partial)
            partial.rename(CACHE / model["file"])
            save_seconds = round(time.monotonic() - started, 1)
    report = {
        "model": args.model,
        "engine": config["engine"]["version"],
        "weights_from": source,
        "fetch_seconds": round(fetch_seconds, 1),
        "load_seconds": round(load_seconds, 1),
        "save_to_drive_seconds": save_seconds,
        "gpu_before": before,
        "gpu_loaded": gpu(),
    }
    (WORK / f"report-{args.model}.json").write_text(json.dumps(report))
    print("REPORT " + json.dumps(report))


if __name__ == "__main__":
    main()
