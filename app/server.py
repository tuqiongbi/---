"""WSGI entry point. The private listener accepts authenticated traffic from nginx."""
import json
import logging
import os
import re
import hmac
import psycopg
from psycopg_pool import PoolTimeout
from botocore.exceptions import BotoCoreError, ClientError
from . import evidence
from .db import secret
import uuid
from http import HTTPStatus
from urllib.parse import parse_qs

from . import sessions, store, speech_client
from .images import clean_photo
from .knowledge import ROOT, RULES, SCENES, answer, passage_answer
from .store import Problem

LOG=logging.getLogger("gunicorn.error")
STATIC={"/login.js":("login.js","text/javascript"),"/account.js":("account.js","text/javascript"),"/app.js":("app.js","text/javascript"),"/style.css":("style.css","text/css")}
for name in ("capture.js","microphone.js","annotations.js"):
    STATIC["/"+name]=(name,"text/javascript")
KEY=r"([a-f0-9]{12}|[a-f0-9]{32})"

def payload(env,limit):
    if env.get("CONTENT_TYPE","").split(";")[0]!="application/json":
        raise Problem(415,"仅支持 JSON。")
    try:
        length=int(env.get("CONTENT_LENGTH",""))
    except ValueError:
        raise Problem(411,"缺少请求长度。")
    if not 0<length<=limit:
        raise Problem(413,"请求过大或为空。")
    try:
        raw=env["wsgi.input"].read(length)
        if len(raw)!=length: raise ValueError()
        data=json.loads(raw)
    except (ValueError,RecursionError):
        raise Problem(400,"请求格式错误。")
    if not isinstance(data,dict):
        raise Problem(400,"请求格式错误。")
    return data

def static_file(name, kind):
    return 200, (ROOT/"app/web"/name).read_bytes(), kind


