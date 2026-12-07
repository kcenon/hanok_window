"""Nominal DXF geometry validation against expectations rebuilt from parameters."""
from __future__ import annotations

from collections import Counter, defaultdict
import itertools
import json
import math
from shapely.affinity import affine_transform, translate
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from . import output_formats
from .cad_helpers import entity_polygon, meta
from .design import REFERENCE_VIEWS, TOL, hardware_records
from .generate_spec import bar_offsets, build as build_spec, group_name
from .machining_checks import measure_machining
from .numeric_policy import (ARC_CHORD_TOL_MM, AREA_TOL_MM2, POLICY_VERSION,
                             RATIO_TOL, VOLUME_TOL_MM3, close,
                             coordinates_match, geometry_matches,
                             policy_record, polyline_arcs)
from .. import formats


class ValidationError(AssertionError):
    def __init__(self, phase, checks):
        self.report = dict(status='FAIL_NOMINAL_DXF_GEOMETRY', phase=phase, checks=checks,
                           failed_checks=[q['name'] for q in checks if q['status'] == 'FAIL'])
        super().__init__('DXF validation failed: ' + ', '.join(self.report['failed_checks']))


def validate(cfg, doc, phase, spec_path=None, ai_path=None, *, export_paths=None, expected_spec=None):
    """Inspect actual DXF geometry against expectations rebuilt from the parameters.

    The generator reaches pocket coordinates by intersecting assembled members
    and mapping the overlap back through each part's affine. The formula check
    below reaches them from the bar spacing instead, so a mistake in either path
    shows up as a disagreement rather than as a shared assumption.
    """
    checks = []; errors = []; ents = list(doc.modelspace())
    check = check_recorder(check_expectations(cfg), checks, errors)
    # The report lists checks in call order, so the sections run in this order
    # and each check stays in its place even where it would fit another section.
    (rawparts, pockets, dogs, partents, count, mach, geom, partgeo,
     pairs, gap, margin) = check_parts_and_board(cfg, check, ents)
    byjoint, by_pair, machining = check_pockets_and_dogbones(cfg, check, rawparts, pockets, dogs, partents, geom, partgeo)
    check_layers_units_and_labels(cfg, check, doc, ents, mach, partents)
    ap, assembled = check_joint_pairs_and_solids(cfg, check, rawparts, pockets, dogs, partents, geom, partgeo, pairs, by_pair)
    check_assembly_dimensions(cfg, check, partents, ap)
    check_references(cfg, check, ents, mach, pockets, count, byjoint, ap, assembled)
    # Keep the old positional/keyword AI override; new formats use the shared mapping.
    paths = dict(export_paths or {})
    if ai_path is not None:
        paths[output_formats.AI.filename] = ai_path
    check_exports(cfg, check, doc, paths)
    check_metadata(cfg, check, doc, spec_path, expected_spec=expected_spec)
    if errors:
        raise ValidationError(phase, checks)
    return dict(status='PASS_NOMINAL_DXF_GEOMETRY', phase=phase, saved_dxf_reread=phase == 'READ_BACK_FROM_SAVED_DXF',
                revision=cfg.PARAMS['revision'], checks_passed=len(checks), checks=checks,
                numeric_policy=policy_record(), manufacturing_assessment=machining['manufacturing_assessment'],
                parts_total=cfg.NPART, part_counts=dict(count),
                nominal_pockets_total=len(pockets), pocket_counts=dict(byjoint), dogbone_reliefs_total=len(dogs),
                machining_profiles_total=len(mach), mated_joints_total=len(by_pair),
                minimum_part_gap_mm=gap, minimum_board_margin_mm=margin,
                nesting_bounds_mm=list(unary_union(list(partgeo.values())).bounds),
                lattice_per_leaf=dict(vertical=cfg.NV, horizontal=cfg.NH, crossings=cfg.D['crossings_total'] // cfg.NLEAF),
                overall_width_height_mm=[cfg.W, cfg.H], leaf_width_height_mm=[cfg.LW, cfg.LH], board_mm=[cfg.BL, cfg.BWD, cfg.BT],
                physical_fabrication_validated=False, visual_inspection_status='PENDING',
                pending=['Actual hinges, screws, load capacity and swing interference',
                         'Rear backing, mounting, picture protection and fastener clearance',
                         'Stock species, grain integrity, thickness, moisture and movement',
                         'Fit coupons and nominal zero-clearance joint tolerances',
                         'CAM pocket union, open-edge overrun and cutter compensation',
                         'Workholding, tabs/onion skin, feeds/speeds and final manufacturing approval'])


def check_expectations(cfg):
    """Expected value of each check that reports a measured value, by check name."""
    return {
        'unique_part_ids_and_total': cfg.NPART, 'board_boundary': dict(count=1, bounds=[0, 0, cfg.BL, cfg.BWD]),
        'minimum_nesting_gap': cfg.PGAP, 'minimum_board_edge_margin': cfg.MARGIN,
        'total_base_pockets': cfg.NPOCKT, 'S01_J4_seats_each': cfg.NH, 'S02_J4_seats_each': cfg.NV,
        'lattice_bars_per_leaf': [cfg.NV, cfg.NH], 'corner_reliefs': dict(count=cfg.NDOG, radius_mm=cfg.R),
        'half_lap_depth': dict(retained_front=cfg.THK / 2, retained_back=cfg.THK / 2, stock=cfg.THK),
        'frame_geometry': dict(bounds=[0, 0, cfg.W, cfg.H], area_mm2=cfg.W * cfg.H - cfg.D['inner_w'] * cfg.D['inner_h']),
        'leaf_envelopes': [[cfg.LW, cfg.LH]] * cfg.NLEAF, 'leaf_height_to_width_ratio': cfg.MINR,
        'leaf_clearances': dict(external=cfg.GAP_OUT, meeting=cfg.GAP_MID if cfg.NLEAF == 2 else None),
        'picture_geometry': dict(enabled=cfg.PICTURE, size_mm=[cfg.A3W, cfg.A3H]),
        'back_frame_geometry': dict(parts=4 if cfg.ART else 0,
                                    opening=[cfg.D['back_inner_w'], cfg.D['back_inner_h']] if cfg.ART else None,
                                    layer_z_mm=-cfg.THK if cfg.ART else None),
        'artwork_covers_inner_and_fits_back_frame': dict(enabled=cfg.ART, artworks=1 if cfg.ART else 0,
                                                         fit_mm=cfg.AFIT if cfg.ART else None,
                                                         cover_mm=cfg.ACOV if cfg.ART else None),
        'picture_margins_match_each_side': dict(minimum_mm=cfg.PMG, centred=True),
        'leaf_opening_references': dict(count=cfg.NLEAF, size_mm=[cfg.OW, cfg.OH]),
        'hardware_counts_and_references': dict(HINGE=2 * cfg.NLEAF, HANDLE=cfg.NLEAF, CATCH=cfg.NLEAF),
        'reference_details_match_existing_joints': sorted(formats.detail_variants(cfg.PARAMS)),
        'opening_illustration_matches_leaves': cfg.NLEAF,
        **{f'{joint}_pocket_count': quantity for joint, quantity in cfg.NPOCK.items()},
    }


def check_recorder(expectations, checks, errors):
    """Return the check() that appends one record per call to checks and each failed name to errors."""
    def check(name, ok, detail=None, target=None):
        expected = expectations.get(name, True)
        # Predicate checks report the observed truth value; contextual measurements
        # remain separate. Quantitative checks report the actual measured data.
        actual = detail if name in expectations and detail is not None else bool(ok)
        if isinstance(detail, dict) and 'actual' in detail and 'required' in detail:
            expected = detail['required']; actual = detail['actual']
        target = target or ('lattice_per_leaf' if 'lattice' in name or 'pocket' in name or name.startswith(('S01_', 'S02_'))
                            else 'picture' if 'picture' in name else 'stock_mm' if 'board' in name else 'saved_dxf')
        count_check = name.endswith('_count') or name in ('unique_part_ids_and_total', 'total_base_pockets', 'hardware_counts_and_references')
        tolerance = dict(absolute=0, unit='count') if count_check else dict(policy=POLICY_VERSION, length_mm=TOL)
        checks.append(dict(rule_id=name, name=name, message=name.replace('_', ' '),
                           status='PASS' if ok else 'FAIL', expected=expected, actual=actual,
                           measured=detail, tolerance=tolerance, targets=[target]))
        if not ok:
            errors.append(name)
    return check


def check_parts_and_board(cfg, check, ents):
    """Part identity and counts, closed machining contours and the nesting on the board."""
    rawparts = [e for e in ents if e.dxf.layer == 'CUT_THROUGH']
    pockets = [e for e in ents if e.dxf.layer == cfg.POCKET_LAYER]
    dogs = [e for e in ents if e.dxf.layer == 'DOGBONE']
    partids = [meta(e).get('part_id') for e in rawparts]
    check('unique_part_ids_and_total', len(partids) == cfg.NPART and len(set(partids)) == cfg.NPART, len(partids))
    partents = {meta(e)['part_id']: e for e in rawparts}
    count = Counter(meta(e).get('family') for e in rawparts)
    # Back frame members are counted by back_frame_geometry, so every design reports the
    # same list of checks whether or not it has one.
    for k, (_, _, n) in cfg.SIZES.items():
        if k[0] != 'B':
            check(f'{k}_part_count', count[k] == n, {'actual': count[k], 'required': n})
    mach = rawparts + pockets + dogs
    check('all_machining_entities_closed_lwpolyline', all(e.dxftype() == 'LWPOLYLINE' and e.closed for e in mach), len(mach))
    geom = {e.dxf.handle: entity_polygon(e) for e in mach}
    check('valid_positive_area_no_self_intersection', all(g.is_valid and g.area > 0 for g in geom.values()))
    keys = [(e.dxf.layer, geom[e.dxf.handle].normalize().wkb) for e in mach]
    check('no_duplicate_complete_machining_contours', len(keys) == len(set(keys)), len(keys) - len(set(keys)))
    partgeo = {pid: geom[e.dxf.handle] for pid, e in partents.items()}
    check('all_part_sizes_match_spec', all(
        abs(g.bounds[2] - g.bounds[0] - cfg.SIZES[pid[:3]][0]) < TOL and
        abs(g.bounds[3] - g.bounds[1] - cfg.SIZES[pid[:3]][1]) < TOL and
        geometry_matches(g, box(g.bounds[0], g.bounds[1], g.bounds[0] + cfg.SIZES[pid[:3]][0], g.bounds[1] + cfg.SIZES[pid[:3]][1]))
        for pid, g in partgeo.items()))
    boardents = [e for e in ents if e.dxf.layer == 'BOARD_BOUNDARY']
    board_box = box(0, 0, cfg.BL, cfg.BWD)
    board_poly = entity_polygon(boardents[0]) if boardents else None
    check('board_boundary', len(boardents) == 1 and geometry_matches(board_poly, board_box),
          dict(count=len(boardents), bounds=list(board_poly.bounds) if board_poly is not None else None))
    board_buf = board_box.buffer(TOL)
    check('all_parts_within_board', all(board_buf.covers(g) for g in partgeo.values()))
    part_bounds = {pid: g.bounds for pid, g in partgeo.items()}
    pairs = list(itertools.combinations(partgeo, 2))
    overlap = 0.0
    gap = math.inf
    for a, b in pairs:
        ab = part_bounds[a]; bb = part_bounds[b]
        dx = max(0.0, ab[0] - bb[2], bb[0] - ab[2])
        dy = max(0.0, ab[1] - bb[3], bb[1] - ab[3])
        if dx == 0.0 and dy == 0.0:
            area = partgeo[a].intersection(partgeo[b]).area
            if area > overlap:
                overlap = area
        lower = math.hypot(dx, dy) if dx and dy else (dx or dy)
        if lower < gap:
            d = partgeo[a].distance(partgeo[b])
            if d < gap:
                gap = d
    margin = min(min(b[0], b[1], cfg.BL - b[2], cfg.BWD - b[3]) for b in part_bounds.values())
    check('no_nesting_overlap', overlap < AREA_TOL_MM2, overlap)
    check('minimum_nesting_gap', gap >= cfg.PGAP - TOL, gap)
    check('minimum_board_edge_margin', margin >= cfg.MARGIN - TOL, margin)
    check('all_lengths_parallel_X_grain', all(g.bounds[2] - g.bounds[0] > g.bounds[3] - g.bounds[1] for g in partgeo.values()))
    return rawparts, pockets, dogs, partents, count, mach, geom, partgeo, pairs, gap, margin


def check_pockets_and_dogbones(cfg, check, rawparts, pockets, dogs, partents, geom, partgeo):
    """Pocket counts and coordinates, dogbone reliefs and the machining they leave."""
    bypart = defaultdict(list); byjoint = Counter(); by_pair = defaultdict(list)
    for e in pockets:
        d = meta(e); bypart[d['part_id']].append(e); byjoint[d['joint']] += 1; by_pair[d['joint_id']].append(e)
    for j, n in cfg.NPOCK.items():
        check(f'{j}_pocket_count', byjoint[j] == n, byjoint[j])
    check('total_base_pockets', len(pockets) == cfg.NPOCKT, len(pockets))
    expected = {'F01': 2, 'F02': 2, 'S01': 2 + cfg.NH, 'S02': 2 + cfg.NV, 'L01': 2 + cfg.NH, 'L02': 2 + cfg.NV, 'B01': 0, 'B02': 0}
    check('pockets_per_part', all(len(bypart[p]) == expected[p[:3]] for p in partents))
    check('S01_J4_seats_each', all(sum(meta(e)['joint'] == 'J4' and meta(e)['seat'] for e in bypart[p]) == cfg.NH for p in partents if p.startswith('S01')),
          {p: sum(meta(e)['joint'] == 'J4' and meta(e)['seat'] for e in bypart[p]) for p in partents if p.startswith('S01')})
    check('S02_J4_seats_each', all(sum(meta(e)['joint'] == 'J4' and meta(e)['seat'] for e in bypart[p]) == cfg.NV for p in partents if p.startswith('S02')),
          {p: sum(meta(e)['joint'] == 'J4' and meta(e)['seat'] for e in bypart[p]) for p in partents if p.startswith('S02')})
    check('all_lattice_two_end_laps', all(sum(meta(e)['joint'] == 'J4' for e in bypart[p]) == 2 for p in partents if p.startswith('L')))
    check('lattice_crossing_pockets', all(sum(meta(e)['joint'] == 'J3' for e in bypart[p]) == (cfg.NH if p.startswith('L01') else cfg.NV) for p in partents if p.startswith('L')))
    byleaf = Counter((meta(e)['assembly_group'], meta(e)['family']) for e in rawparts)
    check('lattice_bars_per_leaf', all(
        byleaf[(group_name(cfg.D, i), 'L01')] == cfg.NV and byleaf[(group_name(cfg.D, i), 'L02')] == cfg.NH for i in range(cfg.NLEAF)),
        {group_name(cfg.D, i): [byleaf[(group_name(cfg.D, i), 'L01')], byleaf[(group_name(cfg.D, i), 'L02')]] for i in range(cfg.NLEAF)})
    # Compare actual local rectangles to the spacing formula, not just counts.
    VX, HY = bar_offsets(cfg.D, 'V'), bar_offsets(cfg.D, 'H')
    actual_patterns = {}
    formula_ok = True
    for pid, pe in partents.items():
        k = pid[:3]; L, B, _ = cfg.SIZES[k]; x, y = meta(pe)['nesting_origin']
        got = sorted(translate(geom[e.dxf.handle], -x, -y).bounds for e in bypart[pid])
        lap = cfg.FW if k[0] == 'F' else cfg.SM if k[0] == 'S' else cfg.LAP
        # A back frame member is butt jointed at both ends, so it carries no pocket at all.
        want = [] if k[0] == 'B' else [(0, 0, lap, B), (L - lap, 0, L, B)]
        if k[0] == 'S':
            # A seat is as wide as the bar it receives and as deep as the bar's
            # insertion, so its v extent is set by end_lap, never by bar width.
            want += [(cfg.SM + c - cfg.BW / 2, cfg.SM - cfg.LAP, cfg.SM + c + cfg.BW / 2, cfg.SM) for c in (HY if k == 'S01' else VX)]
        elif k[0] == 'L':
            want += [(cfg.LAP + c - cfg.BW / 2, 0, cfg.LAP + c + cfg.BW / 2, cfg.BW) for c in (HY if k == 'L01' else VX)]
        want = sorted(want)
        formula_ok &= len(got) == len(want) and all(coordinates_match(a, b) for a, b in zip(got, want))
        actual_patterns[pid] = got
    check('all_pocket_coordinates_match_exact_formulas', formula_ok)
    part_buf = {pid: g.buffer(TOL) for pid, g in partgeo.items()}
    seats = [e for e in pockets if meta(e).get('seat')]
    dbpar = defaultdict(list)
    for e in dogs:
        dbpar[meta(e)['parent_pocket']].append(e)
    dogok = len(dogs) == cfg.NDOG and len(seats) == cfg.NSEAT
    for e in seats:
        d = meta(e); items = dbpar[d['feature_id']]; dogok &= len(items) == 2
        u, v, w, h = d['local_rect']; wantcenters = sorted([(u, v), (u + w, v)])
        gotcenters = []
        for de in items:
            dd = meta(de); pid = dd['part_id']; x, y = meta(partents[pid])['nesting_origin']
            verts = list(de.get_points('xyb'))
            dogok &= len(verts) == 2 and all(abs(vt[2] - 1) < TOL for vt in verts)
            if len(verts) != 2:
                continue
            cx = (verts[0][0] + verts[1][0]) / 2; cy = (verts[0][1] + verts[1][1]) / 2
            radius = math.hypot(verts[0][0] - cx, verts[0][1] - cy)
            gotcenters.append((cx - x, cy - y))
            dogok &= abs(radius - cfg.R) < TOL and dd['part_id'] == d['part_id'] and close(dd['depth_mm'], cfg.DEPTH)
            dogok &= part_buf[pid].covers(box(cx - radius, cy - radius, cx + radius, cy + radius))
        dogok &= len(gotcenters) == len(wantcenters) and all(
            coordinates_match(a, b) for a, b in zip(sorted(gotcenters), wantcenters))
    dog_arcs = [polyline_arcs(de) for de in dogs]
    radii = [a[2] for arcs in dog_arcs for a in arcs]
    check('corner_reliefs', bool(dogok), dict(count=len(dogs), radii_mm=sorted(set(radii))))
    tool_ok = len(dogs) == cfg.NDOG and all(len(arcs) == 2 for arcs in dog_arcs)
    tool_radius = cfg.PARAMS['machining']['tool_diameter'] / 2
    tool_ok &= all(r >= tool_radius - TOL for r in radii)
    check('machining_relief_radius_at_least_tool_radius', bool(tool_ok),
          dict(tool_radius_mm=tool_radius, minimum_actual_radius_mm=min(radii) if radii else None))
    machining = measure_machining(pockets, dogs, geom, partgeo, cfg.THK)
    check('distinct_machining_regions_separated', machining['separated'], machining['separation'])
    check('machining_preserves_non_open_edges', machining['non_open_edges_preserved'], machining['edges'])
    check('all_pockets_reliefs_inside_own_part', all(part_buf[meta(e)['part_id']].covers(geom[e.dxf.handle]) for e in pockets + dogs))
    check('layer_depth_and_face_separation',
          all(close(meta(e).get('depth_mm', -1), cfg.THK) for e in rawparts) and
          all(close(meta(e).get('depth_mm', -1), cfg.DEPTH) and meta(e).get('machining_face') == 'A' for e in pockets + dogs))
    return byjoint, by_pair, machining


def check_layers_units_and_labels(cfg, check, doc, ents, mach, partents):
    """Required layers, flat millimetre model space and one label per part."""
    check('all_required_layers_exist', all(name in doc.layers for name in cfg.LAYERS))
    check('mm_modelspace_flat_geometry', doc.units == 4 and len(doc.paperspace()) == 0 and all(e.dxf.elevation == 0 for e in mach))
    check('part_annotations_separate_and_unique', Counter(meta(e).get('part_id') for e in ents if e.dxf.layer == 'PART_ID') == Counter({p: 1 for p in partents}))


def check_joint_pairs_and_solids(cfg, check, rawparts, pockets, dogs, partents, geom, partgeo, pairs, by_pair):
    """Joint pairs on opposite faces and assembled solids that must not interpenetrate."""
    def assembled(pid, g):
        d = meta(partents[pid]); x, y = d['nesting_origin']
        return affine_transform(translate(g, -x, -y), d['assembly_map'])
    ap = {p: assembled(p, g) for p, g in partgeo.items()}
    check('assembly_transform_faces_consistent', all(
        ((d['assembly_map'][0] * d['assembly_map'][3] - d['assembly_map'][1] * d['assembly_map'][2]) > 0) == (d['assembly_face_A'] == 'FRONT')
        for d in map(meta, rawparts)))
    npair = cfg.NPOCKT // 2
    pairgood = len(by_pair) == npair; maxmismatch = 0.; mateok = True
    for jid, gg in by_pair.items():
        if len(gg) != 2:
            pairgood = False; continue
        a, b = gg; da, db = meta(a), meta(b)
        ga = assembled(da['part_id'], geom[a.dxf.handle]); gb = assembled(db['part_id'], geom[b.dxf.handle])
        mismatch = ga.symmetric_difference(gb).area; maxmismatch = max(mismatch, maxmismatch)
        pairgood &= geometry_matches(ga, gb) and da['joint'] == db['joint']
        pairgood &= {meta(partents[d['part_id']])['assembly_face_A'] for d in [da, db]} == {'FRONT', 'BACK'}
        # The two halves of a lap interlock only when both members lie on one layer.
        pairgood &= cfg.PART_Z.get(da['part_id'], 0.) == cfg.PART_Z.get(db['part_id'], 0.)
        pairgood &= geometry_matches(ap[da['part_id']].intersection(ap[db['part_id']]), ga)
        mateok &= da['mate_feature_id'] == db['feature_id'] and db['mate_feature_id'] == da['feature_id']
    check('joint_pairs_XY_match_opposite_faces', bool(pairgood), {'pairs': len(by_pair), 'max_mismatch_area_mm2': maxmismatch})
    check('mate_feature_links_bidirectional', bool(mateok))
    # Each part becomes 2D regions carrying the Z range that survives machining:
    # untouched material keeps the full thickness, while a pocket cut from face A
    # leaves 0..THK-DEPTH on a FRONT part and DEPTH..THK on a flipped one. Deriving
    # the range from the actual depth is what makes a wrong depth measurable here;
    # assuming two complementary half-slabs would quietly accept any value. Each
    # range is then shifted by the part's assembly Z, so members on different
    # layers may overlap in the front view.
    cuts_by_part = defaultdict(list)
    for e in pockets + dogs:
        cuts_by_part[meta(e)['part_id']].append(e)
    solids = {}
    for pid, g in ap.items():
        cut = cuts_by_part[pid]
        removal = unary_union([assembled(pid, geom[e.dxf.handle]) for e in cut]) if cut else None
        front = meta(partents[pid])['assembly_face_A'] == 'FRONT'
        pieces = [(g if removal is None else g.difference(removal), 0., float(cfg.THK))]
        if removal is not None:
            inter = removal.intersection(g)
            pieces.append((inter, 0., float(cfg.THK - cfg.DEPTH)) if front else
                          (inter, float(cfg.DEPTH), float(cfg.THK)))
        z = float(cfg.PART_Z.get(pid, 0.))
        solids[pid] = [(r, r.bounds, z + z0, z + z1) for r, z0, z1 in pieces if not r.is_empty and r.area > AREA_TOL_MM2 and z1 > z0]
    v_max = 0.; worst = None
    for a, b in pairs:
        for ra, ab, za0, za1 in solids[a]:
            for rb, bb, zb0, zb1 in solids[b]:
                dz = min(za1, zb1) - max(za0, zb0)
                if dz <= 0:
                    continue
                if ab[2] <= bb[0] or bb[2] <= ab[0] or ab[3] <= bb[1] or bb[3] <= ab[1]:
                    continue
                vol = ra.intersection(rb).area * dz
                if vol > v_max:
                    v_max = vol; worst = f'{a}/{b}'
    check('no_nominal_assembled_solid_interpenetration', v_max < VOLUME_TOL_MM3,
          {'max_volume_mm3': v_max, 'worst_pair': worst,
           'method': f'per-region Z ranges from depth {cfg.DEPTH:g} in stock {cfg.THK:g}; '
                     f'actual circular bulges sampled with chord error <= {ARC_CHORD_TOL_MM:g} mm'})
    check('half_lap_depth', abs(2 * cfg.DEPTH - cfg.THK) < TOL,
          {'retained_front': cfg.THK - cfg.DEPTH, 'retained_back': cfg.THK - cfg.DEPTH, 'stock': cfg.THK})
    return ap, assembled


def check_assembly_dimensions(cfg, check, partents, ap):
    """Frame, requested size, leaves, clearances and lattice spacing measured on the assembly."""
    fixed = unary_union([g for pid, g in ap.items() if pid.startswith('F')])
    leaves = [unary_union([g for pid, g in ap.items() if meta(partents[pid])['assembly_group'] == group_name(cfg.D, i)]) for i in range(cfg.NLEAF)]
    check('frame_geometry', geometry_matches(fixed, box(0, 0, cfg.W, cfg.H).difference(box(cfg.FW, cfg.FW, cfg.W - cfg.FW, cfg.H - cfg.FW))),
          dict(bounds=list(fixed.bounds), area_mm2=fixed.area))
    # The back frame lies one layer behind the fixed frame and holds the artwork panel. It is
    # measured the same way, and its members are counted here so that the list of checks does
    # not depend on whether a design has a back frame.
    back = sorted(pid for pid in ap if pid[0] == 'B')
    backgeo = unary_union([ap[pid] for pid in back]) if back else None
    backholes = [box(*ring.bounds) for ring in getattr(backgeo, 'interiors', [])] if back else []
    backhole = max(backholes, key=lambda g: g.area).bounds if backholes else None
    backopening = [backhole[2] - backhole[0], backhole[3] - backhole[1]] if backhole else None
    backok = len(back) == (4 if cfg.ART else 0)
    if cfg.ART:
        backok &= geometry_matches(backgeo, box(0, 0, cfg.W, cfg.H).difference(
            box(cfg.BMW, cfg.BMW, cfg.W - cfg.BMW, cfg.H - cfg.BMW)))
        backok &= all(close(cfg.PART_Z.get(pid, 0.), -cfg.THK)
                      and close(meta(partents[pid]).get('assembly_z_mm', 0.), -cfg.THK) for pid in back)
    check('back_frame_geometry', bool(backok),
          dict(parts=len(back), opening=backopening, layer_z_mm=-cfg.THK if cfg.ART else None))
    # Re-measure the size in the basis it was requested in: the outer boundary of the assembled
    # fixed frame, the clear opening that frame encloses, or the panel the back frame holds.
    holes = [box(*ring.bounds) for ring in getattr(fixed, 'interiors', [])]
    hole = max(holes, key=lambda g: g.area).bounds if holes else None
    measured = dict(outer=[fixed.bounds[2] - fixed.bounds[0], fixed.bounds[3] - fixed.bounds[1]],
                    inner=[hole[2] - hole[0], hole[3] - hole[1]] if hole else None)
    if cfg.ART:
        measured['artwork'] = [v - 2 * cfg.AFIT for v in backopening] if backopening else None
    got = measured[cfg.SIZE['basis']]
    check('requested_size_matches_measured_frame',
          got is not None and all(abs(a - b) < TOL for a, b in zip(got, cfg.SIZE['requested_mm'])),
          dict(actual=got, required=cfg.SIZE['requested_mm'], basis=cfg.SIZE['basis'], measured_mm=measured),
          target={'inner': 'inner_mm', 'artwork': 'artwork'}.get(cfg.SIZE['basis'], 'outer_mm'))
    check('leaf_envelopes', all(
        coordinates_match(lf.bounds, cfg.LEAVES[i]) for i, lf in enumerate(leaves)),
        [[lf.bounds[2] - lf.bounds[0], lf.bounds[3] - lf.bounds[1]] for lf in leaves])
    # Read the proportion off the assembled members rather than from LW/LH, so it
    # still holds if the leaf envelope itself were derived wrongly.
    ratios = [(lf.bounds[3] - lf.bounds[1]) / (lf.bounds[2] - lf.bounds[0]) for lf in leaves]
    check('leaf_height_to_width_ratio', all(r >= cfg.MINR - RATIO_TOL for r in ratios),
          [round(r, 6) for r in ratios])
    gapsok = all(abs(lf.distance(fixed) - cfg.GAP_OUT) < TOL for lf in leaves)
    gapsok &= all(abs(leaves[i].distance(leaves[i + 1]) - cfg.GAP_MID) < TOL for i in range(cfg.NLEAF - 1))
    check('leaf_clearances', gapsok, dict(external=[lf.distance(fixed) for lf in leaves],
          meeting=[leaves[i].distance(leaves[i + 1]) for i in range(cfg.NLEAF - 1)]))
    # Measure lattice spacing off the assembled bars. The pocket formula check
    # calls bar_offsets(), the same helper the generator uses to place the bars,
    # so an error inside that helper cancels out there and cannot be caught. This
    # block asks nothing about where a bar should be: it reads the opening from
    # the sash members, reads the bar edges, and requires the resulting gaps to be
    # equal to each other and to the span left over once the bars are subtracted.
    spacing_ok = True; cells = {}
    for i in range(cfg.NLEAF):
        grp = group_name(cfg.D, i)
        def members(kind, axis):
            got = [ap[p] for p, e in partents.items()
                   if meta(e)['assembly_group'] == grp and p[:3] == kind]
            return sorted(got, key=lambda g: g.bounds[axis] + g.bounds[axis + 2])
        for kind, edge, axis in (('L01', 'S01', 0), ('L02', 'S02', 1)):
            frame_members = members(edge, axis); bars = members(kind, axis)
            if len(frame_members) != 2:
                spacing_ok = False; continue
            span0 = frame_members[0].bounds[axis + 2]; span1 = frame_members[1].bounds[axis]
            widths = [g.bounds[axis + 2] - g.bounds[axis] for g in bars]
            edges = [span0] + [c for g in bars for c in (g.bounds[axis], g.bounds[axis + 2])] + [span1]
            gaps = [edges[j + 1] - edges[j] for j in range(0, len(edges) - 1, 2)]
            want = (span1 - span0 - sum(widths)) / (len(bars) + 1)
            spacing_ok &= len(gaps) == len(bars) + 1 and want > 0
            spacing_ok &= not widths or max(widths) - min(widths) < TOL
            spacing_ok &= all(abs(g - want) < TOL for g in gaps)
            cells[f'{grp}/{kind}'] = round(want, 6)
    check('lattice_bars_evenly_spaced_in_measured_opening', spacing_ok, cells)
    check('no_fixed_centre_mullion', fixed.intersection(box(cfg.FW, cfg.FW, cfg.W - cfg.FW, cfg.H - cfg.FW)).area < AREA_TOL_MM2)
    leafbox = {group_name(cfg.D, i): box(*cfg.LEAVES[i]) for i in range(cfg.NLEAF)}
    check('no_member_bridges_leaves', all(leafbox[meta(e)['assembly_group']].buffer(TOL).covers(ap[pid])
          for pid, e in partents.items() if meta(e)['assembly_group'] != 'FIXED'))


def reference_geometry(e):
    """Model-space shape of one reference entity: closed polyline, line or text anchor."""
    if e.dxftype() == 'LINE':
        return LineString([(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)])
    if e.dxftype() == 'TEXT':
        p = e.dxf.align_point if e.dxf.halign or e.dxf.valign else e.dxf.insert
        return Point(p.x, p.y)
    return entity_polygon(e)


def check_references(cfg, check, ents, mach, pockets, count, byjoint, ap, assembled):
    """Assembly, picture, opening, hardware and detail references against the cut parts."""
    ox, oy = cfg.ASSEMBLY_ORIGIN
    assemblies = [e for e in ents if meta(e).get('view') == 'assembly']
    abodies = [e for e in assemblies if meta(e).get('role') == 'body']
    check('assembly_reference_matches_all_cut_parts', len(abodies) == cfg.NPART and all(geometry_matches(translate(entity_polygon(e), -ox, -oy), ap[meta(e)['part_id']]) for e in abodies))
    pictures = [e for e in assemblies if meta(e).get('role') == 'picture']
    regions = [e for e in assemblies if meta(e).get('role') == 'picture_region']
    margins = {}; picture_ok = not pictures and not regions; line_ok = picture_ok; margin_ok = picture_ok
    if cfg.PICTURE:
        picture_ok = len(pictures) == len(regions) == 1; line_ok = margin_ok = False
        if picture_ok:
            pic, reg = pictures[0], regions[0]
            pg = translate(entity_polygon(pic), -ox, -oy); rg = translate(entity_polygon(reg), -ox, -oy)
            picture_ok = geometry_matches(pg, box(cfg.PICX, cfg.PICY, cfg.PICX + cfg.A3W, cfg.PICY + cfg.A3H)) and geometry_matches(rg, box(cfg.PX, cfg.PY, cfg.PX + cfg.PRW, cfg.PY + cfg.PRH))
            px0, py0, px1, py1 = pg.bounds; rx0, ry0, rx1, ry1 = rg.bounds
            margins = dict(left=px0 - rx0, right=rx1 - px1, bottom=py0 - ry0, top=ry1 - py1)
            margin_ok = rg.buffer(TOL).covers(pg) and all(v >= cfg.PMG - TOL for v in margins.values()) and close(margins['left'], margins['right'], TOL) and close(margins['top'], margins['bottom'], TOL)
            line_ok = pic.dxf.linetype != reg.dxf.linetype
    check('picture_geometry', picture_ok, dict(enabled=cfg.PICTURE, pictures=len(pictures), regions=len(regions)))
    check('picture_margins_match_each_side', margin_ok, dict(required_minimum_mm=cfg.PMG, measured_mm=margins))
    check('picture_reference_linetypes', line_ok)
    # The panel is a reference outline like the picture, but it is measured against both frames:
    # it sits centred in the back frame opening with the fit clearance on every side, and its
    # edge lies cover deep behind the fixed frame, far enough to stay hidden when the panel
    # shifts inside that clearance.
    artworks = [e for e in assemblies if meta(e).get('role') == 'artwork']
    art_ok = not artworks; art_measured = {}
    if cfg.ART:
        art_ok = len(artworks) == 1
        if art_ok:
            g = translate(entity_polygon(artworks[0]), -ox, -oy)
            backbox = box(cfg.BMW, cfg.BMW, cfg.W - cfg.BMW, cfg.H - cfg.BMW)
            innerbox = box(cfg.FW, cfg.FW, cfg.W - cfg.FW, cfg.H - cfg.FW)
            fits = [g.bounds[0] - backbox.bounds[0], backbox.bounds[2] - g.bounds[2],
                    g.bounds[1] - backbox.bounds[1], backbox.bounds[3] - g.bounds[3]]
            covers = [innerbox.bounds[0] - g.bounds[0], g.bounds[2] - innerbox.bounds[2],
                      innerbox.bounds[1] - g.bounds[1], g.bounds[3] - innerbox.bounds[3]]
            art_measured = dict(size_mm=[g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1]],
                                fit_mm=fits, cover_mm=covers)
            art_ok = (geometry_matches(g, box(cfg.ARTX, cfg.ARTY, cfg.ARTX + cfg.ARTW, cfg.ARTY + cfg.ARTH))
                      and backbox.buffer(TOL).covers(g)
                      and all(abs(v - cfg.AFIT) < TOL for v in fits) and all(abs(v - cfg.ACOV) < TOL for v in covers)
                      and cfg.ACOV - cfg.AFIT > TOL)
    check('artwork_covers_inner_and_fits_back_frame', bool(art_ok),
          dict(enabled=cfg.ART, artworks=len(artworks), measured_mm=art_measured), target='artwork')
    openings = [e for e in assemblies if meta(e).get('role') == 'opening']
    opening_geometry = [entity_polygon(e) for e in openings]
    check('leaf_opening_references', len(openings) == cfg.NLEAF and all(
        geometry_matches(g, box(g.bounds[0], g.bounds[1], g.bounds[0] + cfg.OW, g.bounds[1] + cfg.OH)) for g in opening_geometry),
        dict(count=len(openings), sizes_mm=[[g.bounds[2] - g.bounds[0], g.bounds[3] - g.bounds[1]] for g in opening_geometry]))
    hws = [e for e in ents if meta(e).get('kind') == 'hardware_ref' and meta(e).get('view') == 'nest']
    asm_hw = defaultdict(list)
    for q in assemblies:
        qd = meta(q)
        if qd.get('kind') == 'hardware_ref':
            asm_hw[(qd.get('part_id'), qd.get('hardware_id'))].append(q)
    hwtype = defaultdict(set)
    hwmatch = True
    for e in hws:
        d = meta(e); hwtype[d['hardware_type']].add(d['hardware_id'])
        hwmatch &= d['reference_only'] and not d['production_machining']
        g = assembled(d['part_id'], entity_polygon(e))
        matched = asm_hw[(d['part_id'], d['hardware_id'])]
        hwmatch &= len(matched) == 1 and geometry_matches(translate(entity_polygon(matched[0]), -ox, -oy), g)
    wanthw = {'HINGE': 2 * cfg.NLEAF, 'HANDLE': cfg.NLEAF, 'CATCH': cfg.NLEAF}
    check('hardware_counts_and_references',
          bool(hwmatch) and {k: len(v) for k, v in hwtype.items()} == wanthw, {k: len(v) for k, v in hwtype.items()})
    expected_hw = {(r['hardware_id'], r['part_id']): box(*r['box']) for r in hardware_records(cfg)}
    actual_hw = {(meta(e)['hardware_id'], meta(e)['part_id']): assembled(meta(e)['part_id'], entity_polygon(e)) for e in hws}
    check('hardware_attachment_geometry', set(actual_hw) == set(expected_hw) and all(geometry_matches(g, expected_hw[k]) for k, g in actual_hw.items() if k in expected_hw),
          dict(attachments=[list(k) for k in actual_hw]))
    detailtypes = {meta(e).get('detail') for e in ents if meta(e).get('view') == 'detail'}
    check('reference_details_match_existing_joints',
          detailtypes == ({'J1', 'J2'} | ({'J3'} if byjoint['J3'] else set()) | ({'J4V'} if count['L01'] else set()) | ({'J4H'} if count['L02'] else set()) | ({'BF'} if count['B01'] else set())),
          sorted(detailtypes))
    detailborders = [e for e in ents if meta(e).get('kind') == 'detail_border']
    check('reference_detail_members_exist', all(all(count[k] > 0 for k in meta(e)['detail_part_kinds']) for e in detailborders), [meta(e)['detail_part_kinds'] for e in detailborders])
    check('references_never_on_machining_layers', not any(meta(e).get('view') in ['assembly', 'detail', 'opening'] for e in mach))
    # A CAM import of the whole sheet must not put a reference view on the parts.
    # Detail dimensions carry only a detail key. TEXT is tested at its anchor,
    # because how far it runs depends on the font.
    board = box(0, 0, cfg.BL, cfg.BWD)
    refs = [e for e in ents if meta(e).get('view') in REFERENCE_VIEWS or meta(e).get('detail')]
    onboard = sum(board.intersects(reference_geometry(e)) for e in refs)
    check('references_outside_board', onboard == 0, dict(reference_entities=len(refs), on_board=onboard))
    opened = [e for e in ents if meta(e).get('kind') == 'opened_leaf_illustration']
    check('opening_illustration_matches_leaves',
          len(opened) == cfg.NLEAF and {meta(e).get('leaf') for e in opened} == {f.side.upper() for f in cfg.FORMAT} and all(meta(e).get('reference_only') for e in opened),
          len(opened))
    # A pocket check, kept last here because the report lists checks in call order.
    check('pockets_open_edge_intent', all(bool(meta(e).get('open_edges')) for e in pockets))


