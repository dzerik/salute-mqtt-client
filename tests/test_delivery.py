"""The HACS adapter shares one C2C model with its host."""

from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts.sync_integration import sync


def test_hacs_uses_unchanged_publication(tmp_path):
    component = tmp_path / "custom_components/sber_mqtt_bridge"
    models = component / "_salute_c2c_spec"
    client = component / "_salute_mqtt_client"
    models.mkdir(parents=True)
    client.mkdir()
    (component / "manifest.json").write_text('{"domain":"sber_mqtt_bridge"}')
    (models / "sber_models.py").write_text("")
    (client / "_models.py").write_text("adapter")
    wheel = tmp_path / "salute_mqtt_client-1.0-py3-none-any.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            "salute_mqtt_client-1.0.dist-info/METADATA",
            "Name: salute-mqtt-client\nRequires-Dist: salute-c2c-spec[models]==0.2.1\n",
        )
        for path in (Path(__file__).parents[1] / "src/salute_mqtt_client").glob("*.py"):
            archive.write(path, "salute_mqtt_client/" + path.name)
        archive.writestr("salute_mqtt_client/py.typed", "")
    receipt = models / "WHEEL.json"
    receipt.write_text('{"version":"0.1.0"}')
    with pytest.raises(ValueError, match="version"):
        sync(wheel, tmp_path, check=False)
    assert not (client / "publication.py").exists()
    receipt.write_text('{"version":"0.2.1"}')
    assert sync(wheel, tmp_path, check=False)
    assert sync(wheel, tmp_path, check=True)
    assert (client / "_models.py").read_text() == "adapter"
    with ZipFile(wheel) as archive:
        assert (client / "publication.py").read_bytes() == archive.read("salute_mqtt_client/publication.py")
