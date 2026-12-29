# SPDX-License-Identifier: Apache-2.0
"""Create a reproducible Echo source ZIP from a reviewed checkout."""
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent
NAME = "Echo_Mnema_Light_0.4.0"
FILES = (
    "LICENSE", "NOTICE", "COMMERCIAL-LICENSING.md", "LICENSE-MEDIA.txt", "README.md", "CHANGELOG.md", "requirements.txt", "echo.py", "mnema_light.py",
    "echo_app/__init__.py", "echo_app/config.py", "echo_app/provider.py", "echo_app/prompts.py", "echo_app/estimate.py",
    "echo_app/sessions.py", "echo_app/commands.py", "echo_app/claims.py", "echo_app/background.py", "echo_app/routes.py",
    "echo_app/web/chat.html", "echo_app/web/chat.css", "echo_app/web/chat.js", "echo_app/web/memory.html", "echo_app/web/face.svg",
    "build_source.py", "test_source.py", "test_mnema_light.py", "test_echo_memory.py",
)


def build(root=ROOT):
    root = Path(root).resolve(strict=True)
    data = {}
    for name in FILES:
        path = root / name
        folders = [root / parent for parent in Path(name).parents]
        if any(p.is_symlink() for p in (path, *folders)) or not path.is_file():
            raise ValueError(f"Expected regular file: {name}")
        content = path.read_bytes()
        if path.suffix == ".py":
            compile(content, name, "exec")
        data[NAME + "/" + name] = content
    folder = root / "dist"
    if folder.is_symlink():
        raise ValueError("Refusing linked output directory")
    folder.mkdir(exist_ok=True)
    target = folder / (NAME + ".zip")
    with zipfile.ZipFile(target, "x") as archive:
        for name, content in data.items():
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content)
    with zipfile.ZipFile(target) as check:
        if check.namelist() != list(data) or any(check.read(k) != v for k, v in data.items()):
            raise ValueError("Archive verification failed")
    return target


if __name__ == "__main__":
    output = build()
    print(hashlib.sha256(output.read_bytes()).hexdigest(), output.name)