def check_exports(cfg, check, doc, paths):
    """Read each registered export and measure it against the current DXF document."""
    for fmt in output_formats.FORMATS:
        ok, measured = fmt.verify(doc, paths.get(fmt.filename, fmt.path(cfg)))
        check(fmt.rule_id, ok, measured, target=fmt.target)


def check_metadata(cfg, check, doc, spec_path, *, expected_spec=None):
    """Recorded revision and numeric policy, design_spec.json on disk and the DXF audit."""
    md = doc.ezdxf_metadata()
    check('revision_recorded_matches_parameters',
          md.get('HANOK_REVISION') == cfg.PARAMS['revision'] and md.get('HANOK_BUILD_DATE') == cfg.PARAMS['build_date'],
          {'revision': md.get('HANOK_REVISION'), 'build_date': md.get('HANOK_BUILD_DATE')})
    check('numeric_policy_recorded', md.get('HANOK_NUMERIC_POLICY') == POLICY_VERSION, policy_record())
    spec_path = cfg.SPEC if spec_path is None else spec_path
    if spec_path.is_file():
        fresh = json.dumps(build_spec(cfg.PARAMS) if expected_spec is None else expected_spec, sort_keys=True)
        check('design_spec_on_disk_matches_parameters', fresh == json.dumps(json.loads(spec_path.read_text(encoding='utf-8')), sort_keys=True))
    audit = doc.audit()
    check('DXF_audit_no_errors_no_fixes', not audit.has_errors and not audit.has_fixes, {'errors': len(audit.errors), 'fixes': len(audit.fixes)})
