"""Bulk subcatchment decoding must match the trusted document codec."""

from pathlib import Path
import tempfile
import unittest

from easysewer import Model
from easysewer.io.inp._bulk_hydrology import load_catchments
from easysewer.io.inp._fast_read import _Document, _load
from easysewer.model._trusted import trusted_scope
from test_fast_inp import typed


class BulkHydrologyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'catchments.inp'

    def decode(self, rows, options='', *, fallback=False):
        text = options + rows
        self.path.write_text(text, encoding='utf-8')
        source = Model.from_inp(self.path, lazy=True)._lazy_inp
        store = source.schema.new_store()
        _load(store, source.schema, source.profile, _Document(options, 'utf-8', source.source))
        with trusted_scope():
            loaded = load_catchments(source, store)
        actual = store._records['swmm:subcatchments']
        if fallback:
            self.assertFalse(loaded)
            self.assertEqual(actual, {})
            return
        self.assertTrue(loaded)
        expected = source.schema.new_store()
        _load(expected, source.schema, source.profile, _Document(text, 'utf-8', source.source))
        self.assertEqual(typed(actual), typed(expected._records['swmm:subcatchments']))
        return actual

    def test_forward_references_repeated_sections_and_optional_parameters(self):
        records = self.decode("""[POLYGONS]
b 1 2
a 3 4
[SUBAREAS]
B .1 .2 0 0 20 outlet
[SUBCATCHMENTS]
A RG b 1.2345678901234567 50 10 3 -0 Snow
[INFILTRATION]
A 10 2 3 0 0
b 10 2 3 0 0
[SUBCATCHMENTS]
B rg Node 2 45 10 3 0
C rg Node 2 45 10 3 0
[SUBAREAS]
a .1 .2 0 0 20 outlet
B .02 .04 1 2 80 pervious 33
[POLYGONS]
B 5 6 ; later vertex
""")
        self.assertEqual(list(records), ['A', 'B', 'C'])
        self.assertEqual(records['A'].outlet.collection, 'swmm:subcatchments')
        self.assertEqual(records['B'].outlet.collection, 'swmm:nodes')
        self.assertIsNone(records['C'].infiltration)

    def test_project_method_and_per_row_overrides(self):
        self.decode("""[SUBCATCHMENTS]
A RG J 1 10 100 .5 0
B RG J 1 10 100 .5 0
C RG J 1 10 100 .5 0
[INFILTRATION]
A 76 8 7
B 5 1 .25 modified_green_ampt
C 10 2 3 0 HORTON
""", options='[OPTIONS]\nINFILTRATION CURVE_NUMBER\n')

    def test_incomplete_or_ambiguous_batches_do_not_publish_partial_records(self):
        for tail in (
            'a RG J 1 10 100 .5 0\n',
            'B RG J bad 10 100 .5 0\n',
            '[SUBAREAS]\nA 1 2\n',
            '[INFILTRATION]\nA 1 2\n',
            '[POLYGONS]\nMissing 1 2\n',
            '[STORAGE]\nTank 1 5 0 FUNCTIONAL 2 1 50\n[POLYGONS]\nTank 0 1\n',
            '[LID_USAGE]\n',
        ):
            with self.subTest(tail=tail):
                self.decode('[SUBCATCHMENTS]\nA RG J 1 10 100 .5 0\n' + tail, fallback=True)


if __name__ == '__main__':
    unittest.main()
