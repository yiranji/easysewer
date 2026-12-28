"""Untracked records need no origin entry, even in a mixed editable graph."""

from pathlib import Path
import tempfile
import unittest

from easysewer import Model
from easysewer.model import Ref
from easysewer.model.inflows import DryWeatherFlow
from easysewer.model.network import Junction


def node(key):
    return Ref(collection='swmm:nodes', key=key)


def flow(key):
    return Ref(collection='swmm:dwf', key=(key, 'FLOW'))


class SparseOriginTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'network.inp'
        self.path.write_bytes(b'[JUNCTIONS]\nj 1 2\nK 0\n[DWF]\nj FLOW 0.2\n')

    def test_untracked_lookups_never_populate_the_ledger(self):
        eager = Model.from_inp(self.path)
        lazy = Model.from_inp(self.path, lazy=True)
        self.assertEqual(lazy.nodes['j'], eager.nodes['J'])
        restored = Model.from_json_document(eager.to_json_document())
        for model in (eager, lazy.materialize(), restored):
            self.assertEqual(model.provenance(node('J')).kind, 'untracked')
            self.assertEqual(model.provenance(flow('J')).kind, 'untracked')
            with self.assertRaises(KeyError):
                model._store._origin(node('absent'))
            self.assertFalse(model._store._origins)

    def test_rename_preserves_explicit_and_implicit_derived_keys(self):
        model = Model.from_inp(self.path)
        model.dwf.add(DryWeatherFlow(node=node('K'), baseline=.3))
        model.nodes.update('J', elevation=4)
        model.nodes.rename('j', 'First')
        model.nodes.rename('k', 'Second')
        self.assertEqual(model.provenance(node('first')).kind, 'untracked')
        self.assertEqual(model.provenance(flow('first')).kind, 'untracked')
        self.assertEqual(model.provenance(flow('second')).kind, 'created')
        self.assertEqual(set(model._store._origins), {flow('SECOND')})
        with self.assertRaises(KeyError):
            model._store._origin(flow('K'))

    def test_recreation_copy_and_rollback_keep_creation_status_isolated(self):
        model = Model.from_inp(self.path)
        model.nodes.add(Junction(id='Added', elevation=3))
        clone = model.copy()
        with self.assertRaisesRegex(RuntimeError, 'abort'):
            with clone.transaction():
                clone.nodes.remove('j', cascade=True)
                clone.nodes.add(Junction(id='J', elevation=9))
                clone.nodes.rename('Added', 'Changed')
                self.assertEqual(clone.provenance(node('J')).kind, 'created')
                self.assertEqual(clone.provenance(node('Changed')).kind, 'created')
                raise RuntimeError('abort')
        self.assertEqual(clone.provenance(node('J')).kind, 'untracked')
        self.assertEqual(clone.provenance(flow('J')).kind, 'untracked')
        self.assertEqual(set(clone._store._origins), {node('ADDED')})
        clone.nodes.remove('Added')
        self.assertFalse(clone._store._origins)
        self.assertEqual(model.provenance(node('Added')).kind, 'created')
