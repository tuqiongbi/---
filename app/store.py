import json
import os
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from .db import database, init
from . import evidence
from .knowledge import RULES, SCENES, grade, summary

site = ContextVar("inspection_site")

class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)

def event(db, job, name, actor, details=None):
    db.execute("INSERT INTO audit(job,event,actor,at,details) VALUES(%s,%s,%s,%s,%s)",
               (job,name,actor,int(time.time()),json.dumps(details, ensure_ascii=False)))

def stage_photo(db,digest,raw):
    # Both uploads and corrections respect the same database staging ceiling.
    db.execute("SELECT pg_advisory_xact_lock(719333)")
    if not db.execute("SELECT 1 FROM evidence WHERE digest=%s",(digest,)).fetchone():
        pending=db.execute("SELECT count(*) AS n FROM evidence WHERE staged IS NOT NULL").fetchone()["n"]
        if pending>=int(os.getenv("STAGING_LIMIT","500")):
            raise Problem(503,"照片归档积压，请稍后提交。")
        evidence.stage(db,digest,raw)

def enqueue(actor, idem, photo):
    digest,raw = evidence.content(photo)
    with database(True) as db:
        # Bound global admissions; no model or object storage I/O under this short lock.
        db.execute("SELECT pg_advisory_xact_lock(719332)")
        previous = db.execute("SELECT id,digest FROM jobs WHERE site=%s AND actor=%s AND idem=%s",(site.get(),actor,idem)).fetchone()
        if previous:
            if previous["digest"] != digest:
                raise Problem(409,"同一提交编号已用于其他照片。")
            return previous["id"]
        count = db.execute("SELECT count(*) AS n FROM jobs WHERE actor=%s AND created>extract(epoch from now())-3600",(actor,)).fetchone()["n"]
        if count >= int(os.getenv("HOURLY_UPLOAD_LIMIT","30")):
            raise Problem(429,"本小时上传次数已达上限。")
        if db.execute("SELECT count(*) AS n FROM jobs WHERE state IN ('queued','running')").fetchone()["n"] >= int(os.getenv("QUEUE_LIMIT","100")):
            raise Problem(503,"识别队列已满，请稍后提交。")
        key = uuid.uuid4().hex
        stage_photo(db,digest,raw)
        db.execute("""INSERT INTO jobs(id,site,actor,idem,digest,state)
                      VALUES(%s,%s,%s,%s,%s,'queued')""",(key,site.get(),actor,idem,digest))
        event(db,key,"submitted",actor)
        return key

MAX_ATTEMPTS = 3
JOB_TIMEOUT = int(os.getenv("JOB_TIMEOUT","360"))

