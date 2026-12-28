"""Bulk imports must be interchangeable with the general trusted decoder."""

from dataclasses import FrozenInstanceError, fields
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from easysewer import Model
from easysewer.io.inp._fast_read import read_into
from easysewer.model._trusted import active
from test_fast_inp import HYDROLOGY, NETWORK, parameters
from test_fast_inp_network import INTERLEAVED
from test_lazy_inp import MIXED


class BulkInputTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'network.inp'

    def compare(self, text):
        self.path.write_bytes(text.encode('utf-8-sig'))
        expected = read_into(Model(), self.path)
        for lazy in (False, True):
            model = Model.from_inp(self.path, lazy=lazy).materialize()
            self.assertTrue(model.is_materialized)
            self.assertEqual(parameters(model), parameters(expected))
            self.assertEqual(model._input_context, expected._input_context)
            self.assertFalse(active())
        return model

    def test_batch_populates_every_frozen_field_including_defaults(self):
        for text in (INTERLEAVED, NETWORK, HYDROLOGY,
                     '[JUNCTIONS]\na -0\nb 0.1 2 1\n[CONDUITS]\nP A a 2 .1 * 0\n'):
            model = self.compare(text)
            for record in (*model.nodes.values(), *model.links.values()):
                self.assertEqual(set(vars(record)), {f.name for f in fields(record)})
                with self.assertRaises(FrozenInstanceError):
                    record.id = 'new'

    def test_order_case_lexing_and_empty_gui_sections(self):
        model = self.compare('[STORAGE]\r[WEIRS]\r;[PUMPS]\r'
                             '[COORDINATES]\r"井a" 1 2\r[OUTFALLS]\rO 1 FREE\r'
                             '[JUNCTIONS]\r井A 3 ; note\rX\u00a0Y 2\r'
                             '[CONDUITS]\r"管A" "井a" x\u00a0y 15 .1 0 0\r'
                             'B X\u00a0Y O 5 .02 0 *\r[VERTICES]\r管a 2 4')
        self.assertEqual(list(model.nodes), ['O', '井A', 'X\u00a0Y'])
        self.assertEqual(model.links['管a'].outlet.key, 'x\u00a0y')
        self.assertEqual(model.links['B'].inlet.key, 'X\u00a0Y')

    def test_full_load_does_not_build_lazy_lookup_indexes(self):
        with patch('easysewer.io.inp._lazy.LazyInput.index', side_effect=AssertionError):
            model = self.compare(NETWORK)
            self.assertEqual(model.links['p'].inlet.key, 'J')

    def test_cached_objects_reused_without_changing_declaration_order(self):
        self.path.write_text(INTERLEAVED, encoding='utf-8')
        model = Model.from_inp(self.path, lazy=True)
        link, node = model.links['b'], model.nodes['down']
        model.materialize()
        self.assertIs(model.links['B'], link)
        self.assertIs(model.nodes['DOWN'], node)
        self.assertEqual(parameters(model), parameters(read_into(Model(), self.path)))

    def test_series_clock_cache_keeps_calendar_and_file_semantics(self):
        for series in ('X 0:00 2\ny 0:00 -0\n[TIMESERIES]\nx 1:00 4\n',
                       'X 1/1/2020 0:01 2\nx 0:02 3\n',
                       'X 0:00 2 1:00 3\nY FILE "data file.dat"\n'):
            self.compare(NETWORK + '[TIMESERIES]\n' + series)

    def test_opaque_unsupported_or_mixed_rows_preserve_anchors(self):
        for extra in ('[XSECTIONS]\nP FUTURE 1 2\n', '[JUNCTIONS]\nj 2\n',
                      '[COORDINATES]\nUnknown 0 0\n', '[OTHER]\nJ layout\n'):
            self.compare(NETWORK + extra)
        self.compare(MIXED)

    def test_malformed_late_row_cannot_publish_staged_data(self):
        for extra in ('[TIMESERIES]\nX 0:00 bad\n', '[CONDUITS]\nC J O 1 .02 0 0 bad\n',
                      '[JUNCTIONS]\nBad 1 2 3 4 5 6\n'):
            self.path.write_text(HYDROLOGY + extra, encoding='utf-8')
            model = Model.from_inp(self.path, lazy=True)
            with self.assertRaises(ValueError):
                model.materialize()
            self.assertFalse(model.is_materialized)
            self.assertEqual(model.links['P'].inlet.key, 'J')
            self.assertFalse(active())

    def test_value_iterator_uses_original_order_and_live_records(self):
        model = self.compare(NETWORK)
        view = model.nodes.values()
        it = iter(view)
        self.assertEqual(next(it).id, 'J')
        model.nodes.move('O', before='J')
        model.nodes.update('O', elevation=8.25)
        self.assertEqual(next(it).elevation, 8.25)
        self.assertEqual([n.id for n in view], ['O', 'J'])


if __name__ == '__main__':
    unittest.main()
