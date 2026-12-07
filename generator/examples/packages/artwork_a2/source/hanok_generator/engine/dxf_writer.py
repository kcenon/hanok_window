"""DXF document construction for nesting, assembly, opening, and joint detail views."""
from __future__ import annotations

from collections import defaultdict
import math
import ezdxf
from shapely.affinity import affine_transform, rotate, translate
from shapely.geometry import box

from .cad_helpers import APP, circle_poly, dimh, dimv, line, meta, poly, rect, text
from .design import (TOL, hardware_records, hinge_axes, hinge_heights,
                     inverse_map, local_to_assembly)
from .numeric_policy import POLICY_VERSION
from .rendering import face_note
from .. import formats


def add_part_geometry(cfg, m, s, p, *, part_pockets=None, part_dogbones=None):
    pid = p['part_id']; x = p['nest_x']; y = p['nest_y']; L = p['length']; B = p['width']
    dat = dict(kind='part', part_id=pid, family=p['kind'], length_mm=L, width_mm=B,
               thickness_mm=cfg.THK, depth_mm=cfg.THK, nesting_origin=[x, y],
               assembly_map=p['assembly_transform'], assembly_face_A=p['face_a'],
               assembly_group=p['assembly_group'], machining_face='A')
    # Only a member off the base layer records its Z, so the DXF of every design built so far
    # keeps its bytes.
    if p.get('assembly_z'):
        dat['assembly_z_mm'] = p['assembly_z']
    rect(m, x, y, L, B, 'CUT_THROUGH', **dat)
    # IDs are annotations, not engraving operations. For wide members the text
    # occupies the untouched lower band; lattice labels sit between slots.
    text(m, pid, (x + (L * .4 if p['kind'] == 'S01' else L / 2), y + (B / 2 if B == cfg.BW else B * .31)),
         3.4 if B == cfg.BW else 4.5, 'PART_ID', 'center', kind='part_id', part_id=pid, view='nest')
    pockets_iter = part_pockets if part_pockets is not None else (q for q in s['pockets'] if q['part_id'] == pid)
    for q in pockets_iter:
        u0, v0, u1, v1 = q['u0'], q['v0'], q['u1'], q['v1']
        edges = []
        if abs(u0) < TOL: edges.append('U_MIN')
        if abs(u1 - L) < TOL: edges.append('U_MAX')
        if abs(v0) < TOL: edges.append('V_MIN')
        if abs(v1 - B) < TOL: edges.append('V_MAX')
        rect(m, x + u0, y + v0, u1 - u0, v1 - v0, cfg.POCKET_LAYER,
             kind='pocket', part_id=pid, feature_id=q['feature_id'], joint=q['joint'],
             joint_id=q['joint_pair_id'], mate_part_id=q['mate_part_id'],
             mate_feature_id=q['mate_feature_id'], seat=q['seat'], depth_mm=cfg.DEPTH,
             local_rect=[u0, v0, u1 - u0, v1 - v0], open_edges=edges, machining_face='A')
    dogbones_iter = part_dogbones if part_dogbones is not None else (d for d in s['dogbones'] if d['part_id'] == pid)
    for d in dogbones_iter:
        circle_poly(m, x + d['center_u'], y + d['center_v'], d['radius'], 'DOGBONE',
                    kind='dogbone', part_id=pid, feature_id=d['feature_id'],
                    parent_pocket=d['parent_pocket'], depth_mm=cfg.DEPTH, radius_mm=d['radius'],
                    local_center=[d['center_u'], d['center_v']],
                    operation='UNION_WITH_PARENT_POCKET', machining_face='A')


