"""Private, project-scoped export of human-confirmed visual labels."""
import argparse
from collections import Counter
import hashlib
from itertools import groupby
import json
import os
import sys
from tempfile import TemporaryFile
from zipfile import ZipFile

from . import evidence
from .db import database
from .knowledge import RULES, SCENES

FORMAT = 1


def correction_types(report):
    reasons=set()
    if len(report["decisions"])!=len(report["original_items"]):
        raise ValueError("标注逐项决定不完整")
    for prior,decision in zip(report["original_items"],report["decisions"]):
        if decision["result"] not in ("保留","排除") or not isinstance(decision["scenes"],list):
            raise ValueError("无效的逐项决定")
        if decision["result"]=="排除":
            reasons.add("误报")
        elif set(prior.get("scenes",[]))!=set(decision["scenes"]):
            reasons.add("场景修正")
        if prior.get("uncertain"):
            reasons.add("人工消歧")
    if any(i.get("origin")=="人工补录" for i in report["items"]):
        reasons.add("漏检")
    if report.get("ai_outcome")=="需要人工介入":
        reasons.add("人工消歧")
    return sorted(reasons)


def target(items):
    # Strip policy grades, work-order instructions and actor identifiers.
    findings=[]
    for i in items:
        if i.get("code") not in RULES or not all(isinstance(i.get(k),str) and i[k].strip() for k in ("position","evidence")):
            raise ValueError("缺少有效的人工视觉标注")
        scenes=i["scenes"]
        if not isinstance(scenes,list) or any(s not in SCENES for s in scenes):
            raise ValueError("无效场景")
        findings.append(dict(code=i["code"],position=i["position"],evidence=i["evidence"],
                             scenes=sorted(set(scenes)),uncertain=False))
    return sorted(findings,key=lambda i:(i["code"],i["position"],i["evidence"],i["scenes"]))


def snapshot(site,manifest):
    counts=Counter()
    with database() as db, db.cursor(name="confirmed_feedback") as cursor:
        cursor.execute("""SELECT digest,report,
                      (SELECT at FROM audit WHERE job=jobs.id AND event='confirmed' ORDER BY seq LIMIT 1) AS confirmed_at
                      FROM jobs WHERE site=%s AND state='done'
                      AND report->>'confirmed_by' IS NOT NULL ORDER BY digest,seq""",(site,))
        for digest,group in groupby(cursor,key=lambda row:row["digest"]):
            label=None
            conflict=False
            example=None
            first_badcase_at=None
            categories=set()
            models=set()
            for row in group:
                r=row["report"]
                try:
                    checked=target(r["items"])
                    kinds=correction_types(r)
                except (KeyError,ValueError,TypeError):
                    counts["invalid_records"]+=1
                    continue
                if label is not None and checked!=label:
                    conflict=True
                label=checked
                if example is None or (kinds and not categories):
                    example={"model":r.get("model"),"review_model":r.get("review_model"),
                             "ai_items":[{k:i.get(k) for k in ("code","position","evidence","scenes","uncertain")}
                                         for i in r["original_items"]],
                             "decisions":[{"result":d["result"],"scenes":d["scenes"]} for d in r["decisions"]]}
                if kinds and row["confirmed_at"] is not None:
                    at=row["confirmed_at"]
                    first_badcase_at=at if first_badcase_at is None else min(first_badcase_at,at)
                categories.update(kinds)
                models.add((r.get("model") or "unknown",r.get("review_model") or r.get("model") or "unknown"))
            if conflict:
                counts["conflicting_photos"]+=1
                continue
            if label is None:
                continue
            # Stable across exports, review rounds and model versions.
            split="validation" if int(digest[:8],16)%5==0 else "train"
            record=dict(digest=digest,split=split,first_badcase_at=first_badcase_at,items=label,example=example,corrections=sorted(categories),models=sorted(models))
            manifest.write((json.dumps(record,ensure_ascii=False,sort_keys=True)+"\n").encode())
            counts[split]+=1
            counts["badcases"]+=bool(categories)
    return dict(counts)


def export(site,output,manifest_only=False):
    with TemporaryFile() as manifest:
        counts=snapshot(site,manifest)
        manifest.seek(0)
        manifest_hash=hashlib.sha256()
        with ZipFile(output,"w",allowZip64=True) as bundle:
            with bundle.open("labels.jsonl","w",force_zip64=True) as labels:
                for line in manifest:
                    labels.write(line)
                    manifest_hash.update(line)
            manifest.seek(0)
            for line in (() if manifest_only else manifest):
                digest=json.loads(line)["digest"]
                photo=evidence.read(digest)
                if hashlib.sha256(photo).hexdigest()!=digest:
                    raise ValueError("证据内容与登记摘要不一致")
                bundle.writestr("images/"+digest+".jpg",photo)
            meta=dict(format=FORMAT,site=site,manifest_only=manifest_only,counts=counts,manifest_sha256=manifest_hash.hexdigest())
            bundle.writestr("dataset.json",json.dumps(meta,ensure_ascii=False))
        return meta


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site",required=True)
    parser.add_argument("--manifest-only",action="store_true",help="仅检查批次资格，不读取照片")
    args=parser.parse_args()
    if os.isatty(sys.stdout.fileno()):
        parser.error("请使用 -T 并将标准输出重定向到私有 ZIP 文件。")
    print(json.dumps(export(args.site,sys.stdout.buffer,args.manifest_only),ensure_ascii=False),file=sys.stderr)
