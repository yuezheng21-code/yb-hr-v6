import unittest
from backend.services.management_review_rules import DIMENSIONS, GRADES, rubric, summarize_review

class ManagementRubricTests(unittest.TestCase):
    def setUp(self):
        self.s = dict.fromkeys(DIMENSIONS, 80)
        self.refs = {k: ['reviewed-evidence:'+k] for k in DIMENSIONS}

    def test_all_six_grades(self):
        self.assertEqual(GRADES, {f'P{i}' for i in range(4,10)})
        for g in GRADES:
            self.assertEqual(sum(rubric(g)['weights'].values()),100)
            self.assertEqual(set(rubric(g)['weights']),set(DIMENSIONS))
    def test_canonical_hr_mapping(self):
        self.assertEqual(rubric('P5')['title'],'高级组长')
        self.assertEqual(rubric('P8')['title'],'区域经理')
    def test_weighted_summary(self):
        self.s['delivery']=100
        self.assertEqual(summarize_review('P4',self.s,self.refs)['weighted_summary'],'85.0')
        self.assertEqual(summarize_review('P9',self.s,self.refs)['weighted_summary'],'83.0')
    def test_missing_rating(self):
        self.s['cost']=None
        r=summarize_review('P6',self.s,self.refs)
        self.assertIsNone(r['weighted_summary'])
        self.assertEqual(r['missing_dimensions'],['cost'])
    def test_missing_evidence(self):
        self.refs['people']=[]
        self.assertEqual(summarize_review('P7',self.s,self.refs)['state'],'incomplete')
    def test_zero_is_not_missing(self):
        self.s['cost']=0
        self.assertEqual(summarize_review('P8',self.s,self.refs)['weighted_summary'],'56.0')
    def test_bad_values(self):
        for v in [-1,101,True,80.5,'80']:
            with self.subTest(v=v):
                self.s['delivery']=v
                with self.assertRaises(ValueError): summarize_review('P4',self.s,self.refs)
    def test_unknown_grade(self):
        with self.assertRaises(ValueError): rubric('P3')
    def test_game_score_not_accepted(self):
        with self.assertRaises(ValueError): summarize_review('P9',{'game_score':100},self.refs)
    def test_no_automatic_personnel_decision(self):
        r=summarize_review('P9',self.s,self.refs)
        self.assertEqual(r['state'],'draft_for_human_review')
        self.assertNotIn('new_grade',r)
        self.assertNotIn('promotion',r)
    def test_extra_field_rejected(self):
        self.s['salary']=100
        with self.assertRaises(ValueError): summarize_review('P5',self.s,self.refs)

if __name__=='__main__': unittest.main()
