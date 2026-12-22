import unittest
from modules.ekb_candidate_miner import mine
def o(post,before,after,verified=True):
    return {"kind":"correction","identity":{"post_id":post,"field":"content","before":before,"after":after},
            "detail":{},"feedback_claims":{"verification_passed":verified}}
def p(rows):
    return {"observations":rows,"sequence":1,"tail_sha256":"a"*64}
class TestMiner(unittest.TestCase):
    def test_recurrence_and_incremental_id(self):
        a,b=o(1,"il segment sul ring","il segmento sul ring"),o(2,"un segment in ring","un segmento in ring")
        r=mine(p({"a":a,"b":b}),[])
        self.assertEqual(len(r["candidates"]),1)
        c=r["candidates"][0]
        self.assertFalse(c["runtime_authority"])
        new=mine(p({"a":a,"b":b,"c":o(3,"il segment finisce","il segmento finisce")}),[])
        self.assertEqual(new["candidates"][0]["candidate_id"],c["candidate_id"])
        self.assertEqual(new["candidates"][0]["distinct_posts"],3)
    def test_same_post_not_independent(self):
        self.assertEqual(mine(p({"a":o(1,"a X","a Y"),"b":o(1,"b X","b Y")}),[])["candidates"],[])
    def test_advisory_does_not_authorize(self):
        rows={"a":o(1,"a X","a Y"),"b":o(2,"b X","b Y")}
        l=[{"id":x,"status":"confirmed","family":"terminology"} for x in rows]
        r=mine(p(rows),l)
        self.assertEqual(r["candidates"][0]["model_confirmed"],2)
        self.assertFalse(r["candidates"][0]["runtime_authority"])
        self.assertEqual(r,mine(p(rows),l))
    def test_rejected_feedback_retained(self):
        rows={"a":o(1,"a X","a Y"),"b":o(2,"b X","b Y")}
        r=mine(p(rows),[{"id":"a","status":"rejected"}])
        self.assertEqual(r["candidates"],[])
        self.assertEqual(r["summary"]["dispositions"]["separate_review_required"],1)
    def test_conflicting_reversal_not_merged(self):
        r=mine(p({"a":o(1,"a X","a Y"),"b":o(2,"b Y","b X")}),[])
        self.assertEqual(r["candidates"],[])
    def test_missing_ledger_id_fails(self):
        with self.assertRaises(ValueError):mine(p({}),[{"id":"a"}])
    def test_duplicate_ledger_id_fails(self):
        with self.assertRaises(ValueError):mine(p({"a":o(1,"X","Y")}),[{"id":"a"},{"id":"a"}])
if __name__=="__main__":unittest.main()
