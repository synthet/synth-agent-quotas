"""run-windows.ps1 checks the Python version before it uses or creates .venv.

Each test runs the real script in a temporary folder with stand-in Python programs. The folder has no
.env, so the script always stops before it can start a dashboard.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows launcher")

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run-windows.ps1"
SYSTEM = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
POWERSHELL = SYSTEM / "WindowsPowerShell" / "v1.0" / "powershell.exe"

# <exe>.version: the version it reports; without it the program fails like a broken Python.
# <exe>.list: what `py -0p` prints. `-m venv <dir>` makes a .venv that reports the same version.
FAKE_PYTHON = r"""
using System; using System.IO; using System.Reflection;
public static class FakePython {
    public static int Main(string[] args) {
        string me = Assembly.GetExecutingAssembly().Location;
        string line = string.Join(" ", args);
        File.AppendAllText(me + ".log", line + "\n");
        if (line == "-0p") { if (File.Exists(me + ".list")) Console.Write(File.ReadAllText(me + ".list")); return 0; }
        if (!File.Exists(me + ".version")) { Console.Error.WriteLine("No Python at this path"); return 103; }
        if (line.Contains("version_info")) { Console.WriteLine(File.ReadAllText(me + ".version")); return 0; }
        int venv = Array.IndexOf(args, "venv");
        if (venv > 0) {
            string exe = Path.Combine(args[venv + 1], "Scripts", "python.exe");
            Directory.CreateDirectory(Path.GetDirectoryName(exe));
            File.Copy(me, exe, true);
            File.Copy(me + ".version", exe + ".version", true);
        }
        return 0;
    }
}
"""


@pytest.fixture(scope="module")
def fake_python(tmp_path_factory):
    folder = tmp_path_factory.mktemp("fake")
    (folder / "fake.cs").write_text(FAKE_PYTHON, encoding="ascii")
    subprocess.run(
        [str(POWERSHELL), "-NoProfile", "-Command",
         "Add-Type -Path fake.cs -OutputAssembly fake.exe -OutputType ConsoleApplication"],
        cwd=folder, check=True, timeout=60,
    )
    return folder / "fake.exe"


@pytest.fixture
def checkout(tmp_path, fake_python):
    root = tmp_path / "check out"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts")

    def add(path, version=None, listed=()):
        exe = tmp_path / path
        exe.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(fake_python, exe)
        if version:
            Path(f"{exe}.version").write_text(version, encoding="ascii")
        if listed:
            Path(f"{exe}.list").write_text("".join(f" -V:{v}  {p}\n" for v, p in listed), encoding="ascii")
        return exe

    def run():
        done = subprocess.run(
            [str(POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "scripts/run-windows.ps1"],
            cwd=root, env={**os.environ, "PATH": f"{tmp_path / 'path'};{SYSTEM}"},
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
        )
        return done.returncode, " ".join(done.stdout.split())

    add.root, add.run = root, run
    return add


def _files(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file() and p.suffix != ".log"}


@pytest.mark.parametrize("version", ["3.10.7", "3.9.13", "2.7.18"])
def test_old_venv_stops_the_start_and_is_kept(checkout, version):
    checkout("check out/.venv/Scripts/python.exe", version)
    checkout("path/py.exe", "3.12.10")
    before = _files(checkout.root / ".venv")

    code, out = checkout.run()

    assert code == 1
    assert f"Python {version}" in out and "3.11 or newer" in out
    assert "Starting AI Quotas" not in out
    assert _files(checkout.root / ".venv") == before


def test_broken_venv_stops_the_start_and_is_kept(checkout):
    checkout("check out/.venv/Scripts/python.exe")
    before = _files(checkout.root / ".venv")

    code, out = checkout.run()

    assert code == 1
    assert "does not run" in out and "3.11 or newer" in out
    assert _files(checkout.root / ".venv") == before


@pytest.mark.parametrize("content", ["pyvenv.cfg", "bin/python", "Lib/site-packages/kept.py"])
def test_venv_without_a_windows_python_stops_the_start_and_is_kept(checkout, content):
    # "-m venv" writes over such a folder: one made in WSL, or one that lost its Scripts folder.
    py = checkout("path/py.exe", "3.12.10")
    kept = checkout.root / ".venv" / content
    kept.parent.mkdir(parents=True)
    kept.write_text("version = 3.10.12", encoding="ascii")
    before = _files(checkout.root / ".venv")

    code, out = checkout.run()

    assert code == 1
    assert "no Windows Python" in out and "3.11 or newer" in out
    assert "Starting AI Quotas" not in out
    assert not Path(f"{py}.log").exists()
    assert _files(checkout.root / ".venv") == before


def test_empty_venv_folder_is_filled(checkout):
    checkout("path/py.exe", "3.12.10")
    (checkout.root / ".venv").mkdir()

    _, out = checkout.run()

    assert (checkout.root / ".venv/Scripts/python.exe").exists()
    assert "Starting AI Quotas" in out


@pytest.mark.parametrize("version", ["3.11.0", "3.12.10", "3.14.1"])
def test_supported_venv_passes_the_check(checkout, version):
    checkout("check out/.venv/Scripts/python.exe", version)

    _, out = checkout.run()

    assert "Starting AI Quotas" in out
    assert "or newer" not in out


def test_new_venv_uses_the_default_python_when_it_is_new_enough(checkout):
    py = checkout("path/py.exe", "3.12.10")

    _, out = checkout.run()

    assert "-3 -m venv .venv" in Path(f"{py}.log").read_text()
    assert (checkout.root / ".venv/Scripts/python.exe").exists()
    assert "Starting AI Quotas" in out


@pytest.mark.parametrize("line", ["{}", "{} *", '"{}"'], ids=["plain", "default mark last", "quoted"])
def test_new_venv_skips_an_old_default_python(checkout, line):
    old = checkout("path/python.exe", "3.10.7")
    new = checkout("other place/python.exe", "3.13.2")
    py = checkout("path/py.exe", "3.10.7", listed=[("3.10 *", old), ("3.13", line.format(new))])

    _, out = checkout.run()

    assert "-m venv .venv" in Path(f"{new}.log").read_text()
    assert "venv" not in Path(f"{py}.log").read_text()
    assert "Starting AI Quotas" in out


@pytest.mark.parametrize("found", [True, False])
def test_no_new_venv_without_a_supported_python(checkout, found):
    if found:
        old = checkout("path/python.exe", "3.10.7")
        checkout("path/py.exe", "3.10.7", listed=[("3.10 *", old)])

    code, out = checkout.run()

    assert code == 1
    assert "3.11 or newer" in out and "not found" in out
    assert not (checkout.root / ".venv").exists()
