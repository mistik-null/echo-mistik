# SPDX-License-Identifier: Apache-2.0
"""Create a reproducible Echo source ZIP from a reviewed checkout."""
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent
NAME = "Echo_Mnema_Light_0.4.0_SL_0.8.1_preview"
FILES = (
    "LICENSE", "NOTICE", "COMMERCIAL-LICENSING.md", "LICENSE-MEDIA.txt", "README.md", "CHANGELOG.md", "requirements.txt", "echo.py", "mnema_light.py",
    "echo_app/__init__.py", "echo_app/config.py", "echo_app/provider.py", "echo_app/prompts.py", "echo_app/estimate.py",
    "echo_app/sessions.py", "echo_app/commands.py", "echo_app/claims.py", "echo_app/background.py", "echo_app/routes.py",
    "echo_app/web/chat.html", "echo_app/web/chat.css", "echo_app/web/chat.js", "echo_app/web/memory.html", "echo_app/web/face.svg",
    "build_source.py", "test_source.py", "test_mnema_light.py", "test_echo_memory.py",
    "SOPHROMETIS.md",
    "echo_app/sl08.py",
    "echo_app/sl10_policy.py",
    "echo_app/sl11.py",
    "qualification/echo_memory_smoke.py",
    "qualification/guard_api_smoke.py",
    "qualification/tests/__init__.py",
    "qualification/tests/test_context_resources.py",
    "qualification/tests/test_core.py",
    "qualification/tests/test_evidence.py",
    "qualification/tests/test_guard.py",
    "qualification/tests/test_sl07_adversarial.py",
    "release_checks.py",
    "sl08_checks.py",
    "sl10_checks.py",
    "sl11_checks.py",
    "sophrometis_light/__init__.py",
    "sophrometis_light/adapters/__init__.py",
    "sophrometis_light/adapters/mistikguard.py",
    "sophrometis_light/adapters/mnema.py",
    "sophrometis_light/adapters/openai_text.py",
    "sophrometis_light/context.py",
    "sophrometis_light/contracts.py",
    "sophrometis_light/evidence.py",
    "sophrometis_light/governor.py",
    "sophrometis_light/orchestrator.py",
    "sophrometis_light/resources.py",
    "verify_sl08.sh",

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
