"""Start the local service. Serializing startup also protects partial first installs."""
import fcntl
from ipaddress import ip_address
import json
import os
from pathlib import Path
import subprocess
import time

from build_image import build
from local_setup import setup
from speech_model import ensure_speech_model

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose"]


def output(args):
    return subprocess.check_output(args, text=True).strip()


def ensure_models(worker):
    if worker["VISION_BASE_URL"].rstrip("/") != "http://ollama:11434/v1":
        return
    subprocess.run(COMPOSE + ["--profile", "local-model", "up", "--no-build", "-d", "ollama"], check=True)
    ollama = COMPOSE + ["exec", "-T", "ollama", "ollama"]
    for _ in range(60):
        if subprocess.run(ollama + ["list"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            break
        time.sleep(1)
    else:
        raise SystemExit("Ollama 启动超时。请查看 docker compose logs ollama 后重试。")
    for model in dict.fromkeys((worker["VISION_MODEL"], worker.get("REVIEW_MODEL") or worker["VISION_MODEL"])):
        if subprocess.run(ollama + ["show", model], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            subprocess.run(ollama + ["pull", model], check=True)


def start():
    os.chdir(ROOT)
    subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, check=True)
    config = json.loads(output(COMPOSE + ["config", "--format", "json"]))
    for key in ("users", "memberships"):
        if not Path(config["secrets"][key]["file"]).is_file():
            raise SystemExit(f"账号配置文件缺失：{key}")
    gateway = config["services"]["gateway"]
    port = gateway["ports"][0]
    if Path(config["secrets"]["users"]["file"]).resolve() == ROOT / "deploy/local/users.htpasswd":
        if not ip_address(port.get("host_ip") or "0.0.0.0").is_loopback:
            raise SystemExit("固定试用账号仅允许回环监听。对外部署请配置独立账号文件。")
    if not (ROOT / "secrets").exists():
        volume = config["volumes"]["pg-data"]["name"]
        if volume in output(["docker", "volume", "ls", "--format", "{{.Name}}"]).splitlines():
            raise SystemExit("已有数据库卷，但此目录缺少配套 secrets。请在原工作目录启动，或恢复相应 secrets。")
    setup(ROOT)
    ensure_speech_model(ROOT)
    build()
    ensure_models(config["services"]["worker"]["environment"])
    subprocess.run(COMPOSE + ["up", "--no-build", "-d", "--wait"], check=True)
    print("巡查服务已就绪，网关地址 " + output(COMPOSE + ["port", "gateway", "8443"]), flush=True)


if __name__ == "__main__":
    state = ROOT / "runtime"
    state.mkdir(mode=0o700, exist_ok=True)
    with (state / "start.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        start()
