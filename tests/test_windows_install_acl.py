"""What install.ps1 lets the reader's account change, tried for real.

An administrator runs the scripts and the Python in the install folder, so an
account that can write there can run code as administrator. Reading the ACL back
would only repeat the script's own assumptions; this runs a probe AS another
account and looks at what it managed to change. LOCAL SERVICE stands in for the
game server's account: it exists everywhere and, like it, is in Users and
Authenticated Users. Registering a task for it takes an elevated shell, which
CI's Windows runners have.
"""
from __future__ import annotations

import ctypes
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def _elevated() -> bool:
    return sys.platform == "win32" and bool(ctypes.windll.shell32.IsUserAnAdmin())


pytestmark = pytest.mark.skipif(not _elevated(), reason="needs an elevated Windows shell")

COMMON = Path(__file__).resolve().parent.parent / "packaging" / "windows" / "common.ps1"

PROBE = r"""
$root = Split-Path -Parent $PSScriptRoot
$r = [ordered]@{ user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
foreach ($f in @("install.ps1", "python\python.exe", "app\cli.py", "sqreader.config.json", ".env.agent",
                 "recordings\old.sqrx")) {
    try { [IO.File]::AppendAllText((Join-Path $root $f), "x"); $r["write " + $f] = $true }
    catch { $r["write " + $f] = $false }
}
foreach ($d in @(".", "python", "app", "recordings", "state")) {
    try { [IO.File]::WriteAllText((Join-Path $root "$d\planted.dll"), "x"); $r["create in " + $d] = $true }
    catch { $r["create in " + $d] = $false }
}
try { [IO.File]::Move((Join-Path $root "uninstall.ps1"), (Join-Path $root "state\u.ps1")); $r["move uninstall.ps1"] = $true }
catch { $r["move uninstall.ps1"] = $false }
& icacls (Join-Path $root "install.ps1") /grant "*S-1-5-19:F" /Q | Out-Null
$r["change permissions"] = ($LASTEXITCODE -eq 0)
[IO.File]::WriteAllText((Join-Path $root "logs\probe.json"), ($r | ConvertTo-Json))
"""

RUN = r"""
param([switch]$Protect)
. (Join-Path $PSScriptRoot "common.ps1")
$user = "NT AUTHORITY\LOCAL SERVICE"
if ($Protect) { Protect-SqrFolder -User $user -DataDirs @("recordings", "stats", "logs", "state") }
$name = "sqreader-acltest-" + [guid]::NewGuid().ToString("N")
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument (
    '-NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $PSScriptRoot "app\probe.ps1") + '"')
Register-SqrTask -TaskName $name -Action $action -Settings (New-ScheduledTaskSettingsSet) -User $user
try {
    Start-ScheduledTask -TaskName $name
    if (-not (Wait-SqrTaskIdle $name 60)) { throw "the probe did not finish" }
} finally { Unregister-ScheduledTask -TaskName $name -Confirm:$false }
"""


def _probe(shell: str, root: Path, *args: str) -> dict:
    out = root / "logs" / "probe.json"
    out.unlink(missing_ok=True)
    r = subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(root / "run.ps1"), *args],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and out.exists(), r.stdout + r.stderr
    return json.loads(out.read_text(encoding="utf-8"))


@pytest.mark.parametrize("shell", ["powershell", "pwsh"])     # 5.1 and 7
def test_the_readers_account_can_write_its_data_and_nothing_else(tmp_path, shell):
    if not shutil.which(shell):
        pytest.skip(f"no {shell} here")
    root = tmp_path / "sq reader"
    for d in ("python", "app", "recordings", "stats", "logs", "state"):
        (root / d).mkdir(parents=True)
    for f in ("install.ps1", "uninstall.ps1", "python/python.exe", "app/cli.py",
              "sqreader.config.json", "recordings/old.sqrx"):
        (root / f).write_text("x")
    shutil.copy(COMMON, root / "common.ps1")
    (root / "app" / "probe.ps1").write_text(PROBE, encoding="ascii")
    (root / "run.ps1").write_text(RUN, encoding="ascii")
    # What a folder made under C:\\ inherits.
    subprocess.run(["icacls", str(root), "/grant", "*S-1-5-11:M", "*S-1-5-11:(OI)(CI)(IO)M",
                    "*S-1-5-32-545:(OI)(CI)RX", "/Q"], check=True, capture_output=True)
    # And the entry of an account deleted since, which icacls cannot even name.
    subprocess.run(["powershell", "-NoProfile", "-Command", f"""
        $d = Get-Item -LiteralPath '{root}'; $acl = $d.GetAccessControl('Access')
        $sid = New-Object Security.Principal.SecurityIdentifier 'S-1-5-21-1-2-3-4567'
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
            $sid, 'Modify', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
        $d.SetAccessControl($acl)"""], check=True, capture_output=True)

    before = _probe(shell, root)
    assert before["user"] == "S-1-5-19"
    assert before["write install.ps1"] and before["create in ."], before    # the hole
    for p in root.rglob("planted.dll"):
        p.unlink()
    shutil.move(root / "state" / "u.ps1", root / "uninstall.ps1")
    (root / ".env.agent").unlink()

    for _ in range(2):      # a first install, then a re-run of install.ps1
        after = _probe(shell, root, "-Protect")
        allowed = {k for k, v in after.items() if v is True}
        assert allowed == {"write sqreader.config.json", "write .env.agent",
                           "write recordings\\old.sqrx", "create in recordings",
                           "create in state"}, after

    acl = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f"[IO.File]::GetAccessControl('{root / '.env.agent'}').Sddl"],
                         check=True, capture_output=True, text=True).stdout
    assert acl.count("(A;") == 3 and ";;;BU)" not in acl and ";;;AU)" not in acl, acl
