"""Unit tests for the enrollment-credential store and HW fingerprint."""
import re

import pytest

from sqreader import agent_creds, hwfp


def test_hwfp_is_stable_hex(monkeypatch):
    fp1 = hwfp.compute()
    fp2 = hwfp.compute()
    assert fp1 == fp2
    assert re.fullmatch(r"[0-9a-f]{64}", fp1)


def test_primary_mac_skips_randomised_multicast(monkeypatch):
    # A random uuid.getnode() sets the multicast bit (bit 40) — must be ignored.
    monkeypatch.setattr(hwfp.uuid, "getnode", lambda: (0x01 << 40) | 0x123456)
    assert hwfp._primary_mac() == ""
    monkeypatch.setattr(hwfp.uuid, "getnode", lambda: 0x00AABBCCDDEE)
    assert hwfp._primary_mac() == "00aabbccddee"


def test_write_then_load_round_trip(tmp_path):
    p = tmp_path / ".env.agent"
    agent_creds.write({
        "SQREADER_CENTRAL_URL": "https://c.example",
        "SQREADER_AGENT_ID": "eu1",
        "SQREADER_AGENT_SECRET_HEX": "ab" * 32,
        "SQREADER_PUSH_URL": "https://c.example/ingest",
        "SQREADER_COMMUNITY": "testcom",
        "SQREADER_BOUND_HW": "deadbeef",
    }, path=p)
    creds = agent_creds.load(p)
    assert creds is not None
    assert creds["SQREADER_AGENT_ID"] == "eu1"
    assert creds["SQREADER_AGENT_SECRET_HEX"] == "ab" * 32
    assert creds["SQREADER_COMMUNITY"] == "testcom"
    assert agent_creds.is_enrolled(p) is True


def test_file_is_0600(tmp_path):
    import os
    import sys
    p = tmp_path / ".env.agent"
    agent_creds.write({"SQREADER_AGENT_ID": "x", "SQREADER_AGENT_SECRET_HEX": "y"},
                      path=p)
    if sys.platform != "win32":
        assert oct(os.stat(p).st_mode & 0o777) == "0o600"


def test_windows_acl_drops_the_groups_everyone_is_in(tmp_path):
    """chmod does nothing for reads on Windows, and a folder under C:\\ hands
    Users read and Authenticated Users modify. An account the folder names on
    its own (a panel's FTP service) keeps what it had."""
    import subprocess
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows ACLs")
    subprocess.run(["icacls", str(tmp_path), "/grant", "*S-1-5-32-545:(OI)(CI)RX",
                    "*S-1-5-11:(OI)(CI)(IO)M", "*S-1-5-19:(OI)(CI)M", "/Q"],
                   check=True, capture_output=True)

    def sddl(path):
        # Not Get-Acl: it does not load when PowerShell 7 started this run.
        return subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"[IO.File]::GetAccessControl('{path}').Sddl"],
            check=True, capture_output=True, text=True).stdout

    plain = tmp_path / "plain.txt"
    plain.write_text("x")
    assert ";;;BU)" in sddl(plain) and ";;;AU)" in sddl(plain)   # the leak

    p = tmp_path / ".env.agent"
    for _ in range(2):      # a first enrolment, then a re-enrolment over it
        agent_creds.write({"SQREADER_AGENT_ID": "x",
                           "SQREADER_AGENT_SECRET_HEX": "y"}, path=p)
        acl = sddl(p)
        assert ";;;BU)" not in acl and ";;;AU)" not in acl, acl
        assert ";;;LS)" in acl, acl
        assert agent_creds.is_enrolled(p) is True
    assert not list(tmp_path.glob("*.tmp"))


def test_write_in_place_when_the_folder_is_read_only(tmp_path, monkeypatch):
    """install.ps1 gives the reader's account the file, not the folder."""
    from pathlib import Path

    def refused(self, *_a, **_kw):
        raise PermissionError(13, "Permission denied", str(self))

    p = tmp_path / ".env.agent"
    monkeypatch.setattr(Path, "touch", refused)
    fields = {"SQREADER_AGENT_ID": "x", "SQREADER_AGENT_SECRET_HEX": "y"}
    with pytest.raises(PermissionError):
        agent_creds.write(fields, path=p)       # no file to fall back to
    p.write_text("")                            # what the installer leaves
    assert agent_creds.is_enrolled(p) is False
    agent_creds.write(fields, path=p)
    assert agent_creds.is_enrolled(p) is True


def test_unknown_field_rejected(tmp_path):
    with pytest.raises(ValueError, match="unknown credential fields"):
        agent_creds.write({"NOT_A_FIELD": "v"}, path=tmp_path / ".env.agent")


def test_missing_file_not_enrolled(tmp_path):
    p = tmp_path / "nope.env"
    assert agent_creds.load(p) is None
    assert agent_creds.is_enrolled(p) is False


def test_env_var_overrides_file(tmp_path, monkeypatch):
    p = tmp_path / ".env.agent"
    agent_creds.write({"SQREADER_AGENT_ID": "fromfile",
                       "SQREADER_AGENT_SECRET_HEX": "s"}, path=p)
    monkeypatch.setenv("SQREADER_AGENT_ID", "fromenv")
    creds = agent_creds.load(p)
    assert creds is not None and creds["SQREADER_AGENT_ID"] == "fromenv"


def test_load_ignores_comments_and_unknown_lines(tmp_path):
    p = tmp_path / ".env.agent"
    p.write_text(
        "# a comment\n"
        "\n"
        "GARBAGE LINE NO EQUALS\n"
        "UNKNOWN_KEY=ignored\n"
        "SQREADER_AGENT_ID=eu1\n"
        "SQREADER_AGENT_SECRET_HEX=abc\n",
        encoding="utf-8",
    )
    creds = agent_creds.load(p)
    assert creds == {"SQREADER_AGENT_ID": "eu1",
                     "SQREADER_AGENT_SECRET_HEX": "abc"}


def test_partial_creds_not_enrolled(tmp_path):
    p = tmp_path / ".env.agent"
    agent_creds.write({"SQREADER_CENTRAL_URL": "https://c"}, path=p)  # no id/secret
    assert agent_creds.is_enrolled(p) is False


def test_config_push_defaults_off():
    from sqreader import config
    assert config.DEFAULTS["push_enabled"] is False
    assert config.DEFAULTS["central_url"] is None
    assert config.DEFAULTS["push_replay"] is True
