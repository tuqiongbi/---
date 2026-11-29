"""Offline checks by default. --vision additionally sends images to the configured endpoint."""
import argparse
import base64
import csv
import hashlib
import os
import json
import re
import statistics
import sys
import time
from urllib.error import HTTPError

from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.knowledge import ROOT, RULES, answer, grade, summary
from app.images import clean_photo
from app.vision import Client, ModelError, analyze

def normalize(s):
    return re.sub(r"\s","",s)
def ratio(n,d):
    return round(n/d,4) if d else None
def metrics(records):
    per={}
    for code in RULES:
        tp=sum(code in r["expected"] and code in r["predicted"] for r in records)
        total=sum(code in r["expected"] for r in records)
        predicted=sum(code in r["predicted"] for r in records)
        per[code]=dict(support=total,precision=ratio(tp,predicted),recall=ratio(tp,total))
    completed=[r for r in records if not r.get("error")]
    negative=[r for r in completed if not r["expected"]]
    negative_total=sum(not r["expected"] for r in records)
    matched=sum(len(r["expected"].keys() & r["predicted"].keys()) for r in records)
    correct=sum(all(l==r["expected"][c] for l in levels) for r in records for c,levels in r["predicted"].items() if c in r["expected"])
    return dict(per_type=per,photo_exact_match=ratio(sum(r["expected"].keys()==r["predicted"].keys() for r in completed),len(records)),
                grade_accuracy_matched=ratio(correct,matched),negative_false_positive_rate=ratio(sum(bool(r["predicted"]) for r in negative),len(negative)),
                negative_count=negative_total,negative_completed=len(negative),failed_count=len(records)-len(completed),mean_seconds=statistics.mean(r["seconds"] for r in records),
                mean_calls=statistics.mean(r["calls"] for r in records),pending_items=sum(r["pending"] for r in records))

def evaluate_stage(photo, review, initial=None):
    client=Client()
    started=time.monotonic()
    try:
        return analyze(photo,review,client=client,initial=initial)
    except ModelError as error:
        cause=error.__cause__
        code=cause.code if isinstance(cause,HTTPError) else None
        if code in (401,403,404) or client.calls==0:
            raise
        message=str(error)+(f" HTTP {code}" if code and str(code) not in str(error) else "")
        print(f"  {'审核' if review else '识别'}未完成：{message}",flush=True)
        return dict(items=[],history=[],calls=client.calls,seconds=round(time.monotonic()-started,2),error=message)

def evaluation_record(path,expected,out):
    predicted={}
    for item in out["items"]:
        if not item["uncertain"]:
            predicted.setdefault(item["code"],[]).append(item["level"])
    return dict(file=path.name,expected=expected,predicted=predicted,
                pending=sum(i["uncertain"] for i in out["items"]),**out)

def save_checkpoint(path,fingerprint,modes):
    temporary=path.with_suffix(".tmp")
    temporary.write_text(json.dumps(dict(fingerprint=fingerprint,modes=modes),ensure_ascii=False))
    temporary.replace(path)

