"""Read-only INP projections. Only a complete import may enter the editable store."""

from dataclasses import replace
from functools import cached_property, lru_cache
import re

from ...model import network as n
from ...model._trusted import trusted_scope
from ...model.identity import canonical_key
from ...model.store import RecordCollection
from ...validation._cooperative import checkpointed
from ._fast_read import (
    InputContext, _Document, _EXTRA_WHITESPACE, _HEADER, _decode, _load, _read_text, _values,
)
from .geometry import UnsupportedGeometry, finite_number
from .network import (
    NetworkCodec, _NODE_SECTIONS, _conduit, _junction, _losses, _other_entity, _point,
)
from .regulators import parse_regulator_section


_CANDIDATE = re.compile(r'\[[^\r\n]*')
_BREAK = re.compile(r'\r\n?|\n')
_NETWORK = {
    'swmm:nodes': _NODE_SECTIONS,
    'swmm:links': NetworkCodec.descriptor.ordered_sections - _NODE_SECTIONS,
}
_SIMPLE_NETWORK = {'JUNCTIONS', 'OUTFALLS', 'CONDUITS', 'XSECTIONS',
                   'LOSSES', 'COORDINATES', 'VERTICES'}
_CATCHMENTS = {'SUBCATCHMENTS', 'SUBAREAS', 'INFILTRATION', 'POLYGONS'}
# Some codecs read context from sections owned by other features.
_CONTEXT = {
    'swmm:hydrology': {'OPTIONS', 'STORAGE'},
    'swmm:groundwater': {'OPTIONS'},
    'swmm:inflows': {'POLLUTANTS'},
    'swmm:treatment': {'POLLUTANTS'},
    'swmm:lid': {'SUBCATCHMENTS'},
}