def route(env, response_headers):
    path=env["PATH_INFO"]
    method=env["REQUEST_METHOD"]
    if path=="/readyz" and method=="GET":
        with store.database() as db:
            if not db.execute("SELECT to_regclass('jobs') IS NOT NULL AS ready").fetchone()["ready"]:
                raise Problem(503,"数据库迁移待完成。")
        return 200,{"ready":True},None
    if not hmac.compare_digest(env.get("HTTP_X_GATEWAY_KEY","").encode(),secret("GATEWAY_KEY").encode()):
        raise Problem(403,"未认证网关。")
    if method=="POST" and (env.get("HTTP_X_INSPECTION_REQUEST")!="1" or env.get("HTTP_SEC_FETCH_SITE")=="cross-site"):
        raise Problem(403,"请求来源无效。")
    if method=="GET" and path in STATIC:
        return static_file(*STATIC[path])
    if method=="GET" and path=="/":
        signed_in=sessions.membership(sessions.current_key(env))
        return static_file("index.html" if signed_in else "login.html","text/html; charset=utf-8")

    if path in ("/session/login", "/session/logout"):
        if method!="POST":
            raise Problem(405,"需要 POST。")
        previous=sessions.current_key(env)
        if path=="/session/login":
            actor=env.get("HTTP_X_INSPECTOR","")
            if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,80}",actor):
                raise Problem(401,"需要认证。")
            value=sessions.login(actor,previous)
        else:
            value=sessions.logout(previous)
        response_headers.append(("Set-Cookie",value))
        return 200,{"ok":True},None

    if path.startswith("/browser-api/") or (path.startswith("/api/") and env.get("HTTP_SEC_FETCH_MODE")):
        membership=sessions.membership(sessions.current_key(env))
        if membership is None:
            raise Problem(401,"请重新登录。")
        actor=membership["actor"]
        path=path.replace("/browser-api/", "/api/", 1)
    elif path.startswith("/api/"):
        actor=env.get("HTTP_X_INSPECTOR","")
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,80}",actor):
            raise Problem(401,"需要认证。")
        with store.database() as db:
            membership=db.execute("SELECT site,officer FROM memberships WHERE actor=%s",(actor,)).fetchone()
        if membership is None: raise Problem(403,"该账号尚未分配项目。")
    else:
        raise Problem(404,"未找到。")
    store.site.set(membership["site"])
    officer=membership["officer"]
    if method=="GET":
        if path=="/api/config":
            return 200,dict(user=actor,site=membership["site"],officer=officer,scenes=SCENES,types={c:v[0] for c,v in RULES.items()} if officer else {}),None
        if path in ("/api/review-tasks","/api/review-tasks/pending") and not officer:
            raise Problem(403,"仅安全员可查看项目复核待办。")
        if path=="/api/review-tasks/pending":
            return 200,store.inbox_summary(actor,True),None
        if path=="/api/rectifications/pending":
            return 200,store.pending_rectifications(actor),None
        if path in ("/api/orders","/api/rectifications","/api/review-tasks"):
            cursor=parse_qs(env.get("QUERY_STRING","")).get("before",["9223372036854775807"])[0]
            if not re.fullmatch(r"[0-9]{1,19}",cursor) or int(cursor)>2**63-1:
                raise Problem(400,"分页位置无效。")
            if path=="/api/review-tasks":
                return 200,store.inbox_rows(actor,int(cursor),officer=True),None
            if path=="/api/rectifications":
                pending=parse_qs(env.get("QUERY_STRING","")).get("pending")==["1"]
                return 200,store.inbox_rows(actor,int(cursor),pending_only=pending),None
            return 200,store.listing(actor,officer,int(cursor)),None
        status=re.fullmatch("/api/orders/"+KEY+"/status",path)
        if status:
            with store.database() as db:
                row=store.lookup(db,status[1],actor,officer,"id,state")
            return 200,dict(row),None
        proof=re.fullmatch("/api/orders/"+KEY+"/proof/([1-9][0-9]{0,8})",path)
        if proof:
            with store.database() as db:
                store.lookup(db,proof[1],actor,officer,"id")
                row=db.execute("SELECT digest FROM rectifications WHERE job=%s AND revision=%s",(proof[1],int(proof[2]))).fetchone()
                if not row: raise Problem(404,"未找到整改照片。")
            return 200,evidence.read(row["digest"]),"image/jpeg"
        match=re.fullmatch("/api/orders/"+KEY+"(/photo)?",path)
        if match:
            key,photo=match.groups()
            if photo:
                with store.database() as db:
                    row=store.lookup(db,key,actor,officer,"digest")
                return 200,evidence.read(row["digest"]),"image/jpeg"
            return 200,store.detail(key,actor,officer),None
    elif method=="POST":
        if path=="/api/transcribe":
            return 200,{"text":speech_client.transcribe(env)},None
        if path=="/api/analyze":
            idem=env.get("HTTP_IDEMPOTENCY_KEY","")
            if not re.fullmatch(r"[0-9a-f-]{36}",idem):
                raise Problem(400,"需要有效提交编号。")
            data=payload(env,15_000_000)
            try:
                photo=clean_photo(data.get("photo"))
            except ValueError as e:
                raise Problem(400,str(e))
            return 202,dict(id=store.enqueue(actor,idem,photo,data.get("context"))),None
        if path=="/api/question":
            data=payload(env,8192)
            q=data.get("question")
            if not isinstance(q,str) or not 0<len(q.strip())<=1000:
                raise Problem(400,"请输入 1–1000 字的问题。")
            return 200,(passage_answer(q) if data.get("mode")=="sources" else answer(q)),None
        action=re.fullmatch(r"/api/(rectify|verify)/"+KEY,path)
        if action:
            operation,key=action.groups()
            if operation=="verify" and not officer:
                raise Problem(403,"仅安全员可复核。")
            store.detail(key,actor,officer)
            data=payload(env,15_000_000 if operation=="rectify" else 8192)
            note=data.get("note")
            if not isinstance(note,str) or not 0<len(note.strip())<=1000:
                raise Problem(400,"请填写 1–1000 字的处理说明。")
            if operation=="rectify":
                if type(data.get("revision")) is not int: raise Problem(400,"缺少工单版本。")
                try:
                    photo=clean_photo(data.get("photo"))
                except ValueError as e:
                    raise Problem(400,str(e))
                return 200,store.rectify(key,actor,officer,data["revision"],note.strip(),photo),None
            if type(data.get("approved")) is not bool or type(data.get("revision")) is not int:
                raise Problem(400,"复核决定或版本无效。")
            return 200,store.verify(key,actor,data["revision"],data["approved"],note.strip()),None
        match=re.fullmatch("/api/confirm/"+KEY,path)
        if match:
            if not officer:
                raise Problem(403,"仅专职安全员可确认工单。")
            data=payload(env,131072)
            return 200,store.confirm(match[1],actor,data.get("decisions"),data.get("additions",[]),data.get("instruction")),None
    else:
        raise Problem(405,"不支持的请求方法。")
    raise Problem(404,"未找到。")

def application(env,start_response):
    request_id=uuid.uuid4().hex
    response_headers=[]
    try:
        status,body,kind=route(env,response_headers)
    except Problem as e:
        status,body,kind=e.status,{"error":str(e)},None
    except (psycopg.OperationalError, PoolTimeout, BotoCoreError, ClientError):
        LOG.exception("database unavailable request=%s",request_id)
        status,body,kind=503,{"error":"存储服务暂不可用。"},None
    except Exception:
        LOG.exception("request failed request=%s",request_id)
        status,body,kind=500,{"error":"处理失败，请提供请求编号联系管理员。"},None
    if kind is None:
        kind="application/json; charset=utf-8"
        body=json.dumps(body,ensure_ascii=False).encode()
    headers=[("Content-Type",kind),("Content-Length",str(len(body))),("Cache-Control","no-store"),
             ("X-Request-ID",request_id),("X-Content-Type-Options","nosniff"),
             ("Content-Security-Policy","default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'")]
    headers.extend(response_headers)
    if status in (429,503): headers.append(("Retry-After","60"))
    start_response(f"{status} {HTTPStatus(status).phrase}",headers)
    return [body]
