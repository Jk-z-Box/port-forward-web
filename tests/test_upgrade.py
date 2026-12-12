import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import deploy

class Upgrade(unittest.TestCase):
    def test_upgrade_from_custom_131_preserves_config_env_and_identity(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td).resolve()
            app, etc, units = [base/n for n in ("my-app","my-etc","units")]
            for p in (app,etc,units): p.mkdir()
            unit=units/(deploy.ENGINE+".service")
            unit.write_text(f"[Service]\nWorkingDirectory={app}\nEnvironmentFile={etc}/service.env\n")
            cfg=etc/"old-custom.json"
            cfg.write_text(json.dumps({"groups":[{"id":"old","name":"KR","target_host":"192.0.2.1"}],
                "rules":[dict(id="old-ssh",name="SSH",group_id="old",listen_host="::",listen_port=1008,
                    target_host="192.0.2.1",target_port=22,protocol="tcp",enabled=True)],"unknown":"preserve me"})+"\n")
            env=etc/"service.env"
            env.write_text(f"# original\nWEB_HOST=10.12.34.56\nWEB_PORT=4567\nCONFIG_FILE={cfg}\nSERVICE_USER=legacy\nSERVICE_GROUP=legacygroup\nEXTRA=keep\n")
            old=(cfg.read_bytes(),env.read_bytes())
            sibling=app/"unrelated.data"
            sibling.write_text("untouched")
            args=Namespace(install_dir=None,config_dir=None,user=None,group=None,port=None,host=None,no_start=False)
            with patch.object(deploy,"UNITDIR",units),patch.object(deploy,"MENU",base/"menu"),patch.object(deploy,"ctl"),patch.object(deploy,"ready"),patch.object(deploy.os,"chown"),patch.object(deploy.pwd,"getpwnam",return_value=SimpleNamespace(pw_uid=1000)),patch.object(deploy.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=1000)):
                deploy.install(args)
                password=(etc/"web.password").read_bytes()
                deploy.install(args)
                self.assertEqual(old,(cfg.read_bytes(),env.read_bytes()))
                self.assertIn("User=legacy\nGroup=legacygroup",unit.read_text())
                self.assertEqual(password,(etc/"web.password").read_bytes())
                self.assertEqual(deploy.locations(unit),(app,etc))
                args.port=6789
                deploy.install(args)
                self.assertEqual(env.read_bytes(),old[1].replace(b"4567",b"6789"))
                deploy.uninstall(app,etc,False)
                self.assertEqual(sibling.read_text(),"untouched")
                self.assertEqual(cfg.read_bytes(),old[0])
                self.assertTrue(env.exists())

    def test_bad_web_change_rolls_back_without_engine_restart(self):
        with tempfile.TemporaryDirectory() as td:
            etc=Path(td)
            p=etc/"service.env"
            p.write_text("# preserve\nWEB_PORT=9080\n")
            restart=Mock(side_effect=[RuntimeError("address in use"),None])
            with patch.object(deploy.os,"chown"), self.assertRaises(RuntimeError):
                deploy.menu_change(etc,{"WEB_PORT":8080},restart)
            self.assertEqual(p.read_text(),"# preserve\nWEB_PORT=9080\n")
            self.assertEqual([x.args[0] for x in restart.call_args_list],[deploy.WEB]*2)

    def test_unowned_uninstall_refused(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                deploy.uninstall(Path(td),Path(td),True)
