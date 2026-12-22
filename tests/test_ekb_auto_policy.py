import datetime,json,tempfile,unittest
from pathlib import Path
from modules.ekb_auto_policy import *
from scripts.ekb_learning import run,VERSION,pair_prompt
from test_ekb_learning import P,obs

class PolicyTests(unittest.TestCase):
    def test_exact_delta(self):
        r=RULES["EKB-B-9001"]
        self.assertTrue(delta(r,"un segment sul ring","un segmento sul ring"))
        self.assertFalse(delta(r,"The Segment","The Segmento"))
        self.assertFalse(delta(r,'un "segment"','un "segmento"'))
        self.assertFalse(delta(r,"un segment","un segmento nuovo"))
        self.assertFalse(matches(r,"a line segment has length three"))
        self.assertTrue(matches(r,"a backstage segment occurred"))
    def test_verified_independent_and_revocation(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);projection={"observations":{}};traces={}
            for post in (1,2,3,4):
                folder=root/("run-2026120%dT115000Z"%post);folder.mkdir()
                b,c=("un segmento sul ring","un segment sul ring") if post==4 else ("un segment sul ring","un segmento sul ring")
                before,after="<p>"+b+"</p>","<p>"+c+"</p>"
                for side,body in (("before",before),("after",after)):
                    (folder/(str(post)+"."+side+".json")).write_text(json.dumps({"id":post,"content":{"raw":body}}))
                audit={"post_id":post,"status":"corrected_verified","authenticated_verified":True,"public_verified":True,
                      "before_sha256":sha(before),"after_sha256":sha(after)}
                f=folder/(str(post)+".audit.json");f.write_text(json.dumps(audit))
                source="A backstage segment occurred at show %s."%post;url="https://example.test/"+str(post)
                traces[post]={"wp_post_id":post,"source_url":url,"source_cleaned_full_text":source,
                    "canonical_source_body":{"cleaned_full_text":source,"complete":True,"sha256":sha(source)}}
                projection["observations"][str(post)]={"kind":"correction","identity":{"post_id":post,"field":"content","before":b,"after":c},
                    "detail":{"source_url":url},"provenance":[{"path":str(f.relative_to(root)),"sha256":hashlib.sha256(f.read_bytes()).hexdigest()}]}
            reverse=projection["observations"].pop("4")
            a=assess(projection,traces,root)
            self.assertEqual(a["EKB-B-9001"]["status"],"validated")
            p=publish(root,a,"owner")
            body,_=read_manifest(root/"safe_lessons.json","owner")
            self.assertEqual(body["active"],["EKB-B-9001"])
            with self.assertRaises(ValueError):read_manifest(root/"safe_lessons.json","wrong")
            with self.assertRaises(ValueError):read_manifest(root/"safe_lessons.json","owner",now=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(days=3))
            projection["observations"]["4"]=reverse
            b=assess(projection,traces,root)
            self.assertEqual(b["EKB-B-9001"]["status"],"contradicted")
            p=publish(root,b,"owner",p["body"])
            self.assertEqual(p["body"]["active"],[])
            p=publish(root,a,"owner",p["body"])
            self.assertEqual(p["body"]["active"],[])
            # Damaged source is never valid evidence.
            traces[2]["canonical_source_body"]["sha256"]="wrong"
            projection["observations"].pop("4")
            self.assertEqual(assess(projection,traces,root)["EKB-B-9001"]["status"],"insufficient_independent_evidence")
    def test_historical_single_and_pair(self):
        p={"sequence":1,"tail_sha256":"a"*64,"observations":{"old":obs(1),"pair":{"kind":"pair_feedback","identity":{"first_post_id":2,"second_post_id":3}}}}
        traces={}
        for i in (2,3):
            s="Wrestling show %d had a new match."%i
            traces[i]={"wp_post_id":i,"source_cleaned_full_text":s,"canonical_source_body":{"complete":True,"cleaned_full_text":s,"sha256":sha(s)}}
        l=[{"id":"old","status":"confirmed"},{"id":"pair","status":"distinct"}]
        state={"version":VERSION,"attempts":{}}
        r=run(p,l,state,P,lambda _:None,paid=True,provider=lambda *_:{"status":"uncertain"},traces=traces)
        self.assertEqual(r["learning_summary"]["queue_sizes"]["historical"],1)
        self.assertEqual(r["learning_summary"]["queue_sizes"]["pair"],1)
        self.assertEqual({a["agent"] for a in state["attempts"].values()},{"Bob","Menzo"})
        self.assertNotIn("http",pair_prompt(p["observations"]["pair"],traces))
        traces[2]["canonical_source_body"]["complete"]=False
        self.assertIsNone(pair_prompt(p["observations"]["pair"],traces))
if __name__=="__main__":unittest.main()
