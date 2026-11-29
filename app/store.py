import json
import os
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from .db import database, init
from . import evidence
from .feedback import correction_types
from .knowledge import RULES, SCENES, grade, summary

site = ContextVar("inspection_site")

class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)

def event(db, job, name, actor, details=None):
    db.execute("INSERT INTO audit(job,event,actor,at,details) VALUES(%s,%s,%s,%s,%s)",
               (job,name,actor,int(time.time()),json.dumps(details, ensure_ascii=False)))

def update_inboxes(db,key,*,officer=None,inspector=None):
    # One transaction with the workflow change. All writers take the shared
    # officer clock before the private inspector clock.
    row=db.execute("""UPDATE jobs SET todo_order=nextval(pg_get_serial_sequence('jobs','seq'))
                      WHERE id=%s RETURNING site,actor""",(key,)).fetchone()
    for recipient,arrival in (("",officer),(row["actor"],inspector)):
        if arrival is not None:
            db.execute("""INSERT INTO inbox_clock(site,recipient,version,arrivals) VALUES (%s,%s,1,%s)
                ON CONFLICT(site,recipient) DO UPDATE SET version=inbox_clock.version+1,
                arrivals=inbox_clock.arrivals+excluded.arrivals""",(row["site"],recipient,int(arrival)))


def stage_photo(db,digest,raw):
    # Both uploads and corrections respect the same database staging ceiling.
    db.execute("SELECT pg_advisory_xact_lock(719333)")
    if not db.execute("SELECT 1 FROM evidence WHERE digest=%s",(digest,)).fetchone():
        pending=db.execute("SELECT count(*) AS n FROM evidence WHERE staged IS NOT NULL").fetchone()["n"]
        if pending>=int(os.getenv("STAGING_LIMIT","500")):
            raise Problem(503,"照片归档积压，请稍后提交。")
        evidence.stage(db,digest,raw)

def upload_context(value):
    if value is None:
        return {}
    if not isinstance(value,dict) or set(value)-{"note","regions"}:
        raise Problem(400,"上报补充信息格式无效。")
    note=value.get("note","")
    regions=value.get("regions",[])
    if not isinstance(note,str) or len(note)>1000 or any((ord(c)<32 and c not in "\r\n\t") or 0xD800<=ord(c)<=0xDFFF for c in note):
        raise Problem(400,"现场说明限 1000 字。")
    if not isinstance(regions,list) or len(regions)>8:
        raise Problem(400,"每张照片最多圈定 8 处。")
    for box in regions:
        if (not isinstance(box,list) or len(box)!=4
                or any(type(n) is not int or not 0<=n<=1000 for n in box)
                or box[2]-box[0]<10 or box[3]-box[1]<10):
            raise Problem(400,"圈定范围无效，请重新圈定。")
    result={}
    if note.strip(): result["note"]=note.strip()
    if regions: result["regions"]=regions
    return result


def enqueue(actor, idem, photo, context=None):
    context=upload_context(context)
    digest,raw = evidence.content(photo)
    with database(True) as db:
        # Bound global admissions; no model or object storage I/O under this short lock.
        db.execute("SELECT pg_advisory_xact_lock(719332)")
        previous = db.execute("SELECT id,digest,upload_context FROM jobs WHERE site=%s AND actor=%s AND idem=%s",(site.get(),actor,idem)).fetchone()
        if previous:
            if previous["digest"] != digest or previous["upload_context"] != context:
                raise Problem(409,"此提交编号已用于内容不同的上报。")
            return previous["id"]
        count = db.execute("SELECT count(*) AS n FROM jobs WHERE actor=%s AND created>extract(epoch from now())-3600",(actor,)).fetchone()["n"]
        if count >= int(os.getenv("HOURLY_UPLOAD_LIMIT","30")):
            raise Problem(429,"本小时上传次数已达上限。")
        if db.execute("SELECT count(*) AS n FROM jobs WHERE state IN ('queued','running')").fetchone()["n"] >= int(os.getenv("QUEUE_LIMIT","100")):
            raise Problem(503,"识别队列已满，请稍后提交。")
        key = uuid.uuid4().hex
        stage_photo(db,digest,raw)
        db.execute("""INSERT INTO jobs(id,site,actor,idem,digest,state,upload_context)
                      VALUES(%s,%s,%s,%s,%s,'queued',%s)""",(key,site.get(),actor,idem,digest,json.dumps(context,ensure_ascii=False)))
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
        if report is not None and db.execute("SELECT 1 FROM officer_tasks WHERE id=%s",(key,)).fetchone():
            update_inboxes(db,key,officer=True)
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
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        row=lookup(db,key,actor,officer,"id,actor,created,state,upload_context,report,inspection_ai_outcome(report) AS inferred_outcome")
        view=dict(id=key,actor=row["actor"],state=row["state"],upload_context=row["upload_context"],
                  created=datetime.fromtimestamp(row["created"],timezone.utc).isoformat())
        report=dict(row["report"] or {})
        if not report:
            return view
        report["status"]=review_status(report)
        if not officer and report["status"]=="待确认":
            return dict(view,status="待确认")
        trail=db.execute("""SELECT event,actor,at,details FROM audit WHERE job=%s
            AND event IN ('confirmed','rectified','verified','returned') ORDER BY seq""",(key,)).fetchall()
        rounds={}
        for entry in trail:
            info=entry["details"] or {}
            revision=info.get("revision")
            if not revision or entry["event"]=="confirmed":
                continue
            step=rounds.setdefault(revision,{"revision":revision})
            side="submitted" if entry["event"]=="rectified" else "reviewed"
            step[side]={"actor":entry["actor"],"at":entry["at"],"note":info.get("note"),"event":entry["event"]}
        view["rounds"]=list(rounds.values())
        if not officer:
            published=("status","items","hours","owner","issued","deadline","confirmed_by","revision",
                       "rectification_note","verification_note","instruction")
            return dict(view,**{field:report[field] for field in published if field in report})
        if report["status"]=="待确认":
            report["ai_outcome"]=row["inferred_outcome"]
        return {**report,**view,"audit":trail}


