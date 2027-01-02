"""Tests for sqreader.custom_maps, the custom-map CLI and /api/custom-maps."""
import json
import urllib.request

import pytest

from sqreader import custom_maps as cm
from sqreader.cli import main as cli_main
from sqreader.httpsrv import _TickBeat, _resolve_sqmap, serve_in_background

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 16
TL = {"x": -150000, "y": -150000}
BR = {"x": 150000, "y": 150000}


@pytest.fixture
def img(tmp_path):
    p = tmp_path / "in" / "sumari.png"
    p.parent.mkdir()
    p.write_bytes(PNG)
    return p


def test_add_copies_image_and_writes_registry(tmp_path, img):
    d = tmp_path / "sqmaps"
    entry = cm.add(d, "Sumari Mod", img, TL, BR)
    assert entry["texture"] == "custom_sumari_mod"
    assert (d / "custom_sumari_mod.png").read_bytes() == PNG
    reg = cm.load(d)
    assert reg == {"Sumari Mod": {"texture": "custom_sumari_mod",
                                  "topLeft": {"x": -150000.0, "y": -150000.0},
                                  "bottomRight": {"x": 150000.0, "y": 150000.0}}}
    assert _resolve_sqmap(d, "custom_sumari_mod") == d / "custom_sumari_mod.png"


def test_extension_comes_from_magic_bytes_not_filename(tmp_path):
    src = tmp_path / "map.png"
    src.write_bytes(WEBP)
    cm.add(tmp_path / "sqmaps", "X", src, TL, BR)
    assert (tmp_path / "sqmaps" / "custom_x.webp").is_file()


def test_rejects_non_image(tmp_path):
    src = tmp_path / "evil.png"
    src.write_bytes(b"<svg onload=alert(1)>")
    with pytest.raises(cm.CustomMapError, match="PNG, JPEG or WebP"):
        cm.add(tmp_path / "sqmaps", "X", src, TL, BR)


@pytest.mark.parametrize("tl,br", [
    (BR, TL),
    ({"x": 0, "y": 0}, {"x": 0, "y": 10}),
    ({"x": -1e9, "y": 0}, {"x": 10, "y": 10}),
    ({"x": float("nan"), "y": 0}, {"x": 1, "y": 1}),
    ({"x": "a", "y": 0}, {"x": 1, "y": 1}),
])
def test_rejects_bad_bounds(tmp_path, img, tl, br):
    with pytest.raises(cm.CustomMapError):
        cm.add(tmp_path / "sqmaps", "X", img, tl, br)


def test_duplicate_needs_replace(tmp_path, img):
    d = tmp_path / "sqmaps"
    cm.add(d, "Sumari Mod", img, TL, BR)
    with pytest.raises(cm.CustomMapError, match="already registered"):
        cm.add(d, "sumari_mod", img, TL, BR)
    cm.add(d, "sumari_mod", img, {"x": 0, "y": 0}, {"x": 5, "y": 5},
           replace=True)
    reg = cm.load(d)
    assert list(reg) == ["sumari_mod"]
    assert reg["sumari_mod"]["bottomRight"] == {"x": 5.0, "y": 5.0}


def test_replace_with_the_registered_image_keeps_it(tmp_path, img):
    """Changing only the bounds: the image passed in is the stored one."""
    d = tmp_path / "sqmaps"
    cm.add(d, "Sumari Mod", img, TL, BR)
    stored = d / "custom_sumari_mod.png"
    cm.add(d, "Sumari Mod", stored, {"x": 0, "y": 0}, {"x": 5, "y": 5}, replace=True)
    assert stored.read_bytes() == PNG
    assert cm.load(d)["Sumari Mod"]["bottomRight"] == {"x": 5.0, "y": 5.0}


def test_replace_with_another_format_drops_the_old_file(tmp_path, img):
    d = tmp_path / "sqmaps"
    cm.add(d, "Sumari Mod", img, TL, BR)
    webp = tmp_path / "new.webp"
    webp.write_bytes(WEBP)
    cm.add(d, "Sumari Mod", webp, TL, BR, replace=True)
    assert sorted(p.name for p in d.iterdir()) == ["custom_maps.json", "custom_sumari_mod.webp"]


