"""Read the exact uv requirement used to build the development container."""

import re
import sys
import tomllib
from pathlib import Path


def main() -> None:
    project = tomllib.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    required = project["tool"]["uv"]["required-version"]
    match = (
        re.fullmatch(r"==\s*(\d+\.\d+\.\d+)", required.strip())
        if isinstance(required, str)
        else None
    )
    if match is None:
        raise ValueError("[tool.uv].required-version must be one exact == version pin")
    print(f"uv=={match[1]}")


if __name__ == "__main__":
    main()