class LazyInput:
    def __init__(self, path, encoding, schema, profile):
        self.text, self.encoding, self.source = _read_text(path, encoding)
        self.context = InputContext(self.source, self.encoding)
        self.schema, self.profile = schema, profile
        bindings = schema.bindings
        self.codecs = {spec.key: codec for _, codec in bindings for spec in codec.collections}
        self.specs = {spec.key: spec for _, codec in bindings for spec in codec.collections}
        self.cross_sections = self.codecs['swmm:links'].cross_sections
        self.parse_section = lru_cache(maxsize=256)(self.cross_sections.parse)
        self.indexes = {}
        self.relations = {}
        self.records = {namespace: {} for namespace in _NETWORK}
        self.needs_anchors = False

    def load(self):
        # A fully accounted-for network can enter the store directly, reusing
        # already requested objects. Opaque rows need the complete document
        # for global anchors. Never reopen a potentially changed file.
        network = (self.names & NetworkCodec.descriptor.sections) - {'POLYGONS'}
        # GUI exports often include empty sections for every hydraulic variant.
        if (network and not self.needs_anchors
                and all(next(self.values(name), None) is None for name in network - _SIMPLE_NETWORK)):
            try:
                result = self._load_simple_network()
            except (ValueError, KeyError, TypeError, IndexError, OverflowError):
                # Use the general decoder for conversion errors and diagnostics.
                result = None
            if result is not None:
                return result
        store = self.schema.new_store()
        context = _load(store, self.schema, self.profile,
                        _Document(self.text, self.encoding, self.source))
        return store, context

    def _load_simple_network(self):
        from ._bulk_network import load_network
        # POLYGONS belong to hydrology here (no STORAGE). Keep any preamble
        # so the standard decoder can detect unclaimed text anywhere.
        remaining = self.names - _SIMPLE_NETWORK
        bulk_catchments = 'SUBCATCHMENTS' in remaining and 'LID_USAGE' not in remaining
        if bulk_catchments:
            remaining -= _CATCHMENTS
        series = None
        if 'TIMESERIES' in remaining:
            from .resources import _inline_clocks
            with trusted_scope():
                series = _inline_clocks(self.values('TIMESERIES'))
            if series is not None:
                remaining.remove('TIMESERIES')
        text = self.text[:self.blocks[0][1]] + self._select(remaining)
        store = self.schema.new_store()
        context = _load(store, self.schema, self.profile, _Document(text, self.encoding, self.source))
        if context.passthrough:
            return None
        if series is not None:
            store._records['swmm:timeseries'] = series
        with trusted_scope():
            if bulk_catchments:
                from ._bulk_hydrology import load_catchments
                if not load_catchments(self, store):
                    return None
            if not load_network(self, store):
                return None
        store._changed()
        return store, context

    @cached_property
    def blocks(self):
        """Only locate headers. Repeated sections retain their file order."""
        headers = []
        for match in checkpointed(_CANDIDATE.finditer(self.text)):
            start = match.start()
            while start and self.text[start - 1] not in '\r\n' and self.text[start - 1].isspace():
                start -= 1
            if start and self.text[start - 1] not in '\r\n':
                continue
            header = _HEADER.fullmatch(match[0].partition(';')[0])
            if header:
                headers.append((header[1].strip().upper(), start, match.end()))
        ends = [start for _, start, _ in headers[1:]] + [len(self.text)]
        return tuple((*header, end) for header, end in zip(headers, ends))

    @cached_property
    def names(self):
        return {name for name, *_ in self.blocks}

    def _select(self, sections):
        parts = []
        previous = None
        for name, start, body, end in self.blocks:
            if name in sections:
                parts.append(self.text[start:end])
            elif previous == 'TRANSECTS' and 'TRANSECTS' in sections:
                # Native transects finalize on a following header, even if
                # that section is outside the requested projection.
                parts.append(self.text[start:body] + '\n')
            previous = name
        return ''.join(parts)

    @cached_property
    def plain(self):
        return not any(c in self.text for c in _EXTRA_WHITESPACE)

    def _tokens(self, data):
        return _values(data, self.plain)

    def values(self, section):
        """Tokenize a complete section once, without building lookup indexes."""
        for name, _, body, end in self.blocks:
            if name == section:
                yield from self.block_values(body, end)

    def block_values(self, body, end):
        text = self.text[body:end]
        if self.plain and text.isascii() and '"' not in text:
            for line in checkpointed(text.splitlines()):
                if ';' in line:
                    line = line.partition(';')[0]
                if values := line.split():
                    yield values
        else:
            for line in checkpointed(text.splitlines() if self.plain else _BREAK.split(text)):
                if values := self._tokens(line.partition(';')[0]):
                    yield values

    def _rows(self, sections):
        for section, _, body, end in self.blocks:
            if section not in sections:
                continue
            text = self.text[body:end]
            plain = self.plain
            for line in checkpointed(text.splitlines() if plain else _BREAK.split(text)):
                data = line.partition(';')[0].strip(' \t')
                if not data:
                    continue
                if plain and data.isascii() and data[0] != '"':
                    name = data.split(None, 1)[0]
                else:
                    name = self._tokens(data)[0]
                yield section, canonical_key(name), name, data

    def _network_index(self, namespace):
        result = {}
        for section, key, name, data in self._rows(_NETWORK[namespace]):
            # Junctions and conduits always have a structured representation.
            # Other variants can be source-only, so establish membership now.
            if section not in ('JUNCTIONS', 'CONDUITS'):
                try:
                    data, _ = _other_entity(section, self._tokens(data))
                except UnsupportedGeometry:
                    self.needs_anchors = True
                    continue
            if key in result:
                # The earlier row must still be converted on a full import.
                self.needs_anchors = True
            result[key] = (name, data)
        return result

    def _feature(self, namespace):
        codec = self.codecs[namespace]
        feature = codec.descriptor.key
        sections = codec.descriptor.sections
        specs = codec.collections
        if feature == 'swmm:resources':
            # Curves, patterns and time series are independent and can be large.
            sections = {namespace.split(':')[1].upper()}
            specs = [spec for spec in specs if spec.key == namespace]
        records = {spec.key: {} for spec in specs}
        if not self.names.isdisjoint(sections) or feature == 'swmm:options':
            sections = sections.union(_CONTEXT.get(feature, ()))
            document = _Document(self._select(sections), self.encoding, self.source)
            output = _decode(codec, document, self.profile)
            for item in checkpointed(output.value.records):
                spec = self.specs[item.collection]
                records[item.collection][canonical_key(spec.key_of(item.value))] = item.value
        self.records.update(records)

    def index(self, namespace):
        if namespace not in self.indexes:
            with trusted_scope():
                if namespace in _NETWORK:
                    index = self._network_index(namespace)
                else:
                    if namespace not in self.records:
                        self._feature(namespace)
                    index = {key: (self.specs[namespace].key_of(value), value)
                             for key, value in checkpointed(self.records[namespace].items())}
            self.indexes[namespace] = index
        return self.indexes[namespace]

    def _groups(self, section):
        if section not in self.relations:
            groups = {}
            for _, owner, _, row in self._rows({section}):
                groups.setdefault(owner, []).append(row)
            self.relations[section] = groups
        return self.relations[section]

    def _node(self, key, row):
        position = None
        for line in self._groups('COORDINATES').get(key, ()):
            position = _point(self._tokens(line))
        if isinstance(row, str):
            return _junction(self._tokens(row), position)
        if isinstance(row, n.Storage) and key in self._groups('POLYGONS'):
            # A subcatchment sharing the storage ID owns its polygon.
            if key not in self._groups('SUBCATCHMENTS'):
                points = tuple(_point(self._tokens(line)) for line in self._groups('POLYGONS')[key])
                row = replace(row, polygon=points)
        return replace(row, position=position) if position is not None else row

    def _link(self, key, row):
        points = self._groups('VERTICES').get(key)
        vertices = tuple(_point(self._tokens(line)) for line in points) if points else ()
        section = None
        if isinstance(row, (str, n.Orifice, n.Weir)):
            for line in self._groups('XSECTIONS').get(key, ()):
                values = self._tokens(line)[1:]
                try:
                    if isinstance(row, str):
                        section = self.parse_section(values)
                    else:
                        section, _ = parse_regulator_section(values, self.cross_sections)
                except UnsupportedGeometry:
                    self.needs_anchors = True
                    continue
        if isinstance(row, str):
            losses = None
            for line in self._groups('LOSSES').get(key, ()):
                losses = _losses(self._tokens(line))
            return _conduit(self._tokens(row), section, losses, vertices)
        if section is not None:
            row = replace(row, section=section)
        return replace(row, vertices=vertices) if vertices else row

    def get(self, spec, key):
        cache = self.records.get(spec.key)
        if cache is not None and key in cache:
            return cache[key]
        _, row = self.index(spec.key)[key]
        if spec.key not in _NETWORK:
            return row
        with trusted_scope():
            record = self._node(key, row) if spec.key == 'swmm:nodes' else self._link(key, row)
        cache[key] = record
        return record

    def conduit_lengths(self):
        result = []
        with trusted_scope():
            for _, row in checkpointed(self.index('swmm:links').values()):
                if isinstance(row, str):
                    values = self._tokens(row)
                    if len(values) < 4:
                        raise ValueError('Conduit requires a length')
                    result.append(finite_number(values[3]))
        return tuple(result)


class LazyCollection(RecordCollection):
    """Retained views follow the model when an edit replaces the read cache."""

    def __init__(self, model, spec):
        self._model = model
        self.spec = spec
        self._diagnostics = model._resolve_diagnostics

    @property
    def _store(self):
        # Inherited mutation methods all pass through this boundary.
        return self._model._store

    def __getitem__(self, key):
        lazy = self._model._lazy_inp
        if lazy is None:
            return super().__getitem__(key)
        return lazy.get(self.spec, canonical_key(key))

    def __iter__(self):
        lazy = self._model._lazy_inp
        if lazy is None:
            return super().__iter__()
        keys = tuple(name for name, _ in checkpointed(lazy.index(self.spec.key).values()))
        return checkpointed(keys)

    def __contains__(self, key):
        lazy = self._model._lazy_inp
        if lazy is None:
            return super().__contains__(key)
        return canonical_key(key) in lazy.index(self.spec.key)

    def __len__(self):
        lazy = self._model._lazy_inp
        return super().__len__() if lazy is None else len(lazy.index(self.spec.key))
