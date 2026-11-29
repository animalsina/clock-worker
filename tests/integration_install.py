"""Install, upgrade and uninstall on a disposable HOME under Weston."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def run(args, env, timeout=45):
    result = subprocess.run(args, env=env, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    assert result.returncode == 0, (args, result.stdout, result.stderr)
    return result.stdout


def main():
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder)
        env = dict(os.environ, HOME=folder, XDG_CONFIG_HOME=str(home/".config"),
                   XDG_DATA_HOME=str(home/".local/share"), GSETTINGS_BACKEND="memory")
        config = home/".config/workbreak-guard"
        installed = home/".local/share/workbreak-guard/workbreak_guard.py"
        launcher = home/".local/bin/workbreak-guard"
        install = ["bash", "install.sh", "--no-autostart", "--no-start"]
        run(install, env)
        assert installed.read_bytes() == (ROOT/"workbreak_guard.py").read_bytes()
        assert run([str(launcher), "--status-autostart"], env).strip() == "disabled"
        config.mkdir(parents=True, exist_ok=True)
        (config/"settings.json").write_text(json.dumps({
            "enabled": False, "audio_enabled": False, "slack_call_tracking_enabled": False,
            "google_drive_backup_frequency": "off"}))
        sentinel = config/"preserved-test.json"
        sentinel.write_text('{"test": true}')
        with (home/"app.log").open("w+") as log:
            process = subprocess.Popen([str(launcher)], env=env, stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise AssertionError("installed process exited")
                    if (config/"app.pid").exists():
                        break
                    time.sleep(0.1)
                else:
                    raise AssertionError("installed process did not start")
                assert run(install, env)
                assert process.wait(timeout=15) == 0
                assert not (config/"app.pid").exists()
                assert sentinel.read_text() == '{"test": true}'
                assert json.loads((config/"settings.json").read_text())["enabled"] is False
                assert installed.read_bytes() == (ROOT/"workbreak_guard.py").read_bytes()
                assert run(["bash", "uninstall.sh"], env)
                assert not installed.exists() and not launcher.exists()
                assert sentinel.exists() and (config/"activity-log.json").exists()
                print("INSTALL_UPGRADE: clean install, running upgrade, graceful shutdown, preserved data and uninstall passed")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                log.seek(0)
                print(log.read()[-5000:])


if __name__ == "__main__":
    main()
