import unittest
from batches import DAY, eligibility, training_rows

NOW=40*DAY

def examples(n,age,offset=0,split="train",corrected=True):
    return [dict(digest=str(i),split=split,first_badcase_at=NOW-age*DAY,
                 items=[],corrections=["漏检"] if corrected else []) for i in range(offset,offset+n)]

class Batches(unittest.TestCase):
    def test_age_volume_and_cooldown(self):
        def ready(n,days,previous=None):
            return eligibility(examples(n,days),set(),last_run=previous,now=NOW)["ready"]
        self.assertFalse(ready(200,6))
        self.assertTrue(ready(200,7))
        self.assertFalse(ready(199,27))
        self.assertTrue(ready(50,28))
        self.assertFalse(ready(49,40))
        self.assertFalse(ready(700,35,NOW-6*DAY))
        self.assertTrue(ready(205,2,NOW-7*DAY))

    def test_unique_batches_carry_over_and_bounded_replay(self):
        fresh=examples(650,8)
        old=examples(400,28,1000)
        controls=examples(500,3,2000,corrected=False)
        validation=examples(100,28,3000,split="validation")
        consumed={r["digest"] for r in old}
        rows=fresh+old+controls+validation
        batch=eligibility(rows,consumed,now=NOW)
        self.assertEqual((batch["new_count"],len(batch["new_badcases"])),(650,600))
        used=training_rows(rows,batch,consumed,41)
        self.assertEqual(len({r["digest"] for r in used}),1200)
        self.assertEqual(sum(r["digest"] in consumed for r in used),300)
        self.assertTrue(all(r["split"]=="train" for r in used))
        later=eligibility(rows,consumed|set(batch["new_badcases"]),last_run=NOW,now=NOW+DAY)
        self.assertEqual((later["ready"],later["new_count"]),(False,50))
        self.assertEqual(len(training_rows(fresh,batch,set(),41)),600)

    def test_only_finished_batch_consumes_samples(self):
        import json
        import tempfile
        from pathlib import Path
        from batches import project_dir, receipts
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            folder=project_dir(root,"site-a")
            record=folder/"batches"/"tmp"/"output"/"training.json"
            record.parent.mkdir(parents=True)
            record.write_text(json.dumps({"batch":{"new_badcases":["x"],"completed_at":NOW}}))
            self.assertEqual(receipts(folder),(set(),None))
            record.parent.rename(folder/"batches"/"completed")
            self.assertEqual(receipts(folder),({"x"},NOW))
            self.assertEqual(receipts(project_dir(root,"site-b")),(set(),None))
