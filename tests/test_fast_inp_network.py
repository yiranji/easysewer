"""Network parameter parity between trusted and checked INP readers."""

from pathlib import Path
import tempfile
import unittest

from easysewer import Model
from easysewer.validation import ValidationError
from test_fast_inp import parameters
from test_native_v2_network import CASES, NETWORK, RESOURCES


INTERLEAVED = """[OPTIONS]
LINK_OFFSETS ELEVATION
[COORDINATES]
down 10 20
uP -0.0 1.125
[VERTICES]
B 11 22
a 2 3
[XSECTIONS]
b ARCH 99 88 3 0 2 4
A circular 1.25 0 0 0 2e0 1
[LOSSES]
A .125 .25 .5 yEs .0625
b .75 .125 .25
[CONDUITS]
A UP dOwn 1.2e2 .013 * 9.125 .25 3.25
B DOWN out 90 .012 9.125 *
[OUTFALLS]
Out 8 FIXED 8.625 YES
[JUNCTIONS]
Up 10.25 7 .125 1.75 8.25
Down 9
[VERTICES]
A 4 5
b 12 23
[COORDINATES]
Down 11 21
out 13 24
"""


class FastInpNetworkTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'network.inp'

    def assert_matches_strict(self, text):
        self.path.write_text(text, encoding='utf-8')
        checked = Model.from_inp(self.path, strict=True)
        fast = Model.from_inp(self.path)
        self.assertEqual(parameters(fast), parameters(checked))
        return fast

    def test_all_conduit_shapes_match_checked_parameters(self):
        for kind, dimensions in CASES.items():
            with self.subTest(shape=kind):
                text = NETWORK.format(shape=f'{kind} {dimensions}') + RESOURCES.get(kind, '')
                model = self.assert_matches_strict(text)
                self.assertEqual(model.links['P'].section.geometry.kind, kind)

    def test_forward_relations_and_optional_fields_keep_order_and_spelling(self):
        model = self.assert_matches_strict(INTERLEAVED)
        self.assertEqual(list(model.nodes), ['Out', 'Up', 'Down'])
        self.assertEqual(model.links['A'].outlet.key, 'dOwn')
        self.assertEqual(model.nodes['Down'].position.x, 11)
        self.assertEqual([p.x for p in model.links['B'].vertices], [11, 12])

    def test_malformed_network_rows_raise_instead_of_returning_partial_models(self):
        for original, invalid in (
            ('9.125 *', '9.125'),
            ('A 4 5', 'A 4'),
            ('circular 1.25 0', 'circular 1.25 bad'),
            ('2e0 1', '2e0 1.5'),
        ):
            with self.subTest(invalid=invalid):
                self.path.write_text(INTERLEAVED.replace(original, invalid), encoding='utf-8')
                with self.assertRaises(ValueError):
                    Model.from_inp(self.path)
                with self.assertRaises(ValidationError):
                    Model.from_inp(self.path, strict=True)

    def test_unrecognized_shape_and_orphan_vertex_survive_export_once(self):
        text = INTERLEAVED.replace('circular', 'FUTURE').replace('b 12 23', 'Unknown 12 23')
        self.path.write_text(text, encoding='utf-8')
        model = Model.from_inp(self.path)
        self.assertIsNone(model.links['A'].section)
        self.assertEqual(len(model.links['B'].vertices), 1)
        output = self.path.with_name('export.inp')
        model.to_inp(output)
        rows = output.read_text(encoding='utf-8').splitlines()
        self.assertEqual(rows.count('A FUTURE 1.25 0 0 0 2e0 1'), 1)
        self.assertEqual(rows.count('Unknown 12 23'), 1)
        self.assertEqual(parameters(Model.from_inp(output)), parameters(model))

    def test_storage_and_catchment_polygons_preserve_order_and_ownership(self):
        text = """[POLYGONS]
Tank 0 1
S 2 3
[STORAGE]
Tank 10 5 1 FUNCTIONAL 2 1.7 50
[RAINGAGES]
RG INTENSITY 0:05 1 TIMESERIES Rain
[SUBCATCHMENTS]
S RG Tank 1 10 100 0.5 0
[SUBAREAS]
S .01 .1 0 0 25 OUTLET
[INFILTRATION]
S 25 5 4 7 0
[TIMESERIES]
Rain 0:00 0
Rain 0:05 5
[POLYGONS]
tank 4 5
s 6 7
Tank 8 9
S 10 11
"""
        model = self.assert_matches_strict(text)
        self.assertEqual([p.x for p in model.nodes["Tank"].polygon], [0, 4, 8])
        self.assertEqual([p.x for p in model.subcatchments["S"].polygon], [2, 6, 10])

    def test_absent_sections_keep_default_options_and_feature_dependencies(self):
        model = self.assert_matches_strict("[REPORT]\nNODES ALL\nLINKS ALL\n")
        self.assertTrue(model.collection("swmm:options"))
        self.assertTrue(model.collection("swmm:report"))


if __name__ == '__main__':
    unittest.main()
