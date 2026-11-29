"""Size/age triggers and durable, per-project batch receipts on the training host."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
from collections import defaultdict
import random
from pathlib import Path
import time

COUNT_TRIGGER = 200
MIN_GAP_DAYS = 7
AGE_MINIMUM = 50
MAX_AGE_DAYS = 28
MAX_NEW = 600
DAY = 86400


def project_dir(root,site):
    return root/hashlib.sha256(site.encode()).hexdigest()


def eligibility(rows,consumed,last_run=None,now=None):
    now=time.time() if now is None else now
    fresh=[r for r in rows if r["split"]=="train" and r["corrections"] and r["digest"] not in consumed]
    fresh.sort(key=lambda r:(r.get("first_badcase_at") or now,r["digest"]))
    dates=[r["first_badcase_at"] for r in fresh if r.get("first_badcase_at") is not None]
    oldest=min(dates,default=None)
    anchor=last_run if last_run is not None else oldest
    reason=None
    if anchor is not None and now-anchor>=MIN_GAP_DAYS*DAY:
        if len(fresh)>=COUNT_TRIGGER:
            reason="常规批次"
        elif len(fresh)>=AGE_MINIMUM and oldest is not None and now-oldest>=MAX_AGE_DAYS*DAY:
            reason="低流量批次"
    return {"ready":reason is not None,"reason":reason,"new_count":len(fresh),"oldest":oldest,
            "last_run":last_run,"new_badcases":[r["digest"] for r in fresh[:MAX_NEW]]}


def receipts(folder):
    consumed=set()
    last_run=None
    for path in folder.glob("batches/*/training.json"):
        batch=json.loads(path.read_text())["batch"]
        consumed.update(batch["new_badcases"])
        completed=batch["completed_at"]
        last_run=completed if last_run is None else max(last_run,completed)
    return consumed,last_run


def status(folder,rows):
    consumed,last_run=receipts(folder)
    return eligibility(rows,consumed,last_run)


def balanced(rows,limit,rng):
    # Represent no-hazard photos and different hazard-code combinations.
    groups=defaultdict(list)
    for row in rows:
        groups[tuple(sorted({i["code"] for i in row["items"]}))].append(row)
    buckets=list(groups.values())
    rng.shuffle(buckets)
    for bucket in buckets:
        rng.shuffle(bucket)
    result=[]
    while buckets and len(result)<limit:
        result.extend(bucket.pop() for bucket in buckets[:limit-len(result)])
        buckets=[bucket for bucket in buckets if bucket]
    return result


def training_rows(rows,batch,consumed,seed):
    new=set(batch["new_badcases"])
    recent=[r for r in rows if r["split"]=="train" and r["digest"] in new]
    replay=[r for r in rows if r["split"]=="train" and r["digest"] in consumed]
    controls=[r for r in rows if r["split"]=="train" and not r["corrections"] and r["digest"] not in consumed]
    limit=len(recent)
    rng=random.Random(seed)
    old=balanced(replay,min(len(replay),max(limit//2,limit-len(controls))),rng)
    return recent+old+balanced(controls,limit-len(old),rng)


@contextmanager
def training_lock(folder):
    folder.mkdir(parents=True,mode=0o700,exist_ok=True)
    with (folder/"trainer.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def main():
    import argparse
    from zipfile import ZipFile
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset",required=True,type=Path)
    parser.add_argument("--state-dir",type=Path,required=True)
    parser.add_argument("--check",action="store_true",help="未达阈值时返回 3")
    args=parser.parse_args()
    with ZipFile(args.dataset) as z:
        meta=json.loads(z.read("dataset.json"))
        rows=[json.loads(line) for line in z.read("labels.jsonl").splitlines()]
    result=status(project_dir(args.state_dir,meta["site"]),rows)
    result["snapshot_counts"]=meta["counts"]
    print(json.dumps({k:v for k,v in result.items() if k!="new_badcases"},ensure_ascii=False))
    if args.check and not result["ready"]:
        raise SystemExit(3)


if __name__=="__main__":main()