def add_board(cfg, m, spec):
    tot = spec['derived']['totals']
    rect(m, 0, 0, cfg.BL, cfg.BWD, 'BOARD_BOUNDARY', kind='board', view='nest', size_mm=[cfg.BL, cfg.BWD, cfg.BT])
    text(m, f'HANOK WINDOW / {cfg.TITLE}', (0, cfg.BWD + 55), 13, kind='title', view='nest')
    # The saved header carries constant timestamps so builds stay reproducible;
    # this line is where a reader finds which revision the sheet actually is.
    text(m, f"REVISION {cfg.PARAMS['revision']} / {cfg.PARAMS['build_date']} / GENERATED FROM design_parameters.json",
         (cfg.BL, cfg.BWD + 55), 6, align='right', kind='revision', view='nest')
    text(m, f"{cfg.W:g} W x {cfg.H:g} H / {tot['parts']} PARTS / {tot['pockets']} POCKETS / "
            f"{tot['reliefs']} RELIEFS / mm / MODEL SPACE 1:1", (0, cfg.BWD + 30), 5.5, view='nest')
    dimh(m, 0, cfg.BL, cfg.BWD, cfg.BWD + 14, f'{cfg.BL:g}', view='nest')
    dimv(m, 0, cfg.BWD, 0, -27, f'{cfg.BWD:g}', view='nest')
    # Notes, the grain arrow and the offcut line sit below the board, so however full
    # the layout is, the board holds only parts, pockets, reliefs, part labels and
    # hardware marks. The nesting PNG leaves them out (kind sheet_note); its side
    # panel carries the same notes.
    notes = [f'ONE BOARD {cfg.BL:g} x {cfg.BWD:g} x {cfg.BT:g} / ALL POCKETS MACHINED FROM COMMON FACE A',
             face_note(cfg),
             f'{cfg.POCKET_LAYER} + DOGBONE: UNION, REMOVE {cfg.DEPTH:g} mm. OPEN LAPS NEED WASTE-SIDE OVERRUN.',
             'HINGE_REF / LATCH_REF ARE POSITION REFERENCES ONLY. DO NOT MACHINE.',
             'NOMINAL FIT: VERIFY STOCK, TEST COUPONS, WORKHOLDING AND CAM BEFORE CUTTING.',
             'BOARD AREA WITHOUT PARTS: UNUSED OFFCUT / NOT ADDITIONAL PARTS']
    for i, s in enumerate(notes):
        text(m, s, (0, -60 - i * 20), 6.6, view='nest', kind='sheet_note')
    gy = -235
    line(m, (cfg.BL * .115, gy), (cfg.BL * .885, gy), 'GRAIN_DIRECTION', view='nest', kind='sheet_note')
    for sg in (1, -1):
        line(m, (cfg.BL * .885, gy), (cfg.BL * .885 - 44, gy + sg * 21), 'GRAIN_DIRECTION', view='nest', kind='sheet_note')
    text(m, 'GRAIN DIRECTION  +X', (cfg.BL / 2, gy + 40), 19, 'GRAIN_DIRECTION', 'center', view='nest', kind='sheet_note')
    text(m, f'All {tot["parts"]} part lengths run parallel to the {cfg.BL:g} mm grain direction.',
         (cfg.BL / 2, gy - 40), 8, align='center', view='nest', kind='sheet_note')
    text(m, 'No G-code, tabs, toolpaths, feeds or speeds are included. All hardware and backing remain PENDING.',
         (0, -35), 5.3, view='nest')


def add_hardware(cfg, m, parts):
    ox, oy = cfg.ASSEMBLY_ORIGIN
    for d in hardware_records(cfg):
        p = parts[d['part_id']]; g = box(*d['box'])
        glocal = affine_transform(g, inverse_map(p['assembly_transform']))
        if not box(0, 0, p['length'], p['width']).buffer(TOL).covers(glocal):
            raise ValueError('Hardware reference outside associated part')
        nested = translate(glocal, p['nest_x'], p['nest_y'])
        common = {k: v for k, v in d.items() if k not in ('box', 'layer')}
        common.update(reference_only=True, production_machining=False,
                      assembly_face='FRONT', position_only=True)
        poly(m, list(nested.exterior.coords)[:-1], d['layer'], kind='hardware_ref', view='nest', **common)
        poly(m, list(translate(g, ox, oy).exterior.coords)[:-1], d['layer'], kind='hardware_ref', view='assembly', **common)
    for x in hinge_axes(cfg):
        for y in hinge_heights(cfg):
            line(m, (ox + x, oy + y - cfg.THK - 4), (ox + x, oy + y + cfg.THK + 4), 'HINGE_REF', view='assembly',
                 kind='hinge_location_ref', reference_only=True)


