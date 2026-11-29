"""Verify and atomically install the Mandarin ASR model. Called under the startup lock."""
import hashlib
from pathlib import Path
import tempfile
import urllib.request
from zipfile import ZipFile

NAME="vosk-model-small-cn-0.22"
URL="https://alphacephei.com/vosk/models/"+NAME+".zip"
SHA256="3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba"


def ensure_speech_model(root):
    cache=root/"runtime"/"speech"
    cache.mkdir(parents=True,exist_ok=True)
    dest=cache/NAME
    marker=dest/".archive-sha256"
    required=("am/final.mdl","graph/Gr.fst","graph/HCLr.fst","conf/mfcc.conf","ivector/final.ie")
    if (marker.is_file() and marker.read_text().strip()==SHA256
            and all((dest/name).is_file() for name in required)):
        return
    with tempfile.TemporaryDirectory(prefix="install-",dir=cache) as stage:
        stage=Path(stage)
        archive=stage/"model.zip"
        print("正在准备中文语音模型…",flush=True)
        h=hashlib.sha256()
        with urllib.request.urlopen(URL,timeout=90) as response, archive.open("wb") as out:
            total=0
            while chunk:=response.read(1024*1024):
                total+=len(chunk)
                if total>55_000_000: raise ValueError("语音模型下载超过上限。")
                h.update(chunk)
                out.write(chunk)
        if h.hexdigest()!=SHA256: raise ValueError("语音模型校验失败，请重试。")
        with ZipFile(archive) as bundle:
            bundle.extractall(stage)
        extracted=stage/NAME
        if not all((extracted/name).is_file() for name in required):
            raise ValueError("语音模型文件不完整。")
        (extracted/".archive-sha256").write_text(SHA256+"\n")
        # Non-root ASR containers mount only these public model weights.
        for path in [extracted,*extracted.rglob("*")]:
            path.chmod(0o755 if path.is_dir() else 0o644)
        if dest.exists(): dest.rename(stage/"previous")
        try:
            extracted.rename(dest)
        except OSError:
            if (stage/"previous").exists(): (stage/"previous").rename(dest)
            raise
