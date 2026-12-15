import os
from pathlib import Path
import socket
import subprocess
import threading
import tempfile
import unittest
from unittest.mock import patch, MagicMock


from devtool_core.model import DevtoolError
from devtool_core.runtime import ssh_session as ssh


class SSHSessionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_invalid_ssh_password_never_launches_ssh(self):
        with patch.object(ssh.subprocess, "Popen") as launch:
            for secret in (None, "", "bad\nvalue", "bad\0value"):
                with self.assertRaises(DevtoolError), ssh.password_session("user@host", secret):
                    self.fail("invalid password accepted")
            launch.assert_not_called()

    def test_private_socket_binding_and_expiry(self):
        with tempfile.TemporaryDirectory(prefix='devtool-ssh-',dir='/tmp') as root:
            path=Path(root)/'control'
            env={ssh.HOST_ENV:'user@host',ssh.SOCKET_ENV:str(path),ssh.PORT_ENV:'22'}
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                options=ssh.session_options('user@host',environment=env)
                self.assertEqual(options,['-S',str(path),'-o','ControlMaster=no','-o','ProxyCommand=false'])
                for host,port in [('other@host',22),('user@host',2222)]:
                    with self.assertRaises(DevtoolError):
                        ssh.session_options(host,port=port,environment=env)
                os.chmod(root,0o755)
                with self.assertRaises(DevtoolError):
                    ssh.session_options('user@host',environment=env)
                os.chmod(root,0o700)
            path.unlink()
            with self.assertRaises(DevtoolError):
                ssh.session_options('user@host',environment=env)
        self.assertEqual(ssh.session_options('user@host'),[])

    def test_one_shot_askpass_uses_only_private_socket(self):
        secret='fixture-only-not-real'
        master=MagicMock();master.poll.return_value=None
        servers=[];futures=[];observed=[]
        original=ssh.subprocess.Popen
        def fake(args,**kwargs):
            self.assertNotIn(secret,str(args)); self.assertNotIn(secret,str(kwargs['env']))
            self.assertIn('StrictHostKeyChecking=yes',args)
            self.assertIn('PreferredAuthentications=password',args)
            master_path=args[args.index('-S')+1]
            def authenticate():
                # Invoke the actual static helper with a synthetic prompt.
                proc=original([kwargs['env']['SSH_ASKPASS'],'fixture prompt'],env=kwargs['env'],stdout=subprocess.PIPE)
                data,_=proc.communicate(timeout=5);observed.append((proc.returncode,data))
                if proc.returncode==0:
                    server=socket.socket(socket.AF_UNIX);server.bind(master_path);servers.append(server)
            thread=threading.Thread(target=authenticate);thread.start();futures.append(thread)
            return master
        with patch.object(ssh.subprocess,'Popen',side_effect=fake), patch.dict(os.environ,{'PATH':os.defpath}):
            with ssh.password_session('user@host',secret):
                self.assertEqual(observed,[(0,(secret+'\n').encode())])
                self.assertNotIn('DEVTOOL_ASKPASS_SOCKET',os.environ)
                path = Path(os.environ[ssh.SOCKET_ENV])
                self.assertTrue(path.exists())
            self.assertFalse(path.parent.exists())
            master.terminate.assert_called_once()
            master.wait.assert_called_once()
            self.assertNotIn(ssh.SOCKET_ENV, os.environ)
        for thread in futures:thread.join(5)
        for server in servers:server.close()
