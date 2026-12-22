import unittest
import hashlib
import tempfile
from pathlib import Path
from scripts.ekb_learning import run,VERSION,parse,reserve,find_source_excerpt,materialize_proposals
from decimal import Decimal
P={"models":{"gemini-3.1-flash-lite":{"input_price_per_million":".25","output_price_per_million":"1.50"}}}
def obs(p):
    return {"kind":"correction","identity":{"post_id":p,"field":"content","before":"un segment","after":"un segmento"},"detail":{"source_excerpt":"a segment"}}
def seed():return [{"id":"a","status":"confirmed"},{"id":"b","status":"confirmed"}]
def projection():
    return {"observations":{"a":obs(1),"b":obs(2)},"sequence":1,"tail_sha256":"a"*64}
class TestLearning(unittest.TestCase):
    def test_paid_and_resume(self):
        state={"version":VERSION,"attempts":{}}
        calls=[]
        def call(prompt,key):
            self.assertTrue(state["attempts"][key]["status"]=="started")
            calls.append(key)
            return {"status":"proposed","principle":"p","scope":"s","exception":"e","counterexample":"c"}
        r=run(projection(),seed(),state,P,lambda x:None,paid=True,provider=call,now="2027-01")
        self.assertEqual(len(calls),1)
        self.assertEqual(r["learning_summary"]["proposed"],1)
        run(projection(),seed(),state,P,lambda x:None,paid=True,provider=call,now="2027-01")
        self.assertEqual(len(calls),1)
    def test_no_paid_default(self):
        state={"version":VERSION,"attempts":{}}
        r=run(projection(),seed(),state,P,lambda x:None,provider=lambda *_:self.fail("provider"),now="2027-01")
        self.assertEqual(r["learning_summary"]["new_attempts"],0)
    def test_budget(self):
        state={"version":VERSION,"attempts":{"old":{"month":"2027-01","reserved":"3.999","status":"started"}}}
        r=run(projection(),seed(),state,P,lambda x:None,paid=True,provider=lambda *_:self.fail("provider"),now="2027-01")
        self.assertEqual(r["learning_summary"]["new_attempts"],0)
    def test_failure_retained(self):
        state={"version":VERSION,"attempts":{}}
        def fail(*a):raise TimeoutError()
        run(projection(),seed(),state,P,lambda x:None,paid=True,provider=fail,now="2027-01")
        self.assertEqual(next(iter(state["attempts"].values()))["status"],"uncertain_attempt")
        run(projection(),seed(),state,P,lambda x:None,paid=True,provider=lambda *_:self.fail("retry"),now="2027-01")
    def test_new_single_is_eligible(self):
        p=projection();p["observations"]={"a":p["observations"]["a"]}
        state={"version":VERSION,"attempts":{}}
        r=run(p,[],state,P,lambda x:None,paid=True,provider=lambda *_:{"status":"uncertain"},now="2027-01")
        self.assertEqual(r["learning_summary"]["new_attempts"],1)
        self.assertTrue(next(iter(state["attempts"].values()))["candidate_id"].startswith("EKBS-"))
    def test_source_anchor_and_identity(self):
        o=obs(2);o["detail"]={"source_url":"https://example.test/a"}
        o["identity"]["before"]="Il segmento di Ospreay vale 15 punti"
        o["identity"]["after"]="Il segmento di Ospreay vale 15 punti"
        src="A match ended. Ospreay won 15 points. The crowd was there."
        t={"wp_post_id":2,"source_url":"https://example.test/a",
             "source_cleaned_full_text":src,"canonical_source_body":{"complete":True,"cleaned_full_text":src,"sha256":hashlib.sha256(src.encode()).hexdigest()}}
        self.assertIn("Ospreay won",find_source_excerpt(o,t))
        t["source_url"]="https://example.test/b"
        self.assertIsNone(find_source_excerpt(o,t))
    def test_lifecycle_proposed_only_and_resume(self):
        from modules.editorial_knowledge_store import Store
        from modules.editorial_knowledge_ingest import ingest
        import json
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);source=root/"source";source.mkdir()
            (source/"1.audit.json").write_text(json.dumps({"post_id":1,"verified":True,
                "corrections":[{"before":"segment","after":"segmento","field":"content"}]}))
            ingest(source,root/"store")
            with Store(root/"store").locked() as store:
                oid=next(iter(store.state["observations"]))
                state={"attempts":{"a":{"candidate_id":"EKBR-test","status":"completed","evidence_ids":[oid],
                    "proposal":{"status":"proposed","principle":"Translate segment as segmento in narrative",
                    "scope":"wrestling report narration","exception":"official show name","counterexample":"Segment Live"}}}}
                self.assertEqual(materialize_proposals(store,state,lambda *_:None),1)
                self.assertEqual(len(store.state["proposals"]),1)
                pid=state["attempts"]["a"]["ekb_proposal_id"]
                self.assertEqual(store.state["proposals"][pid]["status"],"proposed")
                self.assertFalse(store.state["releases"])
                del state["attempts"]["a"]["ekb_proposal_id"]
                self.assertEqual(materialize_proposals(store,state,lambda *_:None),1)
                self.assertEqual(len(store.state["proposals"]),1)
    def test_parse_reject(self):
        with self.assertRaises(ValueError):parse('{"status":"active"}')
    def test_reserve_positive(self):
        self.assertGreater(reserve("data",P),Decimal(0))
if __name__=="__main__":unittest.main()
