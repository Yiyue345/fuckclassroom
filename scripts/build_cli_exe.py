"""Build and verify the native FuckClassroom CLI launcher."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def copy_executable(source: Path, destination: Path) -> None:
    if source.resolve() != destination.resolve():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def main() -> int:
    repo = Path(__file__).resolve().parents[1]
    name = "fc.exe" if os.name == "nt" else "fc"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=repo / "output" / "cli" / name)
    parser.add_argument(
        "--copy-root", action="store_true", help=f"Also copy {name} to the repository root."
    )
    args = parser.parse_args()
    destination = args.output.resolve()
    target = repo / os.environ.get("CARGO_TARGET_DIR", "target")

    try:
        subprocess.run(["cargo", "build", "--release", "-p", "fc-cli"], cwd=repo, check=True)
        copy_executable(target / "release" / name, destination)
        result = subprocess.run(
            [str(destination), "--launcher-info"],
            check=True,
            stdout=subprocess.PIPE,
            encoding="utf-8",
        )
        info = json.loads(result.stdout)
        required_fields = {"ok", "binary", "mode", "python", "repo_root", "app_root"}
        if not isinstance(info, dict) or not required_fields.issubset(info):
            raise ValueError("Invalid --launcher-info response")
        if args.copy_root:
            copy_executable(destination, repo / name)
        print(result.stdout.strip())
        print(f"Built {destination} ({destination.stat().st_size:,} bytes)")
        print(f"Add {destination.parent} to PATH, then run `fc --help`.")
        return 0
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"Could not build the fc launcher: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
