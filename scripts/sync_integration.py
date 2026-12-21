"""Install the exact contents of a local wheel in a HACS component."""

import argparse
import json
import re
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

PACKAGE = "salute_mqtt_client"
DOMAIN = "sber_mqtt_bridge"


def sync(wheel: Path, project: Path, *, check: bool) -> bool:
    component = project / "custom_components" / DOMAIN
    if json.loads((component / "manifest.json").read_text())["domain"] != DOMAIN:
        raise ValueError(f"Wrong integration at {component}")
    dest = component / ("_" + PACKAGE)
    files = {}
    with ZipFile(wheel) as archive:
        metadata = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        if len(metadata) != 1:
            raise ValueError("Missing or ambiguous MQTT wheel metadata")
        info = BytesParser().parsebytes(archive.read(metadata[0]))
        if info.get("Name") != "salute-mqtt-client":
            raise ValueError("Expected salute-mqtt-client")
        spec = component / "_salute_c2c_spec"
        if not (spec / "sber_models.py").is_file() or not (dest / "_models.py").is_file():
            raise ValueError("Install the C2C contract and local model binding first")
        version = json.loads((spec / "WHEEL.json").read_text())["version"]
        if not any(
            re.fullmatch(r"salute-c2c-spec\[models\]\s*==\s*" + re.escape(version), req)
            for req in info.get_all("Requires-Dist", [])
        ):
            raise ValueError("C2C version mismatch between MQTT wheel and Bridge")
        for name in archive.namelist():
            parts = PurePosixPath(name).parts
            if len(parts) < 2 or parts[0] != PACKAGE or name.endswith("/"):
                continue
            if ".." in parts or "\\" in name:
                raise ValueError(f"Unsafe archive path {name}")
            files[Path(*parts[1:])] = archive.read(name)
    for required in (
        "__init__.py",
        "_models.py",
        "py.typed",
        "session.py",
        "protocol.py",
        "publication.py",
        "ack_audit.py",
        "reconnect_ack_guard.py",
        "config_publish_gate.py",
        "tls.py",
    ):
        if Path(required) not in files:
            raise ValueError(f"Incomplete wheel, missing {required}")
    # The local adapter selects the same model classes as the rest of the bridge.
    del files[Path("_models.py")]
    files[Path("GENERATED.md")] = (
        f"Сформировано из {wheel.name}. Изменения вносите в {PACKAGE.replace('_', '-')}.\n"
        "Для обновления используйте scripts/sync_integration.py.\n"
    ).encode()
    actual = {p.relative_to(dest) for p in dest.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    stale = actual - files.keys() - {Path("_models.py")}
    for path in sorted(stale):
        print(f"Unexpected file {dest / path}")
    clean = not stale
    for name, data in files.items():
        path = dest / name
        if not path.resolve().is_relative_to(component.resolve()):
            raise ValueError(f"Path outside component {path}")
        if path.is_file() and path.read_bytes() == data:
            continue
        if check:
            print(f"Out of date {path}")
            clean = False
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    return clean


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("project", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    raise SystemExit(0 if sync(args.wheel, args.project, check=args.check) else 1)