def listing(actor,officer,before):
    with database() as db:
        rows=db.execute("""SELECT seq,id,state,created,CASE
            WHEN report->>'status'='未发现隐患' AND report->>'confirmed_by' IS NULL THEN '待确认'
            ELSE report->>'status' END AS status
            FROM jobs WHERE seq<%s AND site=%s AND (actor=%s OR %s) ORDER BY seq DESC LIMIT 51""",(before,site.get(),actor,officer)).fetchall()
    return dict(rows=[dict(r) for r in rows[:50]],next=rows[49]["seq"] if len(rows)>50 else None)

def inbox_summary(actor,officer=False):
    if officer:
        select="SELECT count(*) AS pending,max(position) AS newest FROM officer_tasks WHERE site=%s"
        params=(site.get(),)
    else:
        select="""SELECT count(*) AS pending,max(coalesce(todo_order,seq)) AS newest FROM jobs
            WHERE site=%s AND actor=%s AND report->>'issued' IS NOT NULL AND report->>'status'='待整改'"""
        params=(site.get(),actor)
    with database() as db:
        return db.execute("SELECT q.*, coalesce(c.version,0) AS version, coalesce(c.arrivals,0) AS arrivals "
            "FROM ("+select+") q LEFT JOIN inbox_clock c ON c.site=%s AND c.recipient=%s",
            (*params,site.get(),"" if officer else actor)).fetchone()


def pending_rectifications(actor):
    return inbox_summary(actor)


def inbox_rows(actor,before,*,officer=False,pending_only=False):
    if officer:
        select="""SELECT id,created,position,status,revision,reason FROM officer_tasks
                  WHERE site=%s AND position<%s ORDER BY position DESC LIMIT 51"""
        params=(site.get(),before)
    else:
        select="""SELECT seq,id,state,created,coalesce(todo_order,seq) AS position,report->>'status' AS status,
            report->>'deadline' AS deadline, report->>'instruction' AS instruction,
            report->>'verification_note' AS verification_note,report->>'revision' AS revision
            FROM jobs WHERE site=%s AND actor=%s AND coalesce(todo_order,seq)<%s AND report->>'issued' IS NOT NULL
            AND report->>'status' IN ('待整改','待复核','已闭环')"""
        if pending_only:
            select+=" AND report->>'status'='待整改'"
        select+=" ORDER BY position DESC LIMIT 51"
        params=(site.get(),actor,before)
    with database() as db:
        rows=db.execute(select,params).fetchall()
    return dict(rows=rows[:50],next=rows[49]["position"] if len(rows)>50 else None)


def rectifications(actor,before):
    return inbox_rows(actor,before)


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
        order["feedback_types"]=correction_types(order)
        for field in ("hours","owner"):
            order.pop(field,None)
        order.update(summary(accepted))
        if accepted:
            order.update(issued=now.isoformat(),deadline=(now+timedelta(hours=order["hours"])).isoformat())
        db.execute("UPDATE jobs SET report=%s WHERE id=%s",(json.dumps(order,ensure_ascii=False),key))
        update_inboxes(db,key,officer=False,inspector=True if accepted else None)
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
        update_inboxes(db,key,officer=True,inspector=False)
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
        update_inboxes(db,key,officer=False,inspector=not approved)
        event(db,key,"verified" if approved else "returned",actor,dict(note=note,revision=revision))
    return {"id":key}
