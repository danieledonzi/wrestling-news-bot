import unittest
import hashlib
from scripts.ekb_learning import run,VERSION,parse,reserve,find_source_excerpt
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
    def test_parse_reject(self):
        with self.assertRaises(ValueError):parse('{"status":"active"}')
    def test_reserve_positive(self):
        self.assertGreater(reserve("data",P),Decimal(0))
if __name__=="__main__":unittest.main()
