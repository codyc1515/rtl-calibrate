"""Docker regression: root must reopen a non-root-owned SQLite history volume.

Run on the Docker host after building rtl-calibrate:check. No SDR hardware needed.
Security flags are taken from compose.portainer.yaml, not duplicated in the test.
"""
import json
from pathlib import Path
import subprocess
import sys
import uuid


def run(args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def main():
    image = sys.argv[1] if len(sys.argv) > 1 else "rtl-calibrate:check"
    config = json.loads(run(
        ["docker", "compose", "-f", "compose.portainer.yaml", "config", "--format", "json"],
        capture_output=True,
    ).stdout)["services"]["calibrate"]
    volume = "rtl-calibrate-storage-check-" + uuid.uuid4().hex
    run(["docker", "volume", "create", volume], capture_output=True)
    try:
        def container(code, flags=(), check=True):
            return subprocess.run(
                ["docker", "run", "--rm", "--volume", volume + ":/data",
                 *flags, "--entrypoint", "python3", image, "-c", code],
                check=check, text=True, capture_output=True,
            )

        # Seed with the image's non-root user, including private existing DB files.
        container("""
import os
from rtl_calibrate.storage import Storage
s = Storage("/data")
s.db.execute("CREATE TABLE permission_probe(n INTEGER)")
s.db.execute("INSERT INTO permission_probe VALUES(1)")
s.db.commit()
s.db.close()
assert os.stat("/data").st_uid == 10001
os.chmod("/data/history.sqlite3", 0o600)
os.chmod("/data", 0o700)
""")
        # Reproduce the old failure; fail the test if this is not a DAC failure.
        broken = container(
            'from rtl_calibrate.storage import Storage; Storage("/data")',
            ["--user", "0:0", "--cap-drop", "ALL", "--read-only"],
            check=False,
        )
        assert broken.returncode != 0 and (
            "Permission denied" in broken.stderr or "unable to open database file" in broken.stderr
        ), broken.stdout + broken.stderr

        flags = ["--user", config["user"]]
        for capability in config.get("cap_drop", []):
            flags += ["--cap-drop", capability]
        for capability in config.get("cap_add", []):
            flags += ["--cap-add", capability]
        for option in config.get("security_opt", []):
            flags += ["--security-opt", option]
        if config.get("read_only"):
            flags += ["--read-only"]
        assert config["user"] == "0:0"
        assert config.get("read_only") is True

        container("""
from pathlib import Path
from rtl_calibrate.storage import Storage
s = Storage("/data")
assert s.db.execute("SELECT sum(n) FROM permission_probe").fetchone()[0] == 1
s.db.execute("INSERT INTO permission_probe VALUES(2)")
s.db.commit()
s.db.close()
Path("/data/health.json").write_text('{"ok": true}')
""", flags)
        # Reopen after process exit to verify committed history and health writes.
        container("""
from pathlib import Path
from rtl_calibrate.storage import Storage
s = Storage("/data")
assert s.db.execute("SELECT sum(n) FROM permission_probe").fetchone()[0] == 3
assert Path("/data/health.json").read_text() == '{"ok": true}'
s.db.close()
""", flags)
        print("PASS: reproduced missing-capability failure; preserved and reopened history with Portainer security settings")
    finally:
        run(["docker", "volume", "rm", volume], capture_output=True)


if __name__ == "__main__":
    main()