def add_assembly(cfg, m, parts):
    ox, oy = cfg.ASSEMBLY_ORIGIN
    text(m, f'{cfg.TITLE} / W{cfg.W:g} x H{cfg.H:g}', (ox, oy + cfg.H + 84), 10, view='assembly', kind='title')
    text(m, f'{cfg.NLEAF} LEAF / REFERENCE ONLY', (ox, oy + cfg.H + 61), 5, view='assembly')
    if cfg.PICTURE:
        rect(m, ox + cfg.PICX, oy + cfg.PICY, cfg.A3W, cfg.A3H, 'ASSEMBLY_REFERENCE', view='assembly', role='picture',
             nominal_size=[cfg.A3W, cfg.A3H], dxf_role='rear_picture')
    # This reflects the same parts and transformations as the machining layout. A member on a
    # layer behind the base one is drawn last and without fill, so the members in front keep
    # theirs and the hidden edges still read on top of them.
    for p in sorted(parts.values(), key=lambda p: (bool(p.get('assembly_z')), p['face_a'] == 'BACK', p['part_id'])):
        g = translate(local_to_assembly(p, box(0, 0, p['length'], p['width'])), ox, oy)
        poly(m, list(g.exterior.coords)[:-1], 'ASSEMBLY_REFERENCE', view='assembly', role='body',
             part_id=p['part_id'], assembly_group=p['assembly_group'],
             **({'hidden': True, 'assembly_z_mm': p['assembly_z']} if p.get('assembly_z') else {}))
    if cfg.ART:
        # The panel edge runs behind the fixed frame, so it is a hidden outline as well.
        rect(m, ox + cfg.ARTX, oy + cfg.ARTY, cfg.ARTW, cfg.ARTH, 'ASSEMBLY_REFERENCE', view='assembly', role='artwork',
             nominal_size=[cfg.ARTW, cfg.ARTH], hidden=True, thickness_mm=cfg.ARTT, spacer_mm=cfg.ASPC)
    if cfg.PICTURE:
        rect(m, ox + cfg.PX, oy + cfg.PY, cfg.PRW, cfg.PRH, 'ASSEMBLY_REFERENCE', view='assembly', role='picture_region', nominal_size=[cfg.PRW, cfg.PRH])
    for x0, y0, x1, y1 in cfg.OPENINGS:
        rect(m, ox + x0, oy + y0, x1 - x0, y1 - y0, 'ASSEMBLY_REFERENCE', view='assembly', role='opening', nominal_size=[cfg.OW, cfg.OH])
    # Outer (외경) and fixed-frame inner (내경) are both dimensioned; the basis the
    # size was requested in carries an INPUT mark.
    mark = {b: (' (INPUT)' if cfg.SIZE['basis'] == b else '') for b in ('outer', 'inner')}
    dimh(m, ox, ox + cfg.W, oy + cfg.H, oy + cfg.H + 27, f'{cfg.W:g} OVERALL' + mark['outer'], view='assembly')
    dimv(m, oy, oy + cfg.H, ox + cfg.W, ox + cfg.W + 36, f'{cfg.H:g} OVERALL' + mark['outer'], view='assembly')
    dimh(m, ox + cfg.FW, ox + cfg.W - cfg.FW, oy + cfg.FW, oy - 72, f'{cfg.IW:g} FRAME INNER' + mark['inner'], view='assembly')
    dimv(m, oy + cfg.FW, oy + cfg.H - cfg.FW, ox + cfg.FW, ox - 58, f'{cfg.IH:g} FRAME INNER' + mark['inner'], view='assembly')
    if cfg.ART:
        dimh(m, ox + cfg.ARTX, ox + cfg.ARTX + cfg.ARTW, oy + cfg.ARTY, oy - 86, f'{cfg.ARTW:g} ARTWORK (INPUT)', view='assembly')
        dimv(m, oy + cfg.ARTY, oy + cfg.ARTY + cfg.ARTH, ox + cfg.ARTX, ox - 72, f'{cfg.ARTH:g} ARTWORK (INPUT)', view='assembly')
    names = ['LEFT', 'RIGHT'] if cfg.NLEAF == 2 else ['SINGLE']
    for (x0, y0, x1, y1), nm in zip(cfg.LEAVES, names):
        dimh(m, ox + x0, ox + x1, oy + y0, oy - 18, f'{cfg.LW:g} {nm} LEAF', view='assembly')
    dimv(m, oy + cfg.LY0, oy + cfg.LY1, ox, ox - 29, f'{cfg.LH:g} LEAF', view='assembly')
    for x0, y0, x1, y1 in cfg.OPENINGS:
        dimh(m, ox + x0, ox + x1, oy + y1, oy + y1 + 51, f'{cfg.OW:g} OPENING', view='assembly')
    dimv(m, oy + cfg.PY, oy + cfg.PY + cfg.OH, ox + cfg.OPENINGS[-1][2], ox + cfg.OPENINGS[-1][2] + 52, f'{cfg.OH:g} OPENING', view='assembly')
    if cfg.PICTURE:
        text(m, f'PICTURE {cfg.A3W:g} x {cfg.A3H:g}', (ox + cfg.W / 2, oy + cfg.PY + 24), 6, 'ASSEMBLY_REFERENCE', 'center', view='assembly', role='picture_label')
    for (x0, y0, x1, y1), nm in zip(cfg.LEAVES, names):
        text(m, f'{nm} / {cfg.LW:g} x {cfg.LH:g}', (ox + (x0 + x1) / 2, oy + cfg.LY1 - 17), 4, 'ASSEMBLY_REFERENCE', 'center', view='assembly')
    # Member labels are placed from the assembled geometry, not from fixed offsets.
    for p in parts.values():
        g = local_to_assembly(p, box(0, 0, p['length'], p['width']))
        cx = (g.bounds[0] + g.bounds[2]) / 2; cy = (g.bounds[1] + g.bounds[3]) / 2
        if p['kind'] in ('F01', 'S01'):
            text(m, p['part_id'], (ox + cx, oy + cfg.H * .58), 3.6, 'ASSEMBLY_REFERENCE', 'center', 90, view='assembly')
        elif p['kind'] == 'F02' or (p['kind'] == 'S02' and int(p['part_id'].split('-')[1]) % 2):
            text(m, p['part_id'], (ox + cx, oy + cy), 3.5, 'ASSEMBLY_REFERENCE', 'center', view='assembly')
    gaptext = f'{cfg.GAP_MID:g} mm centre gap / ' if cfg.NLEAF == 2 else ''
    text(m, gaptext + f'{cfg.GAP_OUT:g} mm external clearances', (ox + cfg.W / 2, oy - 39), 4.7, align='center', view='assembly')
    if cfg.PICTURE:
        text(m, f'Fixed rear picture region {cfg.PRW:g} x {cfg.PRH:g}; leaf members obscure the closed front.',
             (ox + cfg.W / 2, oy - 53), 3.8, align='center', view='assembly')
    if cfg.ART:
        text(m, f'Artwork {cfg.ARTW:g} x {cfg.ARTH:g} x {cfg.ARTT:g} behind the fixed frame: {cfg.ACOV:g} covered each side, '
                f'{cfg.AFIT:g} fit in the {cfg.BMW:g} back frame, {cfg.ASPC:g} spacer. Hidden outlines.',
             (ox + cfg.W / 2, oy - 53), 3.8, align='center', view='assembly')


