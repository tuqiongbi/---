"""Provision the TLS certificate and internal service secrets atomically."""
import secrets
import json
import subprocess
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

def setup(root=ROOT):
    dest=root/"secrets"
    if dest.exists():
        required={"fullchain.pem","privkey.pem","model_key","db_admin","db_password","gateway_key",
                  "s3_access","s3_secret","s3_admin","s3_admin_password","objects-auth.json"}
        if not required.issubset(p.name for p in dest.iterdir()):
            raise SystemExit("secrets 已存在但配置不完整，请补全现有文件。")
        return
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        directory=Path(tmp)/"secrets"
        directory.mkdir(mode=0o700)
        for name in ("db_admin","db_password","gateway_key","s3_secret","s3_admin_password"):
            (directory/name).write_text(secrets.token_hex(32))
        for name in ("s3_admin","s3_access"):
            (directory/name).write_text(secrets.token_hex(8))
        identities=[]
        for user,key,password,actions in (
            ("bootstrap","s3_admin","s3_admin_password",["Admin","Read","List","Write"]),
            ("inspection","s3_access","s3_secret",["Read:inspection-evidence","Write:inspection-evidence"])):
            identities.append(dict(name=user,credentials=[dict(accessKey=(directory/key).read_text(),
                secretKey=(directory/password).read_text())],actions=actions))
        (directory/"objects-auth.json").write_text(json.dumps(dict(identities=identities)))
        (directory/"model_key").write_text("")
        config=Path(tmp)/"tls.conf"
        config.write_text("[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n[dn]\nCN=localhost\n[ext]\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n")
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","90",
                        "-config",str(config),"-keyout",str(directory/"privkey.pem"),"-out",str(directory/"fullchain.pem")],
                       check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for p in directory.iterdir(): p.chmod(0o644 if p.name == "model_key" else 0o444)
        directory.rename(dest)
if __name__=="__main__": setup()
