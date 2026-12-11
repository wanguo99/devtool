import os
from pathlib import Path
import socket
import subprocess
import threading
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from devtool_core.cli import application, firmware
from devtool_core.model import DevtoolError
from devtool_core.runtime import ssh_session as ssh


class SSHSessionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def test_mode_and_destination_are_explicit(self):
        self.assertEqual(ssh.command_options(['deploy','--host','user@host','--ssh-auth','password']),
                         (['deploy','--host','user@host'], 'user@host', True, None))
        self.assertEqual(ssh.command_options(['deploy','--host=user@host','--ssh-auth=key']),
                         (['deploy','--host=user@host'], None, True, None))
        for argv in (['deploy','--ssh-auth','password'],
                     ['deploy','--host','user@host','--host','other@host','--ssh-auth=password'],
                     ['deploy','--host','-user@host','--ssh-auth=password'],
                     ['deploy','--host','user@host','--ssh-auth=secret']):
            with self.subTest(argv=argv), self.assertRaises(DevtoolError):
                ssh.command_options(argv)
        raw = ['exec','--','echo','--ssh-auth','password']
        self.assertEqual(ssh.command_options(raw),(raw,None,False,None))

    def test_private_socket_binding_and_expiry(self):
        with tempfile.TemporaryDirectory(prefix='devtool-ssh-',dir='/tmp') as root:
            path=Path(root)/'control'
            env={ssh.HOST_ENV:'user@host',ssh.SOCKET_ENV:str(path)}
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

    def test_no_terminal_fails_before_ssh(self):
        with patch.object(ssh.os,'open',side_effect=OSError('no tty')), patch.object(ssh.subprocess,'Popen') as spawn:
            with self.assertRaisesRegex(DevtoolError,'controlling terminal'):
                with ssh.password_session('user@host'):
                    self.fail('must never reach execution')
            spawn.assert_not_called()
        self.assertNotIn(ssh.HOST_ENV,os.environ)

    def test_foreground_master_cleanup_and_no_secret(self):
        master=MagicMock();master.poll.return_value=None
        sockets=[]
        def spawn(argv, **kwargs):
            path=argv[argv.index('-S')+1];server=socket.socket(socket.AF_UNIX);server.bind(path);sockets.append(server)
            self.assertIn('PreferredAuthentications=password,keyboard-interactive',argv)
            self.assertIn('StrictHostKeyChecking=ask',argv)
            self.assertNotIn('BatchMode=yes',argv)
            self.assertNotIn(ssh.HOST_ENV,kwargs['env'])
            return master
        fd=os.open('/dev/null',os.O_RDWR)
        original=os.open
        try:
            with patch.object(ssh.os,'open',wraps=original) as op, patch.object(ssh.os,'isatty',return_value=True), \
                    patch.object(ssh.os,'tcgetpgrp',return_value=os.getpgrp()), patch.object(ssh.subprocess,'Popen',side_effect=spawn):
                op.side_effect=lambda path,*args,**kw: os.dup(fd) if path=='/dev/tty' else original(path,*args,**kw)
                with self.assertRaisesRegex(RuntimeError,'fixture failure'):
                    with ssh.password_session('user@host'):
                        self.assertEqual(os.environ[ssh.HOST_ENV],'user@host')
                        p=Path(os.environ[ssh.SOCKET_ENV]);self.assertTrue(p.exists())
                        raise RuntimeError('fixture failure')
                self.assertFalse(p.parent.exists());master.terminate.assert_called_once();master.wait.assert_called_once()
                self.assertNotIn(ssh.SOCKET_ENV,os.environ)
        finally:
            os.close(fd)
            for srv in sockets:srv.close()

    def test_forwarded_offline_plan_does_not_open_session(self):
        plan=MagicMock();plan.public.return_value={}
        with patch.object(application,'password_session') as auth, patch.object(application,'secret_values') as redactor, patch('builtins.print'):
            redactor.return_value.data.return_value={}
            self.assertEqual(application.finish_plan(plan,display=True,password_host='user@host'),0)
            auth.assert_not_called()

    def test_literal_password_is_removed_before_dispatch(self):
        secret = 'synthetic-password !'
        clean,host,selected,value=ssh.command_options(['deploy','--host','user@host','--passwd',secret])
        self.assertEqual((clean,host,selected,value),(['deploy','--host','user@host'],'user@host',True,secret))
        with self.assertRaises(DevtoolError):
            ssh.command_options(['deploy','--host','user@host','--passwd',secret,'--ssh-auth','key'])
        with patch.object(firmware,'main',return_value=0) as dispatch:
            self.assertEqual(application.main(['deploy','--adapter-sha256','a'*64,'--host','user@host','--passwd',secret]),0)
            self.assertNotIn(secret,dispatch.call_args.args[1])
            self.assertEqual(dispatch.call_args.kwargs['password'],secret)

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
        for thread in futures:thread.join(5)
        for server in servers:server.close()

    def test_private_password_file(self):
        with tempfile.TemporaryDirectory() as directory:
            f=Path(directory)/'password';f.write_text('fixture-secret\n');f.chmod(0o600)
            clean,host,chosen,pw=ssh.command_options(['deploy','--host','user@host','--passwd-file',str(f)])
            self.assertEqual((clean,host,chosen,pw),(['deploy','--host','user@host'],'user@host',True,'fixture-secret'))
            f.chmod(0o644)
            with self.assertRaisesRegex(DevtoolError,'owned only'):
                ssh.read_password_file(f)
            f.chmod(0o400);link=f.with_name('link');link.symlink_to(f)
            with self.assertRaises(DevtoolError):ssh.read_password_file(link)
            with self.assertRaises(DevtoolError):ssh.command_options(['deploy','--host','user@host','--passwd-file',str(f),'--passwd','x'])
            f.chmod(0o600);f.write_text('line1\nline2\n')
            with self.assertRaises(DevtoolError):ssh.command_options(['deploy','--host','user@host','--passwd-file',str(f)])
