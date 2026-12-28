"""scripts/fetch_capzones.py: a filtered run must not drop the other layers."""
import importlib.util
import json
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "fetch_capzones.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("fetch_capzones", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _bounds(map_id, map_name):
    return {"mapId": map_id, "mapName": map_name,
            "topLeft": {"x": 0, "y": 0}, "bottomRight": {"x": 1, "y": 1}}


def test_only_adds_to_existing_capzones(tmp_path, monkeypatch):
    data, cache = tmp_path / "data", tmp_path / "cache"
    data.mkdir()
    cache.mkdir()
    (data / "layer_bounds.json").write_text(json.dumps({
        "Old Map AAS v1": _bounds("OldMap", "Old Map"),
        "New Map AAS v1": _bounds("NewMap", "New Map"),
    }))
    old_zone = [{"name": "Kept", "cluster": "01", "position": {"x": 5, "y": 6},
                 "geometry": [{"type": "sphere", "dx": 0, "dy": 0, "radius": 10.0}]}]
    (data / "capzones.json").write_text(json.dumps({"Old Map AAS v1": old_zone}))
    # A cached SquadCalc answer, so the run never touches the network.
    (cache / "NewMap_AAS_v1.json").write_text(json.dumps({"objectives": {
        "01-Bridge": {"name": "Bridge", "location_x": 100, "location_y": 200,
                      "objects": [{"isSphere": True, "sphereRadius": 500,
                                   "location_x": 100, "location_y": 200}]}}}))

    monkeypatch.setattr(sys, "argv", [
        "fetch_capzones.py", "--data-dir", str(data), "--cache-dir", str(cache),
        "--only", "New Map"])
    assert _load_script().main() == 0

    out = json.loads((data / "capzones.json").read_text(encoding="utf-8"))
    assert out["Old Map AAS v1"] == old_zone
    assert [z["name"] for z in out["New Map AAS v1"]] == ["Bridge"]
