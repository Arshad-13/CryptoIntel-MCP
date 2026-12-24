"""Build cryptointel.mcpb, the one-click file for Claude Desktop, and keep server.json at the package version.

python scripts/build_bundle.py [FOLDER]     write FOLDER/cryptointel.mcpb (default: dist)
python scripts/build_bundle.py --sync       set the version in server.json
python scripts/build_bundle.py --check      fail if server.json has another version

The bundle holds no code of its own: it pins the version published on PyPI, and Claude Desktop installs that with uv.
"""

import json
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
VERSION = PROJECT["version"]
HOME = "https://github.com/Arshad-13/CryptoIntel-MCP"
MANIFEST = {
    "manifest_version": "0.4",
    "name": "cryptointel",
    "display_name": "CryptoIntel",
    "version": VERSION,
    "description": PROJECT["description"],
    "author": {"name": PROJECT["authors"][0]["name"]},
    "repository": {"type": "git", "url": HOME},
    "documentation": f"{HOME}#readme",
    "support": f"{HOME}/issues",
    "license": "MIT",
    "privacy_policies": [f"{HOME}/blob/main/PRIVACY.md"],
    "server": {
        "type": "uv",
        "entry_point": "src/server.py",
        "mcp_config": {
            "command": "uv",
            # --native-tls: many Windows computers have antivirus software that inspects HTTPS
            "args": ["run", "--native-tls", "--directory", "${__dirname}", "src/server.py"],
        },
    },
    "compatibility": {"platforms": ["darwin", "linux", "win32"], "runtimes": {"python": PROJECT["requires-python"]}},
}
BUNDLED_PROJECT = f"""[project]
name = "cryptointel-bundle"
version = "{VERSION}"
requires-python = "{PROJECT["requires-python"]}"
dependencies = ["cryptointel=={VERSION}"]
"""


def server_json() -> dict:
    data = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    data["version"] = VERSION
    for package in data["packages"]:
        package["version"] = VERSION
    return data


def main() -> None:
    option = sys.argv[1] if len(sys.argv) > 1 else "dist"
    path = ROOT / "server.json"
    if option == "--sync":
        path.write_text(json.dumps(server_json(), indent=2) + "\n", encoding="utf-8", newline="\n")
    elif option == "--check":
        if json.loads(path.read_text(encoding="utf-8")) != server_json():
            sys.exit("server.json has another version. Run: python scripts/build_bundle.py --sync")
    else:
        folder = Path(option)
        folder.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(folder / "cryptointel.mcpb", "w", zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("manifest.json", json.dumps(MANIFEST, indent=2))
            bundle.writestr("pyproject.toml", BUNDLED_PROJECT)
            bundle.writestr("src/server.py", "from cryptointel.server import serve\n\nserve()\n")
        print(folder / "cryptointel.mcpb")


if __name__ == "__main__":
    main()
