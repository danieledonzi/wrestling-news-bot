import datetime,json,tempfile,unittest
from pathlib import Path
from modules.ekb_evidence_recovery import *
from modules.ekb_fidelity_policy import signature,RULES,apply
from modules.ekb_auto_policy import publish,read_manifest
from modules.editorial_knowledge_store import digest
from scripts.ekb_learning import prompt_for,run,VERSION
from test_ekb_learning import P

class RecoveryTests(unittest.TestCase):
    def test_alignment(self):
        self.assertTrue(aligned_passage("Prima ha vinto subito dopo.","Prima avrebbe vinto subito dopo.","ha vinto","avrebbe vinto"))
        self.assertFalse(aligned_passage("Prima ha vinto. Dopo avrebbe vinto.","Prima. Dopo avrebbe vinto.","ha vinto","avrebbe vinto"))
        self.assertTrue(aligned_passage("a AEW WrestleDream","ad AEW WrestleDream","a AEW","ad AEW"))
    def test_report_and_pair_claim(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);d={"content_contract":None,"post":{"id":1},"job":{"source_url":"https://example.test/a"},"blocks":[{"type":"paragraph","text":"Original source statement."}],"translated_indexes":[0]}
            (root/"report.json").write_text(json.dumps(d));r=report_index(root);self.assertEqual(r[1]["body"],"Original source statement.")
            folder=root/"run-20261222T123000Z";folder.mkdir()
            f=folder/"2.duplicate-audit.json";f.write_text(json.dumps({"post_id":2}))
            o={"kind":"pair_feedback","identity":{"first_post_id":1,"second_post_id":2},"detail":{"reason":"The report covers the whole show."},"provenance":[{"path":str(f.relative_to(root)),"sha256":hashlib.sha256(f.read_bytes()).hexdigest()}]}
            p={"observations":{"x":o},"sequence":1,"tail_sha256":"a"*64}
            recovered=recover(p,[],{},r,root)
            self.assertEqual(recovered["x"]["tier"],"audit_pair_claim")
            q={"evidence":[{"id":"x"}],"recovery_tier":"audit_pair_claim"}
            prompt,_=prompt_for(q,p["observations"],{},recovered)
            self.assertIn("without independent source evidence",prompt)
            self.assertNotIn("https://",prompt)
            state={"version":VERSION,"attempts":{}}
            res=run(p,[],state,P,lambda _:None,paid=True,provider=lambda *_:{"status":"uncertain"},recovered=recovered)
            self.assertEqual(res["learning_summary"]["expanded_dispositions"]["audit_pair_claim"],1)
    def test_fidelity_authority_and_receipt(self):
        rid="EKB-F-9101";self.assertTrue(signature(RULES[rid],"ha firmato","avrebbe firmato"))
        self.assertFalse(signature(RULES[rid],"avrebbe firmato","ha firmato"))
        rows=[{"post_id":i,"source_url_sha256":str(i),"source_sha256":str(i)} for i in range(3)]
        a={rid:{"status":"needs_fidelity_check","derivation":rows[:2],"holdout":rows[2:],"counterexamples":[]}}
        proof=digest(rows);g={"candidate_id":rid,"validation_prompt":"test","validation_evidence_sha256":proof,"evidence":[{"id":"a"},{"id":"b"},{"id":"c"}]};key=rid+":"+sha("test")+":"+proof
        state={"attempts":{key:{"purpose":"safe_fidelity_validation","validation_evidence_sha256":proof,"evidence_ids":["a","b","c"],"status":"completed","proposal":{"status":"proposed","principle":"safe_fidelity"}}}}
        apply(a,[g],state)
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            self.assertEqual(publish(root,a,"lex")["body"]["active"],[])
            result=publish(root,a,"lex",fidelity_authority="semantic")
            self.assertEqual(result["body"]["active"],[rid])
            self.assertEqual(read_manifest(root/"safe_lessons.json","lex")[0]["active"],[])
            self.assertEqual(read_manifest(root/"safe_lessons.json","lex",allow_expired=True)[0]["active"],[rid])
            self.assertEqual(read_manifest(root/"safe_lessons.json","lex",fidelity_authority="rotated")[0]["active"],[])
            body,_=read_manifest(root/"safe_lessons.json","lex",fidelity_authority="semantic")
            self.assertEqual(body["active"],[rid])
            lex="EKB-B-9001"
            a[lex]={"status":"validated","derivation":rows[:2],"holdout":rows[2:],"counterexamples":[]}
            publish(root,a,"lex",fidelity_authority="semantic")
            self.assertEqual(read_manifest(root/"safe_lessons.json","lex")[0]["active"],[lex])
            a[rid]["holdout"]=[{**rows[2],"post_id":4}]
            apply(a,[g],state)
            self.assertNotEqual(a[rid]["status"],"validated")
            a[rid]["status"]="counterexample_requires_review"
            self.assertEqual(publish(root,a,"lex",body,fidelity_authority="semantic")["body"]["active"],[lex])
if __name__=="__main__":unittest.main()
