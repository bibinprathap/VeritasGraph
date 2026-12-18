import unittest

import numpy as np
import pandas as pd

from revision import bootstrap, graph_features, split
from revision_data import assemble, iva, select_patients


class RevisionTests(unittest.TestCase):
    def test_time_boundary(self):
        p = pd.DataFrame({'age': [55], 'male': [1], 'y': [0]})
        rows = pd.DataFrame({'id': [0]*5, 'minute': [0, 20, 1440, 1441, -1],
                             'variable': ['HR', 'O2', 'Lab', 'HR', 'Lab'], 'value': [70, 95, 1, 200, 4]})
        a, b = [assemble(p, x, ['HR', 'O2'], ['Lab'], 'HR', 'O2') for x in [rows, rows.iloc[:3]]]
        for key in ['vitals', 'labs', 'observed', 'phenotype']:
            np.testing.assert_equal(getattr(a, key), getattr(b, key))
        self.assertEqual(a.observed.item(), 1)

    def test_eligibility(self):
        p = pd.DataFrame(dict(patientunitstayid=[4, 2, 3, 1], uniquepid=['a','a','b','c'],
                              hospitaldischargestatus='Alive', unitdischargeoffset=[2000, 2000, 1440, 2000],
                              hospitaldischargeoffset=4000, unitvisitnumber=[1, 1, 1, 2]))
        self.assertEqual(select_patients(p).patientunitstayid.tolist(), [2])
        parts = split(np.tile([0, 1], 50), 42)
        np.testing.assert_equal(np.sort(np.concatenate(parts)), np.arange(100))

    def test_comparator(self):
        df = pd.DataFrame({'patientunitstayid': [1, 1, 2, 3], 'apacheversion': ['IV','IVa','IVa','IVa'],
                           'predictedhospitalmortality': [.3, .7, -1, 1.1]})
        np.testing.assert_equal(iva(df, [2, 1, 3, 4]), [np.nan, .7, np.nan, np.nan])
        with self.assertRaises(ValueError):
            iva(pd.concat([df, df]), [1])

    def test_graph_training_only(self):
        x = np.array([[1., 1.], [0., 1.], [1., 1.]])
        a = graph_features(x, [0, 1], 42)[1]
        x[2] = 0
        b = graph_features(x, [0, 1], 42)[1]
        np.testing.assert_allclose(a, [1/np.sqrt(2), 0, 1/np.sqrt(2)])
        np.testing.assert_equal(a[:2], b[:2])

    def test_bootstrap_pairing_and_ties(self):
        y = np.array([0, 1, 0, 1])
        scores = np.array([.1, .4, .5, .7])
        out = bootstrap(y, {'a': scores, 'b': scores, 'perfect': y, 'ties': y*0}, reps=100)
        np.testing.assert_equal(out['a'], out['b'])
        np.testing.assert_equal(out['perfect'], 1.)
        np.testing.assert_equal(out['ties'], .5)