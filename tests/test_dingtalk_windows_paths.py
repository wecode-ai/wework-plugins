"""Exercise script-relative loading through the actual PowerShell -File boundary."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/dingtalk/scripts"


def powershell_executable() -> str | None:
    configured = os.environ.get("DINGTALK_TEST_POWERSHELL")
    if configured:
        # An explicit engine must fail visibly if it cannot be launched.
        return shutil.which(configured) or configured
    if sys.platform == "win32":
        candidate = (
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        if candidate.is_file():
            return str(candidate)
    return shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(powershell_executable(), "PowerShell is not available")
class DingTalkScriptPathTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.scripts = self.root / "plugin with spaces [fixture]" / "scripts"
        self.scripts.mkdir(parents=True)
        for name in (
            "invoke-dws.ps1",
            "run-python.ps1",
            "run-dws.ps1",
            "ensure-dws-ready.ps1",
            "install-dws.ps1",
            "local-dws-ready.ps1",
        ):
            shutil.copy2(SCRIPTS / name, self.scripts / name)

        # Replace only the business Python entry. All production PowerShell
        # wrappers and their nested script calls execute unchanged.
        (self.scripts / "dws.py").write_text(
            "import json, sys\n"
            "if sys.argv[1:2] == ['exit-test']:\n"
            "    sys.exit(37)\n"
            "print(json.dumps({'args': sys.argv[1:]}))\n",
            encoding="utf-8",
        )
        binaries = self.root / "mock binaries"
        binaries.mkdir()
        if sys.platform == "win32":
            python = binaries / "python3.cmd"
            python.write_text(
                '@echo off\n"%DINGTALK_TEST_PYTHON%" %*\n', encoding="ascii"
            )
            dws = binaries / "dws.cmd"
            dws.write_text(
                '@echo off\n'
                'if "%~1"=="version" exit /b 0\n'
                'if "%~1"=="auth" if "%~2"=="status" (\n'
                '  echo {"authenticated":true}\n'
                '  exit /b 0\n'
                ')\n'
                'if "%~1"=="contact" if "%~2"=="user" exit /b 0\n'
                'exit /b 23\n',
                encoding="ascii",
            )
        else:
            python = binaries / "python3"
            python.write_text(
                '#!/bin/sh\nexec "$DINGTALK_TEST_PYTHON" "$@"\n',
                encoding="ascii",
            )
            python.chmod(0o755)
            dws = binaries / "dws"
            dws.write_text(
                '#!/bin/sh\n'
                'case "$1:$2" in\n'
                'version:*) exit 0 ;;\n'
                'auth:status) echo \'{"authenticated":true}\'; exit 0 ;;\n'
                'contact:user) exit 0 ;;\n'
                '*) exit 23 ;;\n'
                'esac\n',
                encoding="ascii",
            )
            dws.chmod(0o755)
        self.dws = dws
        self.environment = {
            **os.environ,
            "PATH": str(binaries) + os.pathsep + os.environ.get("PATH", ""),
            "DINGTALK_TEST_PYTHON": sys.executable,
            "DWS_BINARY_PATH": str(dws),
        }

    def script_path(self, path: Path, extended: bool) -> str:
        value = str(path.resolve())
        if not extended or value.startswith("\\\\?\\"):
            return value
        if value.startswith("\\\\"):
            return "\\\\?\\UNC\\" + value[2:]
        return "\\\\?\\" + value

    def invoke(self, script: str, arguments: list[str], extended: bool):
        executable = powershell_executable()
        assert executable
        return subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                self.script_path(self.scripts / script, extended),
                *arguments,
            ],
            cwd=self.root,
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def path_modes(self):
        return (False, True) if sys.platform == "win32" else (False,)

    def test_script_chain_preserves_arguments(self):
        cases = (
            ("run-python.ps1", ["direct", "value with spaces"]),
            ("run-dws.ps1", ["todo", "list", "value with spaces"]),
            ("ensure-dws-ready.ps1", ["plugin-health"]),
        )
        for extended in self.path_modes():
            for script, expected in cases:
                with self.subTest(script=script, extended=extended):
                    arguments = expected
                    if script == "run-python.ps1":
                        arguments = [
                            "-ScriptPath",
                            self.script_path(self.scripts / "dws.py", extended),
                            *expected,
                        ]
                    elif script == "ensure-dws-ready.ps1":
                        arguments = []
                    result = self.invoke(script, arguments, extended)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout), {"args": expected})

    def test_nested_wrappers_preserve_failure_exit_code(self):
        for extended in self.path_modes():
            with self.subTest(extended=extended):
                result = self.invoke("run-dws.ps1", ["exit-test"], extended)
                self.assertEqual(result.returncode, 37, result.stderr)

    def test_installer_and_local_readiness_reuse_mock_cli(self):
        for extended in self.path_modes():
            with self.subTest(extended=extended):
                installed = self.invoke("install-dws.ps1", ["-PrintPath"], extended)
                self.assertEqual(installed.returncode, 0, installed.stderr)
                self.assertEqual(installed.stdout.strip(), str(self.dws))
                ready = self.invoke("local-dws-ready.ps1", [], extended)
                self.assertEqual(ready.returncode, 0, ready.stderr)
                self.assertIn("DWS is installed and authenticated.", ready.stdout)


if __name__ == "__main__":
    unittest.main()
