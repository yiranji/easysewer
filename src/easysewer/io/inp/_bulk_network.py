"""Assemble a complete trusted network directly from its section blocks."""

from dataclasses import replace

from ...model.identity import Ref, canonical_key
from ...model.network import Conduit, Junction
from ...model.values import Offset
from .network import _losses, _outfall, _point


def _junction(row, point):
    # Trusted import only. Populate each frozen record once before publishing
    # it. Keys are fixed by the model, never taken from input field names.
    size = len(row)
    if not 2 <= size <= 6:
        raise ValueError('Invalid junction field count')
    record = object.__new__(Junction)
    fields = record.__dict__
    fields['id'] = row[0]
    fields['elevation'] = float(row[1])
    fields['position'] = point
    fields['max_depth'] = float(row[2]) if size > 2 else None
    fields['initial_depth'] = float(row[3]) if size > 3 else None
    fields['surcharge_depth'] = float(row[4]) if size > 4 else None
    fields['ponded_area'] = float(row[5]) if size > 5 else None
    return record


def _conduit(row, section, loss, points, refs):
    size = len(row)
    if not 7 <= size <= 9:
        raise ValueError('Invalid conduit field count')
    # Keep each original spelling, including the case used in references.
    inlet, outlet = row[1], row[2]
    if inlet not in refs:
        refs[inlet] = Ref(collection='swmm:nodes', key=inlet)
    if outlet not in refs:
        refs[outlet] = Ref(collection='swmm:nodes', key=outlet)
    record = object.__new__(Conduit)
    fields = record.__dict__
    fields['id'] = row[0]
    fields['inlet'] = refs[inlet]
    fields['outlet'] = refs[outlet]
    fields['vertices'] = points
    fields['length'] = float(row[3])
    fields['roughness'] = float(row[4])
    fields['inlet_offset'] = Offset.NODE_INVERT if row[5] == '*' else float(row[5])
    fields['outlet_offset'] = Offset.NODE_INVERT if row[6] == '*' else float(row[6])
    fields['initial_flow'] = float(row[7]) if size > 7 else None
    fields['maximum_flow'] = float(row[8]) if size > 8 else None
    fields['section'] = section
    fields['losses'] = loss
    return record


def load_network(source, store):
    """Return False for unclaimed records requiring the source anchor pass."""
    nodes = store._records['swmm:nodes']
    cached = source.records['swmm:nodes']
    positions = {canonical_key(v[0]): _point(v) for v in source.values('COORDINATES')}
    # Node declarations of different kinds may occur in any order, including
    # across repeated sections. Match the insertion order of the general reader.
    for name, _, body, end in source.blocks:
        if name not in ('JUNCTIONS', 'OUTFALLS'):
            continue
        for v in source.block_values(body, end):
            key = canonical_key(v[0])
            if key in nodes:
                return False
            point = positions.pop(key, None)
            if key in cached:
                nodes[key] = cached[key]
            elif name == 'JUNCTIONS':
                nodes[key] = _junction(v, point)
            else:
                record = _outfall(v)
                nodes[key] = replace(record, position=point) if point else record
    if positions:
        return False

    links = store._records['swmm:links']
    cached = source.records['swmm:links']
    parse = source.parse_section
    sections = {canonical_key(v[0]): parse(tuple(v[1:])) for v in source.values('XSECTIONS')}
    losses = {canonical_key(v[0]): _losses(v) for v in source.values('LOSSES')}
    vertices, refs = {}, {}
    for v in source.values('VERTICES'):
        vertices.setdefault(canonical_key(v[0]), []).append(_point(v))
    for v in source.values('CONDUITS'):
        key = canonical_key(v[0])
        if key in links:
            return False
        section = sections.pop(key, None)
        loss = losses.pop(key, None) if losses else None
        points = tuple(vertices.pop(key, ())) if vertices else ()
        links[key] = cached[key] if key in cached else _conduit(v, section, loss, points, refs)
    return not (sections or losses or vertices)
