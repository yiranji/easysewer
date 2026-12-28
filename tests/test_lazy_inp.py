"""Opt-in lazy INP reads expose live collections backed by an input snapshot."""

import codecs
from pathlib import Path
import tempfile
import unittest

from easysewer import Model
from easysewer.io.inp.network import default_schema
from easysewer.model._trusted import active
from easysewer.schema import FeatureDescriptor
from easysewer.validation import ValidationError
from test_fast_inp import CONTROLS, HYDROLOGY, NETWORK, RESOURCES, parameters, typed
from test_model_extensions import SensorCodec


MIXED = """[ Coordinates ] ; mixed case
"井A" 1 2
[Vertices]
p 2 4
[Polygons]
S 3 4
[JUNCTIONS]
"井a" 8 4
[Storage]
S 7 5 1 FUNCTIONAL 2 1.7 50
[JUNCTIONS]
é\u00a0B 6 3
[Outfalls]
O 4 NORMAL NO
[XSECTIONS]
Gate CIRCULAR 1 0 0 0
P RECT_OPEN 2 3 1 0 2
[Orifices]
gate S é\u00a0b SIDE 0.2 .6 YES
[Conduits]
P "井A" s 42 .013 0 0
[Pumps]
M é\u00a0b O * ON
[Vertices]
P 3 5
[POLYGONS]
s 4 5
[Coordinates]
井a 9 8"""


class LazyInpTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'network.inp'

    def source(self, text=NETWORK, encoding='utf-8'):
        self.path.write_bytes(text.encode(encoding))
        return self.path

    def test_lazy_is_opt_in_and_excludes_checked_and_extension_imports(self):
        path = self.source()
        eager = Model.from_inp(path)
        checked = Model.from_inp(path, strict=True)
        self.assertTrue(eager.is_materialized)
        self.assertTrue(checked.is_materialized)
        self.assertIsNone(eager.document)
        self.assertEqual(checked.document.text, NETWORK)
        self.assertIs(eager.materialize(), eager)
        schema = default_schema()
        schema.register(FeatureDescriptor(key='test:sensors', sections={'SENSORS'}), SensorCodec())
        for kwargs in ({'strict': True}, {'schema': schema}):
            with self.subTest(option=next(iter(kwargs))), self.assertRaises(ValueError):
                Model.from_inp(path, lazy=True, **kwargs)

    def test_snapshot_survives_source_changes_between_lookups(self):
        path = self.source(HYDROLOGY)
        expected = Model.from_inp(path)
        model = Model.from_inp(path, lazy=True)
        self.assertIsInstance(model, Model)
        self.assertEqual(model.source_path, str(path.resolve()))
        self.assertIsNone(model.document)
        self.assertFalse(model.is_materialized)
        path.write_text('[JUNCTIONS]\nJ 900\n', encoding='utf-8')
        self.assertEqual(model.nodes['J'], expected.nodes['J'])
        path.unlink()
        self.assertEqual(model.links['P'], expected.links['P'])
        self.assertFalse(model.is_materialized)
        self.assertIs(model.materialize(), model)
        self.assertTrue(model.is_materialized)
        self.assertEqual(parameters(model), parameters(expected))

    def test_mixed_network_lookups_preserve_order_identity_and_relation_ownership(self):
        path = self.source(MIXED, 'utf-8-sig')
        expected = Model.from_inp(path)
        model = Model.from_inp(path, lazy=True)
        nodes, links = model.nodes, model.collection('swmm:links')
        self.assertEqual(len(nodes), 4)
        self.assertEqual(list(nodes), ['井a', 'S', 'é\u00a0B', 'O'])
        self.assertEqual(list(links.keys()), ['gate', 'P', 'M'])
        self.assertIn('é\u00a0b', nodes)
        self.assertNotIn('É\u00a0b', nodes)
        with self.assertRaises(KeyError):
            links['missing']
        node, link = nodes['井A'], links['p']
        self.assertIs(node, model.nodes['井a'])
        self.assertIs(link, model.links.get('P'))
        self.assertFalse(model.is_materialized)
        for actual, baseline in ((nodes, expected.nodes), (links, expected.links)):
            values = tuple(actual.values())
            self.assertEqual(typed(values), typed(tuple(baseline.values())))
            for value in values:
                self.assertIs(value, actual[value.id])
        self.assertFalse(model.is_materialized)
        self.assertEqual(parameters(model.materialize()), parameters(expected))

    def test_invalid_row_fails_only_on_demand_and_cannot_publish_a_partial_model(self):
        text = NETWORK + '[JUNCTIONS]\nBroken bad 3\n[CONDUITS]\nBad J O bad .01 0 0\n'
        model = Model.from_inp(self.source(text), lazy=True)
        self.assertEqual(list(model.nodes), ['J', 'O', 'Broken'])
        self.assertEqual(list(model.links), ['P', 'Bad'])
        self.assertEqual(model.nodes['J'].elevation, 10)
        self.assertEqual(model.links['P'].section.geometry.diameter, 1)
        for rows, key in ((model.nodes, 'Broken'), (model.links, 'Bad')):
            with self.assertRaises(ValueError):
                rows[key]
            self.assertFalse(active())
        with self.assertRaises(ValueError):
            model.materialize()
        self.assertFalse(model.is_materialized)
        self.assertEqual(model.nodes['O'].elevation, 9)
        self.assertFalse(active())

    def test_conduit_lengths_skip_regulators_and_follow_edits(self):
        path = self.source(MIXED + '\n[CONDUITS]\nB S O 1.25e2 .02 0 0\n'
                                   '[XSECTIONS]\nB CIRCULAR 1 0 0 0\n')
        model = Model.from_inp(path, lazy=True)
        self.assertEqual(model.conduit_lengths(), (42.0, 125.0))
        self.assertEqual(model.conduit_lengths(), Model.from_inp(path).conduit_lengths())
        self.assertFalse(model.is_materialized)
        model.links.update('B', length=12.5)
        self.assertTrue(model.is_materialized)
        self.assertEqual(model.conduit_lengths(), (42.0, 12.5))

    def test_held_collections_materialize_on_edit_and_stay_live(self):
        model = Model.from_inp(self.source(HYDROLOGY), lazy=True)
        nodes, links = model.nodes, model.links
        self.assertEqual(links['P'].inlet.key, 'J')
        self.assertFalse(model.is_materialized)
        nodes.rename('J', 'New')
        self.assertTrue(model.is_materialized)
        self.assertEqual(links['P'].inlet.key, 'New')
        self.assertEqual(model.subcatchments['S'].outlet.key, 'New')
        links.update('P', length=45.125)
        output = self.path.with_name('edited.inp')
        model.to_inp(output)
        self.assertEqual(parameters(Model.from_inp(output)), parameters(model))
        self.assertEqual(model.links['P'].length, 45.125)

    def test_simple_materialization_reuses_already_read_records_in_file_order(self):
        model = Model.from_inp(self.source(), lazy=True)
        outfall, link = model.nodes['O'], model.links['P']
        model.materialize()
        self.assertIs(model.nodes['O'], outfall)
        self.assertIs(model.links['P'], link)
        self.assertEqual(list(model.nodes), ['J', 'O'])

    def test_length_projection_defers_other_fields_and_matches_trusted_numbers(self):
        path = self.source('[CONDUITS]\nX A B 1_000 invalid 0 0\n')
        model = Model.from_inp(path, lazy=True)
        self.assertEqual(model.conduit_lengths(), (1000.0,))
        self.assertFalse(active())
        self.assertIn('X', model.links)
        with self.assertRaises(ValueError):
            model.links['X']

    def test_transects_finalize_only_when_next_header_is_present(self):
        transect = ('[TRANSECTS]\nNC .1 .2 .4\nX1 T 3 0 10 0 0 4 1 0\n'
                    'GR 3 0 1 5 3 10\nNC 0 0 0\n')
        for suffix in ('', '[JUNCTIONS]\nJ 1\n', '[OPTIONS]\nFLOW_UNITS CMS\n'):
            path = self.source(transect + suffix)
            model = Model.from_inp(path, lazy=True)
            expected = Model.from_inp(path).transects['T']
            self.assertEqual(model.transects['T'], expected)
            self.assertEqual(model.materialize().transects['T'], expected)

    def test_reentrant_checkpoint_edit_survives_materialization(self):
        model = Model.from_inp(self.source(), lazy=True)
        calls = 0

        def edit():
            nonlocal calls
            calls += 1
            if calls == 3:
                model.nodes.update('J', elevation=9.5)

        model.to_document(checkpoint=edit)
        self.assertEqual(model.nodes['J'].elevation, 9.5)

    def test_unclaimed_or_duplicate_network_rows_use_complete_anchors(self):
        for extra in ('[XSECTIONS]\nP UNKNOWN 1\n', '[COORDINATES]\nGhost 1 2\n',
                      '[JUNCTIONS]\nj 11 3\n', '[OUTFALLS]\nX 8 UNKNOWN\n'):
            with self.subTest(extra=extra):
                path = self.source(NETWORK + extra)
                expected = Model.from_inp(path)
                model = Model.from_inp(path, lazy=True)
                self.assertEqual(model.links['P'], expected.links['P'])
                self.assertEqual(parameters(model.materialize()), parameters(expected))
                self.assertEqual(model._input_context, expected._input_context)

    def test_transaction_rollback_restores_previously_unread_records(self):
        model = Model.from_inp(self.source(CONTROLS), lazy=True)
        nodes = model.nodes
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with model.transaction():
                nodes.rename('J', 'Temporary')
                model.links.update('P', length=1.0)
                raise RuntimeError('rollback')
        self.assertIn('J', nodes)
        self.assertNotIn('Temporary', nodes)
        self.assertEqual(parameters(model.materialize()), parameters(Model.from_inp(self.path)))

    def test_non_network_features_match_default_before_and_after_materialization(self):
        for text, name in ((RESOURCES, 'timeseries'), (HYDROLOGY, 'subcatchments'),
                           (CONTROLS, 'controls')):
            with self.subTest(collection=name):
                path = self.source(text)
                expected = Model.from_inp(path)
                model = Model.from_inp(path, lazy=True)
                records = tuple(getattr(model, name).values())
                self.assertTrue(records)
                self.assertEqual(typed(records), typed(tuple(getattr(expected, name).values())))
                self.assertEqual(model.options, expected.options)
                self.assertEqual(model.report, expected.report)
                self.assertEqual(parameters(model.materialize()), parameters(expected))
                self.assertIs(model.materialize(), model)

    def test_unread_opaque_rows_block_unsafe_rename(self):
        model = Model.from_inp(self.source(NETWORK + '[FUTURE]\nJ custom-data\n'), lazy=True)
        with self.assertRaises(ValidationError):
            model.nodes.rename('J', 'Moved')
        self.assertEqual(model.links['P'].inlet.key, 'J')

    def test_validation_checks_references_in_unread_features(self):
        path = self.source(HYDROLOGY.replace('S RG J', 'S RG Absent'))
        model = Model.from_inp(path, lazy=True)
        self.assertEqual(model.nodes['J'].elevation, 10)
        errors = model.validate().errors
        self.assertIn('model.unresolved_reference', {error.code for error in errors})
        self.assertEqual(errors, Model.from_inp(path).validate().errors)

    def test_export_includes_unread_controls_opaque_rows_and_input_encoding(self):
        path = self.source(CONTROLS + '[FUTURE]\nJ custom-data\n', 'utf-8-sig')
        model = Model.from_inp(path, lazy=True)
        self.assertEqual(list(model.links), ['P'])
        output = path.with_name('complete.inp')
        model.to_inp(output)
        self.assertTrue(output.read_bytes().startswith(codecs.BOM_UTF8))
        self.assertIn('J custom-data', output.read_text(encoding='utf-8-sig'))
        self.assertEqual(parameters(Model.from_inp(output)), parameters(Model.from_inp(path)))


if __name__ == '__main__':
    unittest.main()