def test_failed_copy_keeps_the_old_map(tmp_path, img, monkeypatch):
    d = tmp_path / "sqmaps"
    cm.add(d, "Sumari Mod", img, TL, BR)
    before = cm.load(d)

    def full_disk(_src, dst):
        dst.write_bytes(b"half")
        raise OSError("No space left on device")

    monkeypatch.setattr(cm.shutil, "copyfile", full_disk)
    with pytest.raises(OSError):
        cm.add(d, "Sumari Mod", img, {"x": 0, "y": 0}, {"x": 5, "y": 5}, replace=True)
    assert cm.load(d) == before
    assert (d / "custom_sumari_mod.png").read_bytes() == PNG
    assert not list(d.glob("*.tmp"))


@pytest.mark.parametrize("text", ["{not json", "[]"])
def test_broken_registry_is_not_overwritten(tmp_path, img, text):
    reg = tmp_path / cm.REGISTRY_FILE
    reg.write_text(text)
    with pytest.raises(cm.CustomMapError, match="not overwriting"):
        cm.add(tmp_path, "X", img, TL, BR)
    with pytest.raises(cm.CustomMapError, match="not overwriting"):
        cm.remove(tmp_path, "X")
    assert reg.read_text() == text


def test_cli_without_a_sqmaps_folder_asks_for_one(tmp_path, img, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli_main(["custom-map", "add", "X", "--image", str(img),
                     "--top-left", "0,0", "--bottom-right", "5,5"]) == 2
    assert "--sqmaps-dir" in capsys.readouterr().err
    assert not (tmp_path / "sqmaps").exists()


def test_remove_drops_entry_and_image(tmp_path, img):
    d = tmp_path / "sqmaps"
    cm.add(d, "Sumari Mod", img, TL, BR)
    assert cm.remove(d, "SUMARI-MOD") is True
    assert cm.load(d) == {}
    assert not (d / "custom_sumari_mod.png").exists()
    assert cm.remove(d, "Sumari Mod") is False


def test_load_drops_tampered_entries(tmp_path):
    d = tmp_path / "sqmaps"
    d.mkdir()
    (d / cm.REGISTRY_FILE).write_text(json.dumps({
        "ok": {"texture": "custom_ok", "topLeft": TL, "bottomRight": BR},
        "traversal": {"texture": "../../etc/passwd", "topLeft": TL,
                      "bottomRight": BR},
        "stock": {"texture": "Narva", "topLeft": TL, "bottomRight": BR},
        "swapped": {"texture": "custom_s", "topLeft": BR, "bottomRight": TL},
    }))
    assert list(cm.load(d)) == ["ok"]


def test_load_missing_or_broken_is_empty(tmp_path):
    assert cm.load(None) == {}
    assert cm.load(tmp_path) == {}
    (tmp_path / cm.REGISTRY_FILE).write_text("{not json")
    assert cm.load(tmp_path) == {}


def test_cli_add_list_remove(tmp_path, img, capsys):
    d = str(tmp_path / "sqmaps")
    assert cli_main(["custom-map", "add", "Sumari Mod", "--image", str(img),
                     "--top-left=-150000,-150000",
                     "--bottom-right=150000,150000",
                     "--sqmaps-dir", d]) == 0
    assert cli_main(["custom-map", "list", "--json", "--sqmaps-dir", d]) == 0
    out = capsys.readouterr().out
    assert '"custom_sumari_mod"' in out
    assert cli_main(["custom-map", "add", "Bad", "--image", str(img),
                     "--top-left", "1,1", "--bottom-right", "0,0",
                     "--sqmaps-dir", d]) == 2
    assert cli_main(["custom-map", "remove", "Sumari Mod",
                     "--sqmaps-dir", d]) == 0
    assert cm.load(tmp_path / "sqmaps") == {}


def test_http_serves_registry_and_texture(tmp_path, img):
    d = tmp_path / "sqmaps"
    cm.add(d, "Sumari Mod", img, TL, BR)
    srv = serve_in_background("127.0.0.1", 0, _TickBeat(), sqmaps_dir=d)
    try:
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/api/custom-maps") as r:
            reg = json.load(r)
        assert reg["Sumari Mod"]["texture"] == "custom_sumari_mod"
        with urllib.request.urlopen(base + "/sqmaps/custom_sumari_mod") as r:
            assert r.read() == PNG
            assert r.headers["Content-Type"] == "image/png"
    finally:
        srv.shutdown()


def test_http_without_sqmaps_dir_is_empty_object():
    srv = serve_in_background("127.0.0.1", 0, _TickBeat())
    try:
        port = srv.server_address[1]
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/custom-maps") as r:
            assert json.load(r) == {}
    finally:
        srv.shutdown()