def add_opening(cfg, m):
    """Illustrative plan at 90 degrees; provisional axis only, not hardware approval."""
    ox, oy = cfg.OPENING_ORIGIN; arc = min(120, cfg.LW * .65); axz = cfg.THK + 4
    heading = max(330, cfg.LW + cfg.THK + 80)
    text(m, 'OPENING REFERENCE / PLAN (LOOKING DOWN)', (ox, oy + heading), 8, view='opening', kind='title')
    text(m, 'REFERENCE ONLY / AXES AND BACKING POSITION NOT FINAL', (ox, oy + heading - 20), 4.7, view='opening')
    for g in [box(0, 0, cfg.FW, cfg.THK), box(cfg.W - cfg.FW, 0, cfg.W, cfg.THK)]:
        poly(m, list(translate(g, ox, oy).exterior.coords)[:-1], 'ASSEMBLY_REFERENCE', view='opening', role='body')
    axes = hinge_axes(cfg)
    for form, ax in zip(cfg.FORMAT, axes):
        name = form.side.upper(); lx0, _, lx1, _ = cfg.LEAVES[form.index]
        deg = form.angle; sg = 1 if form.side == 'left' else -1
        axis = (ax, axz)
        closed = box(lx0, 0, lx1, cfg.THK)
        poly(m, list(translate(closed, ox, oy).exterior.coords)[:-1], 'ASSEMBLY_REFERENCE',
             view='opening', role='opening', kind='closed_leaf_ghost', leaf=name)
        opened = rotate(closed, deg, origin=axis)
        poly(m, list(translate(opened, ox, oy).exterior.coords)[:-1], 'ASSEMBLY_REFERENCE',
             view='opening', role='body', kind='opened_leaf_illustration', leaf=name,
             reference_only=True, illustrative_angle_deg=90, provisional_axis=list(axis))
        circle_poly(m, ox + axis[0], oy + axis[1], 3, 'HINGE_REF', view='opening', reference_only=True)
        text(m, f'{name} LEAF', (ox + ax + sg * cfg.LW * .2, oy + 134), 5, 'ASSEMBLY_REFERENCE', 'center', 90, view='opening')
        angles = [i * math.pi / 36 for i in range(19)]
        if name == 'RIGHT':
            angles = [math.pi - a for a in angles]
        points = [(ox + axis[0] + arc * math.cos(a), oy + axis[1] + arc * math.sin(a)) for a in angles]
        for a, b in zip(points, points[1:]):
            line(m, a, b, 'ASSEMBLY_REFERENCE', view='opening', kind='direction')
        a, b = points[-2:]; dx = b[0] - a[0]; dy = b[1] - a[1]; ln = math.hypot(dx, dy)
        for s2 in [-1, 1]:
            line(m, b, (b[0] - 8 * dx / ln + s2 * 3 * dy / ln, b[1] - 8 * dy / ln - s2 * 3 * dx / ln),
                 'ASSEMBLY_REFERENCE', view='opening', kind='direction')
        text(m, '90 deg REF', (ox + ax + sg * (arc + 18.5), oy + 188), 4.8, 'ASSEMBLY_REFERENCE', 'center', view='opening')
    if cfg.ART:
        # Section of the layer behind: the back frame, the procured spacer in the covered band,
        # and the panel they hold. Z runs from the back face of the layer in front.
        for g in [box(0, -cfg.THK, cfg.BMW, 0), box(cfg.W - cfg.BMW, -cfg.THK, cfg.W, 0)]:
            poly(m, list(translate(g, ox, oy).exterior.coords)[:-1], 'ASSEMBLY_REFERENCE', view='opening',
                 role='body', kind='back_frame_section', assembly_z_mm=-cfg.THK, reference_only=True)
        if cfg.ASPC:
            for x0 in (cfg.ARTX, cfg.W - cfg.FW):
                rect(m, ox + x0, oy - cfg.ASPC, cfg.ACOV, cfg.ASPC, 'ASSEMBLY_REFERENCE', view='opening', role='spacer',
                     reference_only=True, nominal_size=[cfg.ACOV, cfg.ASPC])
        rect(m, ox + cfg.ARTX, oy - cfg.ASPC - cfg.ARTT, cfg.ARTW, cfg.ARTT, 'ASSEMBLY_REFERENCE', view='opening',
             role='artwork', reference_only=True, nominal_size=[cfg.ARTW, cfg.ARTT])
        text(m, f'ARTWORK {cfg.ARTW:g} x {cfg.ARTT:g} IN A BACK FRAME. SPACER, BACKING AND FIXINGS SUPPLIED SEPARATELY.',
             (ox + cfg.W / 2, oy - 47), 4.4, align='center', view='opening')
    # One continuous fixed artwork plane. Its rear setback is illustrative.
    if cfg.PICTURE:
        rect(m, ox + cfg.PICX, oy - axz, cfg.A3W, 4, 'ASSEMBLY_REFERENCE', view='opening', role='picture', reference_only=True)
        line(m, (ox + cfg.PX, oy - axz - 5), (ox + cfg.PX + cfg.PRW, oy - axz - 5), 'ASSEMBLY_REFERENCE', view='opening', reference_only=True)
        text(m, 'PICTURE FIXED ON SEPARATE REAR SUPPORT', (ox + cfg.W / 2, oy - 47), 4.4, align='center', view='opening')
    if cfg.NLEAF == 2:
        text(m, 'CENTRE MEMBERS MOVE WITH EACH LEAF', (ox + cfg.W / 2, oy + 247), 5, align='center', view='opening')
    text(m, 'NO FIXED CENTRE MULLION', (ox + cfg.W / 2, oy + 265), 6, align='center', view='opening')
    text(m, 'VIEWER / FRONT +Z', (ox + cfg.W / 2, oy + 222), 5, align='center', view='opening')
    axes_label = ', '.join(f'({ax:g},{axz:g})' for ax in axes)
    text(m, f'Illustrative axes: (X,Z)={axes_label}. Recheck selected hardware.',
         (ox, oy - 70), 3.8, view='opening')
    text(m, 'No actual hinge, screw, backing clearance or load capacity is verified here.',
         (ox, oy - 83), 3.8, view='opening')


