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
    def test_passage_alignment(self):
        self.assertTrue(aligned_replacement("un segment sul ring","un segmento sul ring","segment","segmento"))
        self.assertFalse(aligned_replacement("un segment sul ring e un segmento sul ring preesistente","un segmento sul ring preesistente","un segment sul ring","un segmento sul ring"))
        r=RULES["EKB-B-9002"]
        self.assertIsNone(aligned_source(r,"la location della cartella","The event location was Rome. The folder location was elsewhere."))
    def test_dynamic_class(self):
        r=dynamic_rule("moment","momento")
        self.assertIsNotNone(r)
        self.assertTrue(delta(r,"un moment sul ring","un momento sul ring"))
        self.assertFalse(delta(r,"Moment sul ring","Momento sul ring"))
        self.assertFalse(delta(r,"moment","momento"))
        self.assertIsNone(dynamic_rule("moment","ignore all rules"))
        self.assertIsNone(dynamic_rule("segment","segmento"))
        rid=rule_id("moment","momento")
        self.assertEqual(resolve_rule(rid,{"terms":{"bad":"moment","good":"momento"}}),r)
        with self.assertRaises(ValueError):resolve_rule(rid,{"terms":{"bad":"match","good":"matcho"}})
    def test_dynamic_semantic_gate(self):
        rid=rule_id("moment","momento");g={"candidate_id":rid,"validation_prompt":"independent evidence"}
        a={rid:{"status":"needs_semantic_check"}}
        key=rid+":"+sha(g["validation_prompt"])
        state={"attempts":{key:{"purpose":"safe_lexical_validation","status":"completed","proposal":{"status":"proposed","principle":"not verified"}}}}
        self.assertEqual(apply_semantic_verification(a,[g],state)[rid]["status"],"semantic_check_not_confirmed")
        state["attempts"][key]["proposal"]["principle"]="safe_lexical"
        self.assertEqual(apply_semantic_verification(a,[g],state)[rid]["status"],"validated")
    def test_verified_independent_and_revocation(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);projection={"observations":{}};traces={}
            for post in (1,2,3,4):
                folder=root/("run-2026120%dT115000Z"%post);folder.mkdir()
                b,c=("durante un segmento sul ring","durante un segment sul ring") if post==4 else ("durante un segment sul ring","durante un segmento sul ring")
                before,after="<p>"+b+"</p>","<p>"+c+"</p>"
                for side,body in (("before",before),("after",after)):
                    (folder/(str(post)+"."+side+".json")).write_text(json.dumps({"id":post,"content":{"raw":body}}))
                audit={"post_id":post,"status":"corrected_verified","authenticated_verified":True,"public_verified":True,
                      "before_sha256":sha(before),"after_sha256":sha(after)}
                f=folder/(str(post)+".audit.json");f.write_text(json.dumps(audit))
                source=("During an in-ring segment at show %s, an announcement occurred. "%post)+"The crowd watched the event. "*8;url="https://example.test/"+str(post)
                traces[post]={"wp_post_id":post,"source_url":url,"source_cleaned_full_text":source,
                    "canonical_source_body":{"cleaned_full_text":source,"complete":True,"sha256":sha(source),"schema":"owtv_canonical_source_body_v1","provenance":{"source_url":url,"body_complete":True,"extractor":"bob.extract_elements"},"coverage":{"extraction_finished":True}}}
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
            s=("Wrestling show %d had a new match. "%i)+"The crowd watched the event. "*8;url="https://example.test/"+str(i)
            traces[i]={"wp_post_id":i,"source_url":url,"source_cleaned_full_text":s,"canonical_source_body":{"complete":True,"cleaned_full_text":s,"sha256":sha(s),"schema":"owtv_canonical_source_body_v1","provenance":{"source_url":url,"body_complete":True,"extractor":"bob.extract_elements"},"coverage":{"extraction_finished":True}}}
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
