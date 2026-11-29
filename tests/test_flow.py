import base64
import io
import json
import multiprocessing
import os
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from app import ops, server, sessions, store, evidence, feedback
from app.db import pool
from psycopg import sql
from deploy.sync_memberships import synchronize
from app.knowledge import grade
from app.vision import analyze, items, ModelError

def submit_concurrently(_):
    store.site.set("A")
    return store.enqueue("alice","same","data:,YWJj")

def confirm_concurrently(key):
    store.site.set("A")
    try:
        store.confirm(key,"officer",[{"result":"保留","scenes":[]}])
        return 200
    except store.Problem as e:
        return e.status

def take_job(_):
    return store.claim()

class Flow(unittest.TestCase):
    def setUp(self):
        # One fresh PostgreSQL schema per test; spawned processes inherit its search path.
        schema="test_"+uuid.uuid4().hex
        with store.database(True) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        def close_pool():
            pool().close()
            pool.cache_clear()
        close_pool()
        env=patch.dict(os.environ,PGOPTIONS="-c search_path="+schema,OFFICERS="officer",GATEWAY_KEY="test-key")
        env.start()
        def cleanup():
            close_pool()
            env.stop()
            with store.database(True) as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        self.addCleanup(cleanup)
        store.init()
        store.site.set("A")
        with store.database(True) as db:
            db.execute("INSERT INTO memberships VALUES ('alice','A',false),('bob','A',false),('officer','A',true),('other','B',true)")
        buf=io.BytesIO()
        Image.new("RGB",(20,10)).save(buf,"PNG")
        self.photo="data:image/png;base64,"+base64.b64encode(buf.getvalue()).decode()
        self.key=str(uuid.uuid4())

    def test_repeat_membership_configuration(self):
        members = {"alice": {"site": "A", "role": "inspector"},
                   "officer": {"site": "A", "role": "officer"}}
        def snapshot():
            with store.database() as db:
                return db.execute("SELECT actor, officer, xmin::text AS version FROM memberships ORDER BY actor").fetchall()
        synchronize(members)
        initial = snapshot()
        self.assertEqual([(r["actor"], r["officer"]) for r in initial], [("alice", False), ("officer", True)])
        synchronize(members)
        self.assertEqual(snapshot(), initial)
        members["alice"]["role"] = "officer"
        synchronize(members)
        updated = snapshot()
        self.assertTrue(updated[0]["officer"])
        self.assertEqual(updated[1], initial[1])

    def http(self,method,path,user="alice",body=None,csrf="1",query="",cookie=""):
        raw=json.dumps(body).encode()
        env=dict(REQUEST_METHOD=method,PATH_INFO=path,QUERY_STRING=query,HTTP_X_INSPECTOR=user,
                 HTTP_X_GATEWAY_KEY="test-key",HTTP_COOKIE=cookie,HTTP_X_INSPECTION_REQUEST=csrf,HTTP_IDEMPOTENCY_KEY=self.key,CONTENT_LENGTH=str(len(raw)),
                 CONTENT_TYPE="application/json",**{"wsgi.input":io.BytesIO(raw)})
        status=[]
        def capture(line, headers):
            status.append(int(line.split()[0]))
            self.response_headers = dict(headers)
        result=b"".join(server.application(env,capture))
        return status[0],result

    def test_upload_notes_regions_and_idempotency(self):
        ctx={"note":"  左侧人员头部  ","regions":[[200,100,480,650]]}
        body={"photo":self.photo,"context":ctx}
        status,response=self.http("POST","/api/analyze",body=body)
        self.assertEqual(status,202)
        key=json.loads(response)["id"]
        self.assertEqual(json.loads(self.http("POST","/api/analyze",body=body)[1])["id"],key)
        for user in ("alice","officer"):
            record=json.loads(self.http("GET","/api/orders/"+key,user=user)[1])
            self.assertEqual(record["upload_context"],{"note":"左侧人员头部","regions":ctx["regions"]})
        for user in ("bob","other"):
            self.assertEqual(self.http("GET","/api/orders/"+key,user=user)[0],404)
        self.assertEqual(self.http("POST","/api/analyze",body={"photo":self.photo})[0],409)
        for context in ({"regions":[[0,1,1001,500]]},{"regions":[[True,0,300,900]]},
                        {"regions":[[400,200,100,500]]},{"regions":[[0,0,85,85]]*9},
                        {"note":"a"*1001},{"note":"a"+chr(0)},{"unexpected":"x"}):
            self.assertEqual(self.http("POST","/api/analyze",body={"photo":self.photo,"context":context})[0],400)
        with store.database() as db:
            row=db.execute("SELECT count(*) AS n FROM evidence").fetchone()
            self.assertEqual(row["n"],1)

    def test_optional_hints_and_independent_review(self):
        class Capture:
            def __init__(self):
                self.calls=0
                self.prompts=[]
            def ask(self,photo,prompt,reviewer=False,verdict=False):
                self.calls+=1
                self.prompts.append(prompt)
                if verdict: return dict(items=[],reason="已复看",needs_human=False,**{"pass":True})
                return {"items":[]}
        c=Capture()
        ctx={"note":"圈内头部","regions":[[0,0,250,500]]}
        result=analyze(self.photo,client=c,context=ctx)
        self.assertEqual(result["ai_outcome"],"未发现隐患")
        self.assertIn("圈内头部",c.prompts[0])
        self.assertIn("[0,0,250,500]",c.prompts[0])
        self.assertNotIn("圈内头部",c.prompts[1])
        self.assertIn("圈内头部",c.prompts[2])

    def test_speech_auth_and_encoding(self):
        self.assertEqual(self.http("POST","/browser-api/transcribe",body={})[0],401)
        self.assertEqual(self.http("POST","/api/transcribe",body={},csrf="")[0],403)
        self.assertEqual(self.http("POST","/api/transcribe",body={})[0],415)

    def test_browser_logout_and_switch(self):
        self.assertIn("账号登录", self.http("GET", "/")[1].decode())
        self.assertEqual(self.http("GET", "/browser-api/config")[0], 401)
        self.assertEqual(self.http("POST", "/session/login", csrf="")[0], 403)
        self.assertEqual(self.http("POST", "/session/login")[0], 200)
        first = self.response_headers["Set-Cookie"].split(";")[0]
        status, body = self.http("GET", "/browser-api/config", cookie=first)
        self.assertEqual((status, json.loads(body)["officer"]), (200, False))
        self.assertEqual(self.http("POST", "/session/logout", csrf="", cookie=first)[0], 403)
        self.assertEqual(self.http("POST", "/session/logout", cookie=first)[0], 200)
        self.assertIn("Max-Age=0", self.response_headers["Set-Cookie"])
        self.assertEqual(self.http("GET", "/browser-api/config", cookie=first)[0], 401)
        self.assertEqual(self.http("POST", "/session/login", user="officer")[0], 200)
        second = self.response_headers["Set-Cookie"].split(";")[0]
        self.assertNotEqual(first, second)
        self.assertTrue(json.loads(self.http("GET", "/browser-api/config", cookie=second)[1])["officer"])
        with store.database(True) as db:
            db.execute("UPDATE web_sessions SET expires_at=now() WHERE token_digest=%s",
                       (sessions.current_key({"HTTP_COOKIE": second}),))
        self.assertEqual(self.http("GET", "/browser-api/config", cookie=second)[0], 401)

    def test_access_and_flow(self):
        self.assertEqual(self.http("GET","/api/orders",user="")[0],401)
        self.assertEqual(self.http("POST","/api/analyze",body={},csrf="")[0],403)
        self.assertEqual(self.http("POST","/api/demo",body={})[0],404)
        status,data=self.http("POST","/api/analyze",body={"photo":self.photo})
        self.assertEqual(status,202)
        key=json.loads(data)["id"]
        self.assertEqual(self.http("GET","/api/orders/"+key,user="other")[0],404)
        for suffix in ("","/photo"):
            self.assertEqual(self.http("GET","/api/orders/"+key+suffix,user="bob")[0],404)
            self.assertEqual(self.http("GET","/api/orders/"+key+suffix,user="officer")[0],200)
        self.assertEqual(json.loads(self.http("GET","/api/orders",user="bob")[1])["rows"],[])
        self.assertEqual(self.http("POST","/api/confirm/"+key,body={})[0],403)
        self.assertEqual(self.http("POST","/api/confirm/"+key,"officer",{})[0],409)
        job,lease=store.claim()
        report=dict(items=[grade(dict(code="P01",scenes=[]))],history=[],seconds=1,calls=3)
        self.assertTrue(store.finish(job,lease,report))
        with multiprocessing.get_context("spawn").Pool(4) as pool:
            results=pool.map(confirm_concurrently,[key]*8)
        self.assertEqual(results.count(200),1)
        self.assertEqual(results.count(409),7)
        order=store.detail(key,"alice",False)
        self.assertEqual((order["status"],order["confirmed_by"]),("待整改","officer"))
        with store.database() as db:
            self.assertEqual(db.execute("SELECT count(*) AS n FROM audit WHERE event='confirmed'").fetchone()["n"],1)

        rectify="/api/rectify/"+key
        body=dict(photo=self.photo,note="完成整改",revision=0)
        self.assertEqual(self.http("POST",rectify,"bob",body)[0],404)
        self.assertEqual(self.http("POST",rectify,"alice",body)[0],200)
        self.assertEqual(store.pending_rectifications("alice")["pending"],0)
        verify="/api/verify/"+key
        decision=dict(revision=1,approved=False,note="仍需补充")
        self.assertEqual(self.http("POST",verify,"alice",decision)[0],403)
        self.assertEqual(self.http("POST",verify,"officer",decision)[0],200)
        self.assertEqual(store.pending_rectifications("alice")["pending"],1)
        self.assertEqual(self.http("POST",rectify,"alice",body)[0],409)
        body["revision"]=1
        self.assertEqual(self.http("POST",rectify,"alice",body)[0],200)
        self.assertEqual(self.http("POST",verify,"officer",decision)[0],409)
        decision.update(revision=2,approved=True)
        self.assertEqual(self.http("POST",verify,"officer",decision)[0],200)
        self.assertEqual(self.http("GET","/api/orders/"+key+"/proof/2","bob")[0],404)
        self.assertEqual(self.http("GET","/api/orders/"+key+"/proof/2","officer")[0],200)
        self.assertEqual(store.detail(key,"alice",False)["status"],"已闭环")

    def test_human_review_and_draft_visibility(self):
        _,data=self.http("POST","/api/analyze",body={"photo":self.photo})
        key=json.loads(data)["id"]
        job,lease=store.claim()
        store.finish(job,lease,dict(items=[],history=[{"stage":"独立复看","items":[]}],calls=3,seconds=1))
        detail="/api/orders/"+key
        draft=json.loads(self.http("GET",detail)[1])
        self.assertEqual(draft["status"],"待确认")
        self.assertTrue({"items","history","decisions"}.isdisjoint(draft))
        self.assertIn("history",json.loads(self.http("GET",detail,"officer")[1]))
        entry=dict(code="P01",position="中间的工人",evidence="头部裸露",scenes=[])
        def inbox(user="alice"):
            return json.loads(self.http("GET","/api/rectifications",user)[1])["rows"]
        self.assertEqual(inbox(),[])
        payload=dict(decisions=[],additions=[entry],instruction="重新佩戴安全帽并上传现场照片。")
        self.assertEqual(self.http("POST","/api/confirm/"+key,"officer",dict(payload,instruction=" "))[0],400)
        self.assertEqual(self.http("POST","/api/confirm/"+key,body=payload)[0],403)
        self.assertEqual(self.http("POST","/api/confirm/"+key,"officer",payload)[0],200)
        issued=json.loads(self.http("GET",detail)[1])
        self.assertEqual(issued["instruction"],payload["instruction"])
        self.assertEqual([r["id"] for r in inbox()],[key])
        self.assertEqual(inbox("bob"),[])
        self.assertEqual(inbox("other"),[])
        self.assertEqual(json.loads(self.http("GET","/api/rectifications/pending")[1])["pending"],1)
        self.assertEqual(issued["items"][0]["origin"],"人工补录")
        self.assertEqual((issued["status"],issued["hours"]),("待整改",48))
        self.assertTrue({"history","decisions","original_items"}.isdisjoint(issued))

    def test_rectification_pagination_and_overdue(self):
        key=store.enqueue("alice","first",self.photo)
        with store.database(True) as db:
            db.execute("""INSERT INTO jobs(id,site,actor,idem,digest,state,report)
                SELECT lpad(to_hex(n),32,'0'),'A','alice',n::text,digest,'done',
                jsonb_build_object('status','待整改','issued','2024-01-01T00:00:00Z',
                                  'deadline','2024-01-03T00:00:00Z')
                FROM jobs CROSS JOIN generate_series(1,53) AS n WHERE id=%s""",(key,))
        first=store.rectifications("alice",2**63-1)
        second=store.rectifications("alice",first["next"])
        self.assertEqual((len(first["rows"]),len(second["rows"]),second["next"]),(50,3,None))
        self.assertEqual(len({r["id"] for r in first["rows"]+second["rows"]}),53)
        self.assertEqual(store.pending_rectifications("alice")["pending"],53)
        self.assertEqual(store.pending_rectifications("bob")["pending"],0)
        self.assertEqual(self.http("GET","/api/rectifications",query="before=bad")[0],400)

    def test_role_inboxes_and_three_returns(self):
        def get(path,user):
            status,data=self.http("GET","/api/"+path,user)
            self.assertEqual(status,200)
            return json.loads(data)
        def finish(actor,report):
            store.site.set("A")
            key=store.enqueue(actor,str(uuid.uuid4()),self.photo)
            job,lease=store.claim()
            store.finish(job,lease,{"items":[],"history":[],"calls":3,"seconds":1,**report})
            return key
        key=finish("alice",{"ai_outcome":"需要人工介入"})
        finding=grade(dict(code="P01",position="左侧",evidence="头部裸露",scenes=[],uncertain=False))
        positive=finish("bob",{"items":[finding]})
        clean=finish("bob",{})
        self.assertEqual(self.http("GET","/api/review-tasks","alice")[0],403)
        self.assertEqual(self.http("GET","/api/review-tasks/pending","alice")[0],403)
        self.assertEqual(get("review-tasks","other")["rows"],[])
        initial=get("review-tasks","officer")["rows"]
        self.assertEqual({r["id"]:r["reason"] for r in initial},{positive:"有问题",key:"需要人工介入"})
        self.assertIn(clean,{r["id"] for r in get("orders","officer")["rows"]})
        store.confirm(key,"officer",[],[finding],"首次整改意见")
        for revision in range(1,5):
            previous=get("rectifications/pending","alice")
            self.assertEqual(previous["pending"],1)
            store.rectify(key,"alice",False,revision-1,"提交 "+str(revision),self.photo)
            self.assertEqual(get("review-tasks","officer")["rows"][0]["reason"],"整改待复核")
            self.assertEqual(get("review-tasks/pending","officer")["pending"],2)
            self.assertEqual(get("rectifications/pending","alice")["pending"],0)
            store.verify(key,"officer",revision,revision==4,"意见 "+str(revision))
            self.assertEqual(get("review-tasks/pending","officer")["pending"],1)
            now=get("rectifications/pending","alice")
            if revision<4:
                self.assertEqual(now["pending"],previous["pending"])
                self.assertGreater(now["arrivals"],previous["arrivals"])
                rows=store.inbox_rows("alice",2**63-1,pending_only=True)["rows"]
                self.assertEqual((len(rows),rows[0]["verification_note"]),(1,"意见 "+str(revision)))
            else:
                self.assertEqual(now["pending"],0)
            stale=self.http("POST","/api/verify/"+key,"officer",
                            {"approved":False,"revision":revision,"note":"过期操作"})
            self.assertEqual(stale[0],409)
        for user in ("alice","officer"):
            rounds=get("orders/"+key,user)["rounds"]
            self.assertEqual([(r["revision"],r["reviewed"]["note"]) for r in rounds],
                             [(r,"意见 "+str(r)) for r in range(1,5)])
            self.assertEqual(get("orders/"+key,user)["status"],"已闭环")
        self.assertEqual(self.http("GET","/api/orders/"+key+"/proof/2","bob")[0],404)

    def test_feedback_snapshot_and_conflicting_labels(self):
        from zipfile import ZipFile
        def confirm(actor,additions):
            key=store.enqueue(actor,str(uuid.uuid4()),self.photo)
            _,lease=store.claim()
            store.finish(key,lease,dict(items=[],history=[],calls=3,seconds=1,model="base"))
            store.confirm(key,"officer",[],additions)
            return key
        def dataset(site):
            output=io.BytesIO()
            meta=feedback.export(site,output)
            with ZipFile(output) as z:
                return meta,[json.loads(row) for row in z.read("labels.jsonl").splitlines()]
        finding=dict(code="P01",position="左侧",evidence="头部裸露",scenes=[])
        key=confirm("alice",[finding])
        confirm("bob",[finding])
        store.rectify(key,"alice",False,0,"整改人提交的文本",self.photo)
        store.verify(key,"officer",1,False,"只属于工单的复核意见")
        _,rows=dataset("A")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["corrections"],["漏检"])
        self.assertNotIn("actor",rows[0])
        self.assertEqual(rows[0]["items"],[dict(finding,uncertain=False)])
        self.assertEqual(dataset("B")[1],[])
        confirm("alice",[])
        meta,rows=dataset("A")
        self.assertEqual(rows,[])
        self.assertEqual(meta["counts"]["conflicting_photos"],1)

    def test_structured_manual_outcome_even_for_empty_items(self):
        class Reviewer:
            calls=0
            def ask(self,photo,prompt,reviewer=False,verdict=False):
                self.calls+=1
                return dict(items=[],**{"pass":True},reason="需核对遮挡",needs_human=True) if verdict else {"items":[]}
        result=analyze(self.photo,client=Reviewer())
        self.assertEqual((result["calls"],result["ai_outcome"],result["items"]),(3,"需要人工介入",[]))

    def test_process_race_and_recovery(self):
        with multiprocessing.get_context("spawn").Pool(4) as pool:
            ids=pool.map(submit_concurrently,range(24))
            leases=[x for x in pool.map(take_job,range(12)) if x]
        self.assertEqual(len(set(ids)),1)
        self.assertEqual(len(leases),1)
        key,old=leases[0]
        with store.database(True) as db:
            db.execute("UPDATE jobs SET available=0 WHERE id=%s",(key,))
        _,new=store.claim()
        self.assertFalse(store.finish(key,old,dict(items=[])))
        self.assertTrue(store.finish(key,new,retry=True))
        with store.database(True) as db:
            db.execute("UPDATE jobs SET available=0")
        _,last=store.claim()
        store.finish(key,last,retry=True)
        self.assertEqual(store.detail(key,"alice",False)["state"],"failed")
        with self.assertRaises(store.Problem) as e: store.enqueue("alice","same","data:,ZG9n")
        self.assertEqual(e.exception.status,409)

    def test_archive_and_limits(self):
        with patch.dict(os.environ,QUEUE_LIMIT="1",HOURLY_UPLOAD_LIMIT="1"):
            store.enqueue("alice","key",self.photo)
            for user,status in (("alice",429),("bob",503)):
                with self.assertRaises(store.Problem) as e: store.enqueue(user,"new",self.photo)
                self.assertEqual(e.exception.status,status)
        digest,raw=evidence.content(self.photo)
        self.assertEqual(evidence.read(digest),raw)
        self.assertTrue(evidence.archive_one())
        self.assertEqual(ops.stats()["archive_backlog"]["photos"],0)
        self.assertEqual(evidence.read(digest),raw)

    def test_bad_input_and_negative_result(self):
        self.assertEqual(self.http("POST","/api/analyze",body={"photo":"data:,bad"})[0],400)
        self.assertEqual(self.http("GET","/api/orders",query="before=zero")[0],400)
        with self.assertRaises(ModelError): items({"items":[{"code":[]}]})
        class Client:
            calls=0
            def ask(self,*args):
                self.calls+=1
                return {"items":[],"pass":True,"reason":"已复核"}
        result=analyze(self.photo,client=Client())
        self.assertEqual((result["calls"],result["items"]),(3,[]))