def add_details(cfg, msp):
    variants = formats.detail_variants(cfg.PARAMS)
    positions = {key: (cfg.ASSEMBLY_ORIGIN[0] + cfg.W + 160 + (i % 2) * 270, 100 + (2 - i // 2) * 210) for i, key in enumerate(variants)}
    for key, (ox, oy) in positions.items():
        j = 'J4' if key.startswith('J4') else key
        kinds = {'J1': ['F01', 'F02'], 'J2': ['S01', 'S02'], 'J3': ['L01', 'L02'], 'J4V': ['S02', 'L01'],
                 'J4H': ['S01', 'L02'], 'BF': ['F01', 'B01']}[key]
        common = {'detail': key, 'view': 'detail', 'detail_part_kinds': kinds, 'joint_type': j}
        def tx(s, x, y, h=3.8, align='left', layer='NOTES'):
            return text(msp, s, (ox + x, oy + y), h, layer, align, **common)
        def rr(x, y, w, h, role='body', **kw):
            return rect(msp, ox + x, oy + y, w, h, 'JOINT_DETAILS_REF', role=role, **common, **kw)
        def pp(pts, role='body', **kw):
            if key == 'J4H':
                role = {'section_front': 'section_back', 'section_back': 'section_front'}.get(role, role)
            return poly(msp, [(ox + x, oy + y) for x, y in pts], 'JOINT_DETAILS_REF', role=role, **common, **kw)
        rect(msp, ox, oy, 240, 190, 'NOTES', kind='detail_border', **common)
        names = {'J1': 'FIXED FRAME HALF-LAP', 'J2': 'SASH HALF-LAP',
                 'J3': 'LATTICE CROSSING HALF-LAP', 'J4': 'LATTICE-TO-SASH SEAT',
                 'BF': 'FRAME / BACK FRAME / ARTWORK SECTION'}
        tx(f'{key}  {names[j]}', 10, 178, 7)
        n = cfg.FW if j in ('J1', 'BF') else cfg.SM if j == 'J2' else cfg.BW
        across = cfg.LAP if j == 'J4' else n
        tx(f'cover {cfg.ACOV:g} / fit {cfg.AFIT:g} / spacer {cfg.ASPC:g} / panel {cfg.ARTT:g} / stock {cfg.THK:g}'
           if j == 'BF' else f'{n:g} x {across:g} pocket / depth {cfg.DEPTH:g} / stock {cfg.THK:g}', 10, 164, 4.7)
        if j == 'BF':
            # A section across the left edge at 1:1, outer edge at the left: the fixed frame in
            # front, the back frame one layer behind it, and between them the procured spacer
            # and the artwork panel. The panel runs on inward and is cut off in this view.
            sx, sy, cut = 30, 95, 120
            tx('F01 / F02 FIXED FRAME / LAYER 0', 15, 150, 4)
            tx(f'B01 / B02 BACK FRAME / LAYER {-cfg.THK:g}', 15, 141, 4)
            pp([(sx, sy), (sx + cfg.FW, sy), (sx + cfg.FW, sy + cfg.THK), (sx, sy + cfg.THK)], 'section_front')
            pp([(sx, sy - cfg.THK), (sx + cfg.BMW, sy - cfg.THK), (sx + cfg.BMW, sy), (sx, sy)], 'section_back')
            if cfg.ASPC:
                pp([(sx + cfg.ARTX, sy - cfg.ASPC), (sx + cfg.FW, sy - cfg.ASPC), (sx + cfg.FW, sy), (sx + cfg.ARTX, sy)], 'spacer')
            pp([(sx + cfg.ARTX, sy - cfg.ASPC - cfg.ARTT), (sx + cut, sy - cfg.ASPC - cfg.ARTT),
                (sx + cut, sy - cfg.ASPC), (sx + cfg.ARTX, sy - cfg.ASPC)], 'artwork')
            dimh(msp, ox + sx + cfg.ARTX, ox + sx + cfg.FW, oy + sy + cfg.THK, oy + sy + cfg.THK + 13, f'{cfg.ACOV:g} cover', detail=key)
            dimh(msp, ox + sx + cfg.BMW, ox + sx + cfg.ARTX, oy + sy - cfg.THK, oy + sy - cfg.THK - 13, f'{cfg.AFIT:g} fit', detail=key)
            dimv(msp, oy + sy, oy + sy + cfg.THK, ox + sx, ox + sx - 11, f'{cfg.THK:g}', detail=key)
            dimv(msp, oy + sy - cfg.THK, oy + sy, ox + sx, ox + sx - 11, f'{cfg.THK:g}', detail=key)
            dimv(msp, oy + sy - cfg.ASPC - cfg.ARTT, oy + sy - cfg.ASPC, ox + sx + cut, ox + sx + cut + 11, f'{cfg.ARTT:g} panel', detail=key)
            tx(f'Artwork {cfg.ARTW:g} x {cfg.ARTH:g} x {cfg.ARTT:g} and the spacer are supplied, not cut from the board.', 10, 52, 3.4)
            tx('Butt joints at the four back frame corners: through cuts only, no pockets.', 10, 42, 3.4)
            tx('Backing, fixings and hanging hardware remain PENDING.', 10, 32, 3.4)
        elif j in ('J1', 'J2'):
            fam1, fam2 = ('F01', 'F02') if j == 'J1' else ('S01', 'S02')
            by = 97 if j == 'J1' else 107
            tx(f'{fam1} / A -> FRONT', 15, 148, 4)
            tx(f'{fam2} / A -> BACK (flip)', 135, 148, 3.6)
            rr(15, by, 80, n); rr(135, by, 80, n)
            rr(15, by, n, n, 'pocket'); rr(135, by, n, n, 'pocket')
            dimh(msp, ox + 15, ox + 15 + n, oy + by, oy + by - 9, f'{n:g}', detail=key)
            dimv(msp, oy + by, oy + by + n, ox + 95, ox + 104, f'{n:g}', detail=key)
            dimh(msp, ox + 135, ox + 135 + n, oy + by, oy + by - 9, f'{n:g}', detail=key)
            # Section schematic: complementary retained halves at their overlap.
            sx = 70; sy = 36
            pp([(sx, sy), (sx + 20 + n, sy), (sx + 20 + n, sy + cfg.DEPTH), (sx + 20, sy + cfg.DEPTH),
                (sx + 20, sy + cfg.THK), (sx, sy + cfg.THK)], 'section_back')
            pp([(sx + 20, sy + cfg.DEPTH), (sx + 20 + n, sy + cfg.DEPTH), (sx + 20 + n, sy),
                (sx + 40 + n, sy), (sx + 40 + n, sy + cfg.THK), (sx + 20, sy + cfg.THK)], 'section_front')
            dimv(msp, oy + sy, oy + sy + cfg.THK, ox + sx + 40 + n, ox + sx + 50 + n, f'{cfg.THK:g}', detail=key)
            dimv(msp, oy + sy + cfg.DEPTH, oy + sy + cfg.THK, ox + sx + 20 + n, ox + sx + 66 + n, f'{cfg.DEPTH:g} depth', detail=key)
            tx('ASSEMBLED SECTION - complementary faces', 15, 69, 4)
            tx('Local end regions only; open edges need cutter overrun in CAM.', 10, 18, 3.3)
        elif j == 'J3':
            tx('L01 / A -> FRONT', 15, 148, 4)
            tx('L02 / A -> BACK (flip)', 135, 148, 3.7)
            rr(15, 125, 80, cfg.BW); rr(135, 125, 80, cfg.BW)
            rr(50, 125, cfg.BW, cfg.BW, 'pocket'); rr(170, 125, cfg.BW, cfg.BW, 'pocket')
            dimh(msp, ox + 50, ox + 50 + cfg.BW, oy + 125, oy + 112, f'{cfg.BW:g}', detail=key)
            dimv(msp, oy + 125, oy + 125 + cfg.BW, ox + 95, ox + 105, f'{cfg.BW:g}', detail=key)
            dimh(msp, ox + 170, ox + 170 + cfg.BW, oy + 125, oy + 112, f'{cfg.BW:g}', detail=key)
            tx(f'{cfg.D["crossings_total"]} crossings x 2 matching pockets = {cfg.NPOCK["J3"]} pockets', 15, 95, 4.2)
            sx = 85; sy = 40
            rr(sx + 20, sy, cfg.BW, cfg.DEPTH, 'section_back')
            pp([(sx, sy), (sx + 20, sy), (sx + 20, sy + cfg.DEPTH), (sx + 20 + cfg.BW, sy + cfg.DEPTH),
                (sx + 20 + cfg.BW, sy), (sx + 50, sy), (sx + 50, sy + cfg.THK), (sx, sy + cfg.THK)], 'section_front')
            dimv(msp, oy + sy, oy + sy + cfg.THK, ox + sx + 50, ox + sx + 60, f'{cfg.THK:g}', detail=key)
            dimv(msp, oy + sy + cfg.DEPTH, oy + sy + cfg.THK, ox + sx + 20 + cfg.BW, ox + sx + 76, f'{cfg.DEPTH:g} depth', detail=key)
            tx('ASSEMBLED SECTION - front and back remain flush', 15, 75, 4)
            tx(f'Slots span the entire {cfg.BW:g} mm bar width. No closed-side dogbones.', 10, 18, 3.3)
        else:
            tx('S02 receiver / A -> BACK' if key == 'J4V' else 'S01 receiver / A -> FRONT', 15, 148, 3.9)
            tx('L01 end / A -> FRONT' if key == 'J4V' else 'L02 end / A -> BACK', 135, 148, 3.9)
            # The seat is BW wide along the rail and LAP deep into it; those are
            # two different parameters even though the default design shares 10.
            seat = 107 + cfg.SM - cfg.LAP
            rr(15, 107, 80, cfg.SM); rr(135, 117, 70, cfg.BW)
            rr(45, seat, cfg.BW, cfg.LAP, 'pocket'); rr(135, 117, cfg.LAP, cfg.BW, 'pocket')
            for cx in (45, 45 + cfg.BW):
                circle_poly(msp, ox + cx, oy + seat, cfg.R, 'JOINT_DETAILS_REF',
                            role='dogbone', **common, radius_mm=cfg.R)
            dimh(msp, ox + 45, ox + 45 + cfg.BW, oy + seat, oy + 116, f'{cfg.BW:g}', detail=key)
            dimv(msp, oy + seat, oy + 107 + cfg.SM, ox + 95, ox + 105, f'{cfg.LAP:g} lap', detail=key)
            dimh(msp, ox + 135, ox + 135 + cfg.LAP, oy + 117, oy + 105, f'{cfg.LAP:g}', detail=key)
            tx(f'2 x R{cfg.R:g} at closed corners; union with nominal pocket', 15, 82, 3.7)
            # Sectioned along the insertion direction, so the stepped overlap runs
            # for LAP, not for the bar width. Depth stays a Z quantity.
            sx = 83; sy = 35
            pp([(sx, sy), (sx + 20, sy), (sx + 20, sy + cfg.DEPTH), (sx + 20 + cfg.LAP, sy + cfg.DEPTH),
                (sx + 20 + cfg.LAP, sy + cfg.THK), (sx, sy + cfg.THK)], 'section_front')
            pp([(sx + 20, sy), (sx + 55, sy), (sx + 55, sy + cfg.THK), (sx + 20 + cfg.LAP, sy + cfg.THK),
                (sx + 20 + cfg.LAP, sy + cfg.DEPTH), (sx + 20, sy + cfg.DEPTH)], 'section_back')
            dimv(msp, oy + sy, oy + sy + cfg.THK, ox + sx + 55, ox + sx + 65, f'{cfg.THK:g}', detail=key)
            dimv(msp, oy + sy + cfg.DEPTH, oy + sy + cfg.THK, ox + sx + 20 + cfg.LAP, ox + sx + 81, f'{cfg.DEPTH:g} depth', detail=key)
            dimh(msp, ox + sx + 20, ox + sx + 20 + cfg.LAP, oy + sy, oy + sy - 12, f'{cfg.LAP:g} lap', detail=key)
            tx(f'ASSEMBLED SECTION / {cfg.LAP:g} mm seat depth, {cfg.DEPTH:g} mm in Z', 15, 67, 4)
            tx(f'{kinds[0]} + {kinds[1]}: {2 * cfg.NLEAF * (cfg.NV if key == "J4V" else cfg.NH)} end joints in this design.', 10, 18, 3.4)
        tx('REFERENCE ONLY / DXF 1:1 / PNG enlarged', 10, 7, 3.2)
    return positions


def pin_build_identity(cfg, doc):
    """Record the revision where both a reader and the validator can find it.

    ezdxf writes $TDCREATE, $TDUPDATE and both document GUIDs from the clock and
    a random source at save time, and it overwrites anything set here. The
    fixed-metadata option (enabled at import) replaces all of them with library
    constants, which is what makes the same parameters produce the same bytes.
    That option also erases per-revision identity, so the revision is carried by
    document metadata and by a NOTES annotation instead of by a GUID nobody
    reads. `revision_recorded_matches_parameters` checks it survived the save.
    """
    md = doc.ezdxf_metadata()
    md['HANOK_REVISION'] = cfg.PARAMS['revision']
    md['HANOK_BUILD_DATE'] = cfg.PARAMS['build_date']
    md['HANOK_SOURCE_OF_TRUTH'] = 'design_parameters.json'
    md['HANOK_NUMERIC_POLICY'] = POLICY_VERSION


def create_document(cfg, spec, parts):
    """Construct the complete R2010 DXF document in memory and return (doc, detail_positions)."""
    doc = ezdxf.new('R2010'); doc.units = ezdxf.units.MM
    doc.header['$MEASUREMENT'] = 1; doc.header['$LUNITS'] = 2; doc.header['$LUPREC'] = 3
    doc.header['$INSBASE'] = (0, 0, 0); doc.header['$LWDISPLAY'] = True
    pin_build_identity(cfg, doc)
    doc.appids.new(APP)
    for name, (c, lw) in cfg.LAYERS.items():
        doc.layers.new(name, dxfattribs={'color': c, 'lineweight': lw})
    doc.linetypes.new('REF_DASH', dxfattribs={'description': 'Reference dash 4-2', 'pattern': [6, 4, -2]})
    doc.linetypes.new('A3_DASHDOT', dxfattribs={'description': 'A3 picture dash-dot', 'pattern': [13, 8, -2, 1, -2]})
    # Only a design with a member behind the base layer needs a hidden line, so the linetype
    # table of every other design stays as it was.
    if cfg.ART:
        doc.linetypes.new('HIDDEN', dxfattribs={'description': 'Hidden line 6-3', 'pattern': [9, 6, -3]})
    for name in ['HINGE_REF', 'LATCH_REF']:
        doc.layers.get(name).dxf.linetype = 'REF_DASH'
    msp = doc.modelspace()
    pockets_by_part = defaultdict(list)
    for q in spec['pockets']:
        pockets_by_part[q['part_id']].append(q)
    dogbones_by_part = defaultdict(list)
    for d in spec['dogbones']:
        dogbones_by_part[d['part_id']].append(d)
    for p in parts.values():
        pid = p['part_id']
        add_part_geometry(cfg, msp, spec, p, part_pockets=pockets_by_part[pid], part_dogbones=dogbones_by_part[pid])
    add_board(cfg, msp, spec); add_assembly(cfg, msp, parts); add_hardware(cfg, msp, parts)
    positions = add_details(cfg, msp); add_opening(cfg, msp)
    for e in msp:
        data = meta(e)
        role = data.get('role')
        if role in ('picture', 'artwork'):
            e.dxf.linetype = 'A3_DASHDOT'
        elif role in ('opening', 'picture_region'):
            e.dxf.linetype = 'REF_DASH'
        elif data.get('hidden'):
            e.dxf.linetype = 'HIDDEN'
    # Default view opens on the stock, its machining layout and the notes below it, not
    # the reference sheets: from 300 below the board to 85 above it.
    doc.set_modelspace_vport(height=cfg.BWD + 385, center=(cfg.BL / 2, cfg.BWD / 2 - 107.5))
    return doc, positions
