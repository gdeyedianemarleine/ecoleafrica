from datetime import time
from types import SimpleNamespace
from unittest import TestCase
from .rules import Lesson,Demand,overlap,conflict_pairs,propose,safe_cell,statistics

class RulesTests(TestCase):
    def lesson(self,**kwargs):
        values=dict(department_id=1,teacher_id=2,subject_id=3,room='A',day_of_week=1,start_time=time(8),end_time=time(9))
        values.update(kwargs)
        return Lesson(**values)
    def test_resources(self):
        self.assertEqual(overlap(self.lesson(),self.lesson(room=' a ')),['Classe','Enseignant','Salle'])
    def test_adjacent(self):
        self.assertFalse(overlap(self.lesson(),self.lesson(start_time=time(9),end_time=time(10))))
    def test_other_day(self):
        self.assertFalse(overlap(self.lesson(),self.lesson(day_of_week=2)))
    def test_empty_room(self):
        self.assertFalse(overlap(self.lesson(room=''),self.lesson(room='',department_id=9,teacher_id=9)))
    def test_sweep(self):
        a=SimpleNamespace(pk=1,**vars(self.lesson()))
        b=SimpleNamespace(pk=2,**vars(self.lesson()))
        self.assertEqual(len(list(conflict_pairs([a,b]))),1)
    def test_generation(self):
        proposals,missing=propose([Demand(1,2,3,4,60,('A',))],[],[])
        self.assertEqual(len(proposals),4); self.assertFalse(missing)
        for i,a in enumerate(proposals):
            for b in proposals[i+1:]: self.assertFalse(overlap(a,b))
    def test_existing_counts(self):
        proposals,missing=propose([Demand(1,2,3,1,60,('A',))],[self.lesson()],[])
        self.assertEqual(proposals,[]); self.assertFalse(missing)
    def test_unavailable(self):
        blocks=[(2,d,time(0),time(23,59)) for d in range(1,7)]
        proposals,missing=propose([Demand(1,2,3,1,60,('A',))],[],blocks)
        self.assertFalse(proposals); self.assertEqual(len(missing),1)
    def test_existing_conflicts(self):
        old=self.lesson()
        proposals,_=propose([Demand(4,2,5,1,60,('A',))],[old],[])
        self.assertFalse(overlap(old,proposals[0]))
    def test_invalid(self):
        with self.assertRaises(ValueError): propose([Demand(1,2,3,1,17,('A',))],[],[])
    def test_csv(self):
        self.assertEqual(safe_cell(' =1+1'),"' =1+1")
        self.assertEqual(safe_cell('Salle A'),'Salle A')
    def test_stats(self):
        self.assertEqual(statistics([self.lesson()])['teachers'],{2:60})
