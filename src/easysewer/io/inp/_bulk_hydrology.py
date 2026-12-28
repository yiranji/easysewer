"""Assemble trusted subcatchments without building a document or source bindings."""

from ...model.hydrology import Subareas, Subcatchment
from ...model.identity import Ref, canonical_key
from ...model.options import get_options
from ...model.values import Point
from ...validation._cooperative import checkpointed
from .hydrology import parse_infiltration


def load_catchments(source, store) -> bool:
    """Publish only complete batches. Leave ambiguous rows to the full codecs."""
    # Storage can own polygons and LID drains use catchment names to resolve IDs.
    if 'LID_USAGE' in source.names:
        return False
    try:
        if 'STORAGE' in source.names and next(iter(source.values('STORAGE')), None) is not None:
            return False
        records = _decode(source, get_options(store))
    except (ValueError, OverflowError):
        return False  # The document reader supplies the usual conversion errors.
    if records is None:
        return False
    store._records['swmm:subcatchments'] = records
    return True


def _decode(source, options):
    # Primary declarations determine iteration order and allow forward outlets.
    declarations = {}
    for row in source.values('SUBCATCHMENTS'):
        key = canonical_key(row[0])
        if len(row) not in (8, 9) or key in declarations:
            return None
        declarations[key] = row

    # Repeated parameter sets are immutable and can be shared within this file.
    subareas, infiltration, polygons = {}, {}, {}
    area_cache, infiltration_cache = {}, {}
    for row in source.values('SUBAREAS'):
        key = canonical_key(row[0])
        if key not in declarations or len(row) not in (7, 8):
            return None
        tokens = tuple(row[1:])
        if tokens not in area_cache:
            area_cache[tokens] = Subareas(
                impervious_roughness=float(row[1]), pervious_roughness=float(row[2]),
                impervious_storage=float(row[3]), pervious_storage=float(row[4]),
                zero_storage_percent=float(row[5]), route_to=row[6].upper(),
                routed_percent=float(row[7]) if len(row) == 8 else None)
        subareas[key] = area_cache[tokens]
    for row in source.values('INFILTRATION'):
        key = canonical_key(row[0])
        if key not in declarations:
            return None
        tokens = tuple(row[1:])
        if tokens not in infiltration_cache:
            infiltration_cache[tokens] = parse_infiltration(row, options, source.profile)[0]
        infiltration[key] = infiltration_cache[tokens]
    for row in source.values('POLYGONS'):
        key = canonical_key(row[0])
        if key not in declarations or len(row) < 3:
            return None
        polygons.setdefault(key, []).append(Point(x=float(row[1]), y=float(row[2])))

    records, gages = {}, {}
    for key, row in checkpointed(declarations.items()):
        if row[1] not in gages:
            gages[row[1]] = Ref(collection='swmm:raingages', key=row[1])
        namespace = 'swmm:subcatchments' if canonical_key(row[2]) in declarations else 'swmm:nodes'
        records[key] = Subcatchment(
            id=row[0], rain_gage=gages[row[1]], outlet=Ref(collection=namespace, key=row[2]),
            area=float(row[3]), impervious_percent=float(row[4]), width=float(row[5]),
            slope=float(row[6]), curb_length=float(row[7]),
            snowpack=Ref(collection='swmm:snowpacks', key=row[8]) if len(row) == 9 else None,
            subareas=subareas.get(key), infiltration=infiltration.get(key),
            polygon=tuple(polygons.get(key, ())))
    return records
