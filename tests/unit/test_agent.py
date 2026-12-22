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
            self.assertIn("approved", run("submit", "approved", "--approval", "a"*64))
            run("submit","approved",code=2)
            run("services","--approval","a"*64,code=2)
            self.assertIn("upload", run("upload", str(profile)))
            run("receipt", "../data", code=2)
            self.cli("deploy", "ps", "-d", "lab", "--dry-run", code=2)
            ssh.assert_not_called()

    def test_direct_guard(self):
        import json
        from types import SimpleNamespace
        from devtool_core.delivery.agent import guard_direct
        from devtool_core.model import DevtoolError
        settings = dict(agent="/usr/bin/demo", project="lab")
        reply = SimpleNamespace(returncode=0, stdout="absent\n")
        def run(command):
            self.assertIn("/usr/bin/demo services", command)
            return reply
        guard_direct(run, settings, {})
        reply.stdout = json.dumps(dict(ok=True,data=dict(projects=["lab"],containers=["db"])))
        with self.assertRaises(DevtoolError):
            guard_direct(run, settings, {})
        settings["project"]="other"
        guard_direct(run, settings, {"web":dict(container_name="web")})
        with self.assertRaises(DevtoolError):
            guard_direct(run, settings, {"web":dict(container_name="db")})
        with self.assertRaises(DevtoolError):
            guard_direct(run, settings, {}, remove_image=True)
        for reply.stdout in ("", "{}", "null"):
            with self.assertRaises(DevtoolError):
                guard_direct(run, settings, {})

    def test_submit_checks_returned_identity_and_approval(self):
        import json
        from types import SimpleNamespace
        from devtool_core.delivery.agent import invoke
        from devtool_core.model import DevtoolError
        args = SimpleNamespace(operation="submit", key="approved", approval="a"*64, dry_run=False)
        with patch("devtool_core.delivery.agent.transport") as ssh, patch("builtins.print"):
            run = ssh.return_value.__enter__.return_value
            for key, approval in [("approved",args.approval), ("other",args.approval), ("approved","b"*64)]:
                data = dict(id=key, approval=approval, phase="success")
                run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(dict(ok=True,data=data)))
                if key == args.key and approval == args.approval:
                    self.assertEqual(invoke(args, {}, dict(agent="/usr/bin/demo")),0)
                    run.assert_called_once_with("/usr/bin/demo submit approved --approval " + args.approval)
                else:
                    with self.assertRaises(DevtoolError):
                        invoke(args, {}, dict(agent="/usr/bin/demo"))