def run(args):
    materials=ROOT/"题目材料"
    rows=list(csv.DictReader((materials/"测试图片/开发集标注.csv").read_text(encoding="utf-8-sig").splitlines()))
    qa=[]
    for line in (materials/"评测/知识库问答开发集.jsonl").read_text().splitlines():
        q=json.loads(line)
        out=answer(q["question"])
        missing=[k for k in q["key_points"] if normalize(k) not in normalize(out["answer"])]
        qa.append(dict(id=q["id"],question=q["question"],missing=missing,**out))
    offline=[]
    cases=[]
    for row in rows:
        code=row["隐患编码"]
        item=grade(dict(code=code,scenes=row["场景"].split("；")))
        order=summary([item])
        hours=int(re.search(r"\d+",row["工单截止"])[0])
        item_hours=int(re.search(r"\d+",row["各条期限"])[0])*(24 if "日" in row["各条期限"] else 1)
        ok=(item["level"]==row["各条等级"] and item["hours"]==item_hours and order==dict(hours=hours,owner=row["工单责任人"]))
        offline.append(dict(file=row["图片"],ok=ok))
        cases.append((materials/"测试图片/开发集"/row["图片"],{code:row["各条等级"]}))
    report=dict(rule_pass=sum(r["ok"] for r in offline),rules=offline,qa_keypoint_pass=sum(not q["missing"] for q in qa),qa=qa,vision=None)
    if args.vision:
        if args.negatives:
            paths=sorted(p for p in args.negatives.iterdir() if p.suffix.lower() in (".jpg",".jpeg",".png"))
            if not paths: raise ValueError("合规照片目录为空。")
            cases.extend((p,{}) for p in paths)
        if os.getenv("VISION_API_KEY_FILE"):
            os.environ["VISION_API_KEY"]=Path(os.environ["VISION_API_KEY_FILE"]).read_text().strip()
        config={k:os.getenv(k,"") for k in ("VISION_BASE_URL","VISION_MODEL","REVIEW_MODEL","MODEL_CALL_TIMEOUT","VISION_MAX_SIDE","LOCAL_INFERENCE")}
        config["VISION_MAX_SIDE"]=config["VISION_MAX_SIDE"] or ("672" if config["LOCAL_INFERENCE"]=="1" else "0")
        fingerprint=hashlib.sha256(json.dumps(config,sort_keys=True).encode())
        for src in [ROOT/"app/vision.py",ROOT/"app/images.py",ROOT/"app/knowledge.py",Path(__file__),ROOT/"data/clauses.json",ROOT/"data/hazards.md"]:
            fingerprint.update(src.read_bytes())
        for path,expected in cases:
            fingerprint.update(path.name.encode());fingerprint.update(path.read_bytes())
            fingerprint.update(json.dumps(expected,sort_keys=True).encode())
        checkpoint=args.output.with_suffix(".checkpoint.json")
        checkpoint.parent.mkdir(parents=True,exist_ok=True)
        modes={"single":[],"review":[]}
        if checkpoint.exists():
            saved=json.loads(checkpoint.read_text())
            if saved["fingerprint"]==fingerprint.hexdigest(): modes=saved["modes"]
        report["models"]={k:v for k,v in config.items() if k in ("VISION_MODEL","REVIEW_MODEL","VISION_MAX_SIDE","LOCAL_INFERENCE")}
        for index,(path,expected) in enumerate(cases):
            if index<len(modes["review"]): continue
            print(f"{index+1}/{len(cases)} {path.name}",flush=True)
            photo=clean_photo("data:,"+base64.b64encode(path.read_bytes()).decode())
            if index==len(modes["single"]):
                first=evaluate_stage(photo,False)
                modes["single"].append(evaluation_record(path,expected,first))
                save_checkpoint(checkpoint,fingerprint.hexdigest(),modes)
            single=modes["single"][index]
            if single.get("error"):
                reviewed=dict(items=[],history=[],calls=0,seconds=0,error="首轮失败，无法进行配对审核。")
            else:
                reviewed=evaluate_stage(photo,True,single["history"][0]["items"])
            reviewed["calls"]+=single["calls"]
            reviewed["seconds"]=round(reviewed["seconds"]+single["seconds"],2)
            modes["review"].append(evaluation_record(path,expected,reviewed))
            save_checkpoint(checkpoint,fingerprint.hexdigest(),modes)
        report["vision"]={k:dict(metrics=metrics(v),records=v) for k,v in modes.items()}
    return report

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--vision",action="store_true")
    parser.add_argument("--negatives",type=Path,help="人工核验合规照片的目录")
    parser.add_argument("--output",type=Path,default=ROOT/"results/offline.json")
    options=parser.parse_args()
    report=run(options)
    options.output.parent.mkdir(parents=True,exist_ok=True)
    options.output.write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(f"规则 {report['rule_pass']}/{len(report['rules'])}，问答要点 {report['qa_keypoint_pass']}/{len(report['qa'])}。结果：{options.output}")
