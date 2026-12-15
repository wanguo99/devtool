"""Render the synthetic project through Compose without running a container."""
import json
import os
from pathlib import Path
import subprocess

from devtool_core.config.device import decode
from devtool_core.config.loader import load
from devtool_core.planning.device import plan


def main():
    root = Path(__file__).resolve().parents[2] / "examples/basic"
    config = load(root, root / "configs/deploy/lab.toml")
    for scope in (None, "example"):
        deployment = plan(decode(config.data), "update", scope)
        raw = json.dumps(deployment.document)
        assert "user@example.invalid" not in raw
        out = subprocess.run(
            ["docker", "compose", "-f", "-", "config", "--format", "json"],
            input=raw, capture_output=True, text=True, check=True,
            env={"PATH": os.environ["PATH"], "MODE": "controller-value"})
        services = json.loads(out.stdout)["services"]
        assert list(services) == ["demo"]
        row = services["demo"]
        assert row["environment"]["MODE"] == "demo"
        assert row["network_mode"] == "none"
        mount, = row["volumes"]
        assert mount["source"] == "/var/tmp/demo-data" and mount["target"] == "/settings"
        assert mount["type"] == "bind" and mount["read_only"]
        assert not mount["bind"].get("create_host_path")
        assert row["entrypoint"] == ["/bin/sh", "-ec"]
        assert len(row["command"]) == 1 and "$MODE" in row["command"][0]
        assert "controller-value" not in out.stdout


if __name__ == "__main__":
    main()
