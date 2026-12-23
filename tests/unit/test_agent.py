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
            self.assertIn("upload", run("upload", "id", "--approval", "b"*64, "--file", str(profile)))
            run("receipt", "../data", code=2)
            self.assertIn("offline-plan", self.cli("deploy", "ps", "-d", "lab", "--dry-run"))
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
        with self.assertRaises(DevtoolError):
            guard_direct(run, settings, {})
        settings['agent_enrollment']='/etc/demo'
        with self.assertRaises(DevtoolError):
            guard_direct(run,settings,{})
        reply.stdout = "never-enrolled"
        guard_direct(run,settings,{})
        with self.assertRaises(DevtoolError):
            guard_direct(run,dict(settings,agent_only=True),{})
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

    def test_registered_route(self):
        from types import SimpleNamespace as NS
        from devtool_core.delivery.agent import route
        from devtool_core.model import DevtoolError
        deployment = NS(settings=dict(agent='/agent',project='lab'),device={},
                        document=dict(services=dict(web=dict(container_name='one'))))
        args = NS(action='update',request='req',approval='a'*64,native_args=[])
        spec = dict(name='one',service='web',project='lab',registration='MANAGED')
        ticket = dict(approval=args.approval,id='req',action='upgrade',target='alpha')
        with patch('devtool_core.delivery.agent.transport'), patch('devtool_core.delivery.agent.scope_for',
                return_value=dict(projects=['lab'],containers=['one'],registry=dict(alpha=spec))), \
                patch('devtool_core.delivery.agent.query') as query:
            query.side_effect = [dict(phase='unknown'),ticket,dict(ticket,phase='waiting_verification')]
            self.assertEqual(route(args,deployment),3)
            spec['registration']='MIGRATING'
            query.side_effect = [dict(phase='unknown')]
            with self.assertRaises(DevtoolError):
                route(args,deployment)
            query.side_effect = [dict(ticket,phase='waiting_verification'),dict(ticket,phase='success')]
            self.assertEqual(route(args,deployment),0)
            spec['name']='other'
            with self.assertRaises(DevtoolError):
                route(args,deployment)

    def test_verification_handoff(self):
        import json
        from types import SimpleNamespace
        from devtool_core.delivery.agent import query
        from devtool_core.model import DevtoolError
        data = dict(id="req",recovering=True,failed_evidence="a"*64,phase="waiting_verification")
        def run(command):
            return SimpleNamespace(returncode=0,stdout=json.dumps(dict(ok=True,data=data)))
        self.assertEqual(query(run,'/agent','verify','req','a'*64),data)
        with self.assertRaises(DevtoolError):
            query(run,'/agent','verify','req','b'*64)
        data['recovering']=False
        with self.assertRaises(DevtoolError):
            query(run,'/agent','verify','req','a'*64)

    def test_cross_site_pending(self):
        from devtool_core.delivery.agent import display
        with patch("builtins.print"):
            for phase in ("reserved", "waiting_verification", "awaiting_commit", "commit_prepared", "commit_recorded"):
                for op in ("receipt", "submit", "verify"):
                    self.assertEqual(display(op, {"phase": phase}), 3)
            self.assertEqual(display("receipt", {"phase": "success"}), 0)
            self.assertEqual(display("receipt", {"phase": "rolled_back"}), 1)

    def test_file_scope_rechecked(self):
        from types import SimpleNamespace
        from devtool_core.delivery.agent import route, guard_direct
        from devtool_core.model import DevtoolError
        settings = dict(agent="/usr/bin/demo", project="lab")
        files = dict(db="db1", app="app1")
        deployment = SimpleNamespace(settings=settings, document=dict(services={}), file_scope=files, device={})
        rows = {k:dict(project="lab", service=k, name=v, registration="UNMANAGED") for k,v in files.items()}
        scope = dict(registry=rows, projects=["lab"], containers=list(files.values()))
        with patch("devtool_core.delivery.agent.transport"), patch("devtool_core.delivery.agent.scope_for", return_value=scope):
            self.assertIsNone(route(SimpleNamespace(),deployment))
            guard_direct(None, settings, {}, file_scope=files)
            for state in ("MANAGED","MIGRATING","unknown"):
                rows["db"]["registration"] = state
                with self.assertRaises(DevtoolError):
                    guard_direct(None,settings,{},file_scope=files)
            del rows["db"]
            with self.assertRaises(DevtoolError):
                route(SimpleNamespace(),deployment)
