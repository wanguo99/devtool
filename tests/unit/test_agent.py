from unittest.mock import patch
from .test_selection import Workspace


class Agent(Workspace):
    def test_agent(self):
        profile = self.root / "configs/deploy/lab.toml"
        profile.write_text(profile.read_text().replace("[deployment]", '[deployment]\nagent="/usr/bin/demo"\nagent_only=true\nagent_inbox="/srv/incoming"'))
        with patch("devtool_core.delivery.agent.transport") as ssh:
            def run(*args, code=0):
                return self.cli("deploy", "agent", *args, "-d", "lab", "--dry-run", code=code)
            self.assertIn("offline-plan", run("services"))
            self.assertIn("approved", run("submit", "approved"))
            self.assertIn("upload", run("upload", str(profile)))
            run("receipt", "../data", code=2)
            self.cli("deploy", "ps", "-d", "lab", "--dry-run", code=2)
            ssh.assert_not_called()
