import base64
import logging
from . import evidence
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import store
from .vision import ModelError, analyze

LOG = logging.getLogger("worker")

def validate():
    url=urlsplit(os.environ.get("VISION_BASE_URL",""))
    local=os.getenv("LOCAL_INFERENCE")=="1" and url.scheme=="http" and url.hostname=="ollama"
    if (url.scheme!="https" and not local) or not url.hostname or url.username or url.password or url.query or url.fragment or not os.getenv("VISION_MODEL"):
        raise SystemExit("需要 HTTPS 模型端点和 VISION_MODEL。")
    if os.getenv("VISION_API_KEY_FILE"):
        os.environ["VISION_API_KEY"]=Path(os.environ["VISION_API_KEY_FILE"]).read_text().strip()

def execute(key,token):
    with store.database() as db:
        row=db.execute("SELECT digest,upload_context FROM jobs WHERE id=%s AND lease=%s AND state='running'",(key,token)).fetchone()
    if not row: return
    try:
        result=analyze("data:image/jpeg;base64,"+base64.b64encode(evidence.read(row["digest"])).decode(),context=row["upload_context"])
    except ModelError as e:
        LOG.warning("model failure job=%s retryable=%s",key,e.retryable)
        store.finish(key,token,retry=e.retryable)
        return
    result.update(model=os.environ["VISION_MODEL"],review_model=os.getenv("REVIEW_MODEL") or os.environ["VISION_MODEL"])
    store.finish(key,token,result)

def main():
    logging.basicConfig(level=logging.INFO)
    validate()
    if len(sys.argv)==3:
        execute(*sys.argv[1:])
        return
    stopping=False
    def stop(*_):
        nonlocal stopping
        stopping=True
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    while not stopping:
        Path("/tmp/heartbeat").touch()
        lease=store.claim()
        if not lease:
            time.sleep(1)
            continue
        try:
            subprocess.run([sys.executable,"-m","app.worker",*lease],check=True,timeout=store.JOB_TIMEOUT)
        except (subprocess.TimeoutExpired,subprocess.CalledProcessError):
            LOG.warning("worker execution interrupted job=%s",lease[0])
            store.finish(*lease,retry=True)

if __name__=="__main__":
    main()