def claim():
    with database(True) as db:
        row = db.execute("""SELECT id,attempts FROM jobs WHERE state IN ('queued','running')
                            AND available<=extract(epoch from now()) ORDER BY seq LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
        if not row:
            return None
        key = row["id"]
        if row["attempts"] >= MAX_ATTEMPTS:
            db.execute("UPDATE jobs SET state='failed',lease=NULL WHERE id=%s",(key,))
            event(db,key,"failed","worker")
            return None
        token = uuid.uuid4().hex
        db.execute("""UPDATE jobs SET state='running',lease=%s,attempts=attempts+1,available=extract(epoch from now())::bigint+%s
                      WHERE id=%s""",(token,JOB_TIMEOUT+30,key))
        event(db,key,"claimed","worker",{"attempt":row["attempts"]+1})
        return key, token

def finish(key, token, report=None, retry=False):
    with database(True) as db:
        row=db.execute("SELECT attempts FROM jobs WHERE id=%s AND state='running' AND lease=%s FOR UPDATE",(key,token)).fetchone()
        if not row:
            return False
        if report is None:
            state = "queued" if retry and row["attempts"]<MAX_ATTEMPTS else "failed"
        else:
            state = "done"
            report.update(summary(report["items"]),status="待确认")
        db.execute("UPDATE jobs SET state=%s,available=%s,lease=NULL,report=%s WHERE id=%s",
                   (state,int(time.time())+15*row["attempts"],json.dumps(report,ensure_ascii=False) if report is not None else None,key))
        event(db,key,state,"worker")
        return True

def lookup(db,key,actor,officer,fields,lock=False):
    row=db.execute("SELECT "+fields+" FROM jobs WHERE id=%s AND site=%s AND (actor=%s OR %s)"+(" FOR UPDATE" if lock else ""),(key,site.get(),actor,officer)).fetchone()
    if not row:
        raise Problem(404,"未找到记录。")
    return row

def review_status(report):
    status = report.get("status")
    if status == "未发现隐患" and not report.get("confirmed_by"):
        return "待确认"
    return status


def detail(key,actor,officer):
    with database() as db:
        row=lookup(db,key,actor,officer,"id,actor,created,state,report")
        view=dict(id=key,actor=row["actor"],state=row["state"],
                  created=datetime.fromtimestamp(row["created"],timezone.utc).isoformat())
        report=dict(row["report"] or {})
        if not report:
            return view
        report["status"]=review_status(report)
        if not officer:
            if report["status"]=="待确认":
                return dict(view,status="待确认")
            published=("status","items","hours","owner","issued","deadline","confirmed_by","revision",
                       "rectification_note","verification_note","instruction")
            return dict(view,**{field:report[field] for field in published if field in report})
        trail=db.execute("SELECT event,actor,at,details FROM audit WHERE job=%s AND event IN ('confirmed','rectified','verified','returned') ORDER BY seq",(key,))
        return {**report,**view,"audit":[dict(r) for r in trail]}


def listing(actor,officer,before):
    with database() as db:
        rows=db.execute("""SELECT seq,id,state,created,CASE
            WHEN report->>'status'='未发现隐患' AND report->>'confirmed_by' IS NULL THEN '待确认'
            ELSE report->>'status' END AS status
            FROM jobs WHERE seq<%s AND site=%s AND (actor=%s OR %s) ORDER BY seq DESC LIMIT 51""",(before,site.get(),actor,officer)).fetchall()
    return dict(rows=[dict(r) for r in rows[:50]],next=rows[49]["seq"] if len(rows)>50 else None)

def pending_rectifications(actor):
    with database() as db:
        return db.execute("""SELECT count(*) AS pending, max(seq) AS newest
            FROM jobs WHERE site=%s AND actor=%s AND report->>'issued' IS NOT NULL
            AND report->>'status'='待整改'""",(site.get(),actor)).fetchone()


def rectifications(actor,before):
    with database() as db:
        rows=db.execute("""SELECT seq,id,state,created,report->>'status' AS status,
            report->>'deadline' AS deadline, report->>'instruction' AS instruction
            FROM jobs WHERE site=%s AND actor=%s AND seq<%s AND report->>'issued' IS NOT NULL
            AND report->>'status' IN ('待整改','待复核','已闭环')
            ORDER BY seq DESC LIMIT 51""",(site.get(),actor,before)).fetchall()
    return dict(rows=rows[:50],next=rows[49]["seq"] if len(rows)>50 else None)


def confirm(key, actor, decisions, additions=(), instruction=None):
    with database(True) as db:
        row=lookup(db,key,actor,True,"report",lock=True)
        order=dict(row["report"] or {})
        if review_status(order)!="待确认":
            raise Problem(409,"记录已变更，请重新打开。")
        if not isinstance(decisions,list) or len(decisions)!=len(order["items"]):
            raise Problem(400,"请逐项确认。")
        accepted=[]
        for item,d in zip(order["items"],decisions):
            if not isinstance(d,dict) or d.get("result") not in ("保留","排除"):
                raise Problem(400,"请完成逐项确认。")
            scenes=d.get("scenes")
            if not isinstance(scenes,list) or len(scenes)>len(SCENES) or any(s not in SCENES for s in scenes):
                raise Problem(400,"场景无效。")
            if d["result"]=="保留":
                accepted.append(grade(dict(item,scenes=scenes,uncertain=False)))
        if not isinstance(additions,(list,tuple)) or len(additions)+len(accepted)>32:
            raise Problem(400,"最多保留 32 条隐患。")
        for item in additions:
            if not isinstance(item,dict) or not isinstance(item.get("code"),str) or item["code"] not in RULES:
                raise Problem(400,"请选择补录隐患的类型。")
            if not all(isinstance(item.get(k),str) and 0<len(item[k].strip())<=512 for k in ("position","evidence")):
                raise Problem(400,"补录须填写位置和可见证据，各不超过 512 字。")
            scenes=item.get("scenes",[])
            if not isinstance(scenes,list) or len(scenes)>len(SCENES) or any(x not in SCENES for x in scenes):
                raise Problem(400,"补录场景无效。")
            accepted.append(grade(dict(code=item["code"],position=item["position"].strip(),
                                       evidence=item["evidence"].strip(),scenes=scenes,uncertain=False,origin="人工补录")))
        if instruction is not None and (not isinstance(instruction,str) or len(instruction)>1000):
            raise Problem(400,"整改意见应为 1000 字以内的文字。")
        if accepted:
            if instruction is not None and not instruction.strip():
                raise Problem(400,"请填写下发的整改意见。")
            order["instruction"]=(instruction.strip() if instruction is not None else
                                  "；".join(dict.fromkeys(item["action"] for item in accepted)))
        now=datetime.now(timezone.utc)
        order.update(original_items=order["items"],decisions=decisions,items=accepted,
                     confirmed_by=actor,status="待整改" if accepted else "未发现隐患")
        for field in ("hours","owner"):
            order.pop(field,None)
        order.update(summary(accepted))
        if accepted:
            order.update(issued=now.isoformat(),deadline=(now+timedelta(hours=order["hours"])).isoformat())
        db.execute("UPDATE jobs SET report=%s WHERE id=%s",(json.dumps(order,ensure_ascii=False),key))
        event(db,key,"confirmed",actor,dict(decisions=decisions,additions=list(additions),note=order.get("instruction")))
    return {"id":key}

def rectify(key, actor, officer, previous_revision, note, photo):
    digest,raw=evidence.content(photo)
    with database(True) as db:
        row=lookup(db,key,actor,officer,"report",lock=True)
        order=dict(row["report"] or {})
        if order.get("status")!="待整改" or order.get("revision",0)!=previous_revision:
            raise Problem(409,"仅待整改工单可提交整改记录。")
        revision=order.get("revision",0)+1
        stage_photo(db,digest,raw)
        db.execute("INSERT INTO rectifications VALUES(%s,%s,%s)",(key,revision,digest))
        order.pop("verification_note",None)
        order.update(revision=revision,status="待复核",rectification_note=note)
        db.execute("UPDATE jobs SET report=%s WHERE id=%s",(json.dumps(order,ensure_ascii=False),key))
        event(db,key,"rectified",actor,dict(note=note,revision=revision))
    return {"id":key}

def verify(key,actor,revision,approved,note):
    with database(True) as db:
        row=lookup(db,key,actor,True,"report",lock=True)
        order=dict(row["report"] or {})
        if order.get("status")!="待复核" or revision!=order.get("revision"):
            raise Problem(409,"复核版本已变更。")
        order.update(status="已闭环" if approved else "待整改",verification_note=note)
        db.execute("UPDATE jobs SET report=%s WHERE id=%s",(json.dumps(order,ensure_ascii=False),key))
        event(db,key,"verified" if approved else "returned",actor,dict(note=note,revision=revision))
    return {"id":key}
