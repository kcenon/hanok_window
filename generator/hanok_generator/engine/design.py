"""Derived design model, coordinate transforms, and provisional hardware layout."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from shapely.affinity import affine_transform

from . import output_formats
from .generate_spec import (build as build_spec, build_parts, derive,
                            leaf_bounds, opening_bounds)
from .numeric_policy import LENGTH_TOL_MM
from .. import formats

# The same for every design: the length tolerance, how far right of the board the
# reference views start, and the Y origins of the assembly and opening views.
# 1220 + 130 = 1350 keeps the drawings of a 1220 mm board where they always were.
TOL = LENGTH_TOL_MM
REFERENCE_GAP_X = 130.
ASSEMBLY_Y = 100.
OPENING_Y = -370.
REFERENCE_VIEWS = ('assembly', 'detail', 'opening')


@dataclass(frozen=True)
class Design:
    """One job's derived design. configure() makes it; every step reads it as cfg.

    The fields keep the short names that the drawing and check code has always used.
    """
    OUT: Path; DXF: Path; SPEC: Path; AI: Path; PARAMS: dict; D: dict
    W: float; H: float; IW: float; IH: float; SIZE: dict
    FW: float; SM: float; BW: float; LAP: float; LW: float; LH: float; MINR: float
    LY0: float; LY1: float; OW: float; OH: float; PX: float; PY: float; PRW: float; PRH: float
    A3W: float; A3H: float; PMG: float; DEPTH: float; THK: float; R: float
    NLEAF: int; NV: int; NH: int; GAP_OUT: float; GAP_MID: float
    BL: float; BWD: float; BT: float; MARGIN: float; PGAP: float
    LEAVES: list; OPENINGS: list; SIZES: dict; NPART: int
    NPOCK: dict; NPOCKT: int; NSEAT: int; NDOG: int; POCKET_LAYER: str; LAYERS: dict
    FORMAT: list; TITLE: str; PICTURE: bool; PICX: float; PICY: float
    ASSEMBLY_ORIGIN: tuple; OPENING_ORIGIN: tuple; PART_Z: dict
    ART: bool; ARTW: float; ARTH: float; ARTT: float; ACOV: float; AFIT: float; ASPC: float
    BMW: float; ARTX: float; ARTY: float


def configure(parameters, output):
    """Return one job's derived design. Nothing is read on import or written here."""
    OUT = Path(output)
    DXF = OUT / 'window.dxf'
    SPEC = OUT / 'design_spec.json'
    AI = OUT / output_formats.AI.filename
    PARAMS = parameters
    D = derive(PARAMS)

    # Named shorthands for the derived design. No literal millimetre value appears
    # below this block; change design_parameters.json instead.
    W, H = D['board_w'], D['board_h']
    IW, IH = D['inner_w'], D['inner_h']
    # 0.1.0 parameter files carry no size record; those were always outer-based.
    SIZE = PARAMS.get('size') or dict(basis='outer', requested_mm=[W, H])
    FW, SM, BW, LAP = D['frame_member'], D['leaf_member'], D['bar_width'], D['end_lap']
    LW, LH = D['leaf_w'], D['leaf_h']
    MINR = PARAMS['leaf']['min_height_to_width_ratio']
    LY0, LY1 = D['leaf_y0'], D['leaf_y1']
    OW, OH = D['open_w'], D['open_h']
    PX, PY = D['picture_x0'], D['picture_y0']
    PRW, PRH = D['picture_region_w'], D['picture_region_h']
    A3W, A3H = PARAMS['picture']['sheet_width'], PARAMS['picture']['sheet_height']
    PMG = PARAMS['picture']['region_margin']
    DEPTH, THK, R = D['pocket_depth'], D['thickness'], D['relief_radius']
    NLEAF, NV, NH = D['leaf_count'], D['n_vertical'], D['n_horizontal']
    GAP_OUT, GAP_MID = PARAMS['clearance']['frame_to_leaf'], PARAMS['clearance']['leaf_to_leaf']
    BL, BWD, BT = PARAMS['stock']['length'], PARAMS['stock']['width'], PARAMS['stock']['thickness']
    MARGIN, PGAP = PARAMS['stock']['edge_margin'], PARAMS['stock']['part_gap']
    LEAVES = [leaf_bounds(D, i) for i in range(NLEAF)]
    OPENINGS = [opening_bounds(D, i) for i in range(NLEAF)]
    SIZES = {k: (D['part_lengths'][k], D['part_widths'][k], D['part_counts'][k]) for k in D['part_lengths']}
    NPART = sum(D['part_counts'].values())
    # J1 frame corners, J2 sash corners, J3 lattice crossings, J4 lattice ends and seats.
    NPOCK = {'J1': 8, 'J2': 8 * NLEAF, 'J3': 2 * D['crossings_total'], 'J4': 4 * NLEAF * (NV + NH)}
    NPOCKT = sum(NPOCK.values())
    NSEAT = 2 * NLEAF * (NV + NH)
    NDOG = 2 * NSEAT
    POCKET_LAYER = f'POCKET_{DEPTH:g}MM'
    LAYERS = {'BOARD_BOUNDARY': (8, 35), 'CUT_THROUGH': (7, 35), POCKET_LAYER: (30, 25),
              'DOGBONE': (6, 25), 'HINGE_REF': (4, 18), 'LATCH_REF': (4, 18),
              'PART_ID': (7, 18), 'DIMENSIONS': (3, 18), 'GRAIN_DIRECTION': (3, 35),
              'ASSEMBLY_REFERENCE': (8, 18), 'JOINT_DETAILS_REF': (8, 18), 'NOTES': (7, 18)}

    FORMAT = formats.leaves(PARAMS)
    TITLE = formats.title(PARAMS)
    PICTURE = PARAMS["picture"]["enabled"]
    PICX = PX + (PRW - A3W) / 2
    PICY = PY + (PRH - A3H) / 2
    # A frame-type design (액자형) holds one artwork panel behind the fixed frame inside a back
    # frame cut from the same board. Other designs keep zeros here and draw nothing of it.
    ART = bool(PARAMS.get('artwork'))
    ARTW, ARTH = (D['artwork_w'], D['artwork_h']) if ART else (0., 0.)
    ARTT, ACOV = (D['artwork_thickness'], D['artwork_cover']) if ART else (0., 0.)
    AFIT, ASPC = (D['artwork_fit'], D['artwork_spacer']) if ART else (0., 0.)
    BMW = D['back_member'] if ART else 0.
    ARTX, ARTY = (D['artwork_x0'], D['artwork_y0']) if ART else (0., 0.)
    # The reference views start right of the board, so a longer board moves them.
    ASSEMBLY_ORIGIN = (BL + REFERENCE_GAP_X, ASSEMBLY_Y)
    OPENING_ORIGIN = (BL + REFERENCE_GAP_X, OPENING_Y)
    # Each member's assembly Z, the back face of its layer, for the joint and solid checks.
    PART_Z = {q.part_id: q.assembly_z for q in build_parts(D)}
    return Design(OUT=OUT, DXF=DXF, SPEC=SPEC, AI=AI, PARAMS=PARAMS, D=D, W=W, H=H, IW=IW, IH=IH, SIZE=SIZE,
                  FW=FW, SM=SM, BW=BW, LAP=LAP, LW=LW, LH=LH, MINR=MINR,
                  LY0=LY0, LY1=LY1, OW=OW, OH=OH, PX=PX, PY=PY, PRW=PRW, PRH=PRH,
                  A3W=A3W, A3H=A3H, PMG=PMG, DEPTH=DEPTH, THK=THK, R=R,
                  NLEAF=NLEAF, NV=NV, NH=NH, GAP_OUT=GAP_OUT, GAP_MID=GAP_MID,
                  BL=BL, BWD=BWD, BT=BT, MARGIN=MARGIN, PGAP=PGAP,
                  LEAVES=LEAVES, OPENINGS=OPENINGS, SIZES=SIZES, NPART=NPART,
                  NPOCK=NPOCK, NPOCKT=NPOCKT, NSEAT=NSEAT, NDOG=NDOG, POCKET_LAYER=POCKET_LAYER, LAYERS=LAYERS,
                  FORMAT=FORMAT, TITLE=TITLE, PICTURE=PICTURE, PICX=PICX, PICY=PICY,
                  ASSEMBLY_ORIGIN=ASSEMBLY_ORIGIN, OPENING_ORIGIN=OPENING_ORIGIN, PART_Z=PART_Z,
                  ART=ART, ARTW=ARTW, ARTH=ARTH, ARTT=ARTT, ACOV=ACOV, AFIT=AFIT, ASPC=ASPC,
                  BMW=BMW, ARTX=ARTX, ARTY=ARTY)


def load_spec(cfg):
    """Regenerate from the parameters so design_spec.json and the DXF cannot drift.

    Nothing is written here; build() replaces design_spec.json together with the
    DXF only after both validation phases pass.
    """
    s = build_spec(cfg.PARAMS)
    return s, {p['part_id']: p for p in s['parts']}


def local_to_assembly(p, g):
    return affine_transform(g, p['assembly_transform'])


def inverse_map(m):
    a, b, c, d, tx, ty = m
    det = a * d - b * c
    if abs(det) < 1e-12:
        raise ValueError('Singular assembly transform')
    return [d / det, -b / det, -c / det, a / det, (b * ty - d * tx) / det, (c * tx - a * ty) / det]


def hinge_axes(cfg):
    """Provisional vertical swing axes, midway between frame and leaf edges."""
    return [(cfg.FW + cfg.LEAVES[f.index][0]) / 2 if f.side == 'left'
            else (cfg.LEAVES[f.index][2] + cfg.W - cfg.FW) / 2 for f in cfg.FORMAT]


def hinge_heights(cfg):
    inset = cfg.PARAMS['hardware_reference']['hinge_inset_from_leaf_end']
    return [cfg.LY0 + inset, cfg.LY1 - inset]


def meeting_stile_centres(cfg):
    """Centre line of each leaf's handle-side stile, away from its hinges."""
    return [cfg.LEAVES[f.index][2] - cfg.SM / 2 if f.side == 'left'
            else cfg.LEAVES[f.index][0] + cfg.SM / 2 for f in cfg.FORMAT]


def hardware_records(cfg):
    hw = cfg.PARAMS['hardware_reference']; out = []
    ww, wi, hl = hw['wing_width'], hw['wing_inset'], hw['hinge_length']
    for form in cfg.FORMAT:
        side, pf, ps = form.side.upper(), form.fixed_stile, form.hinge_stile
        xf = cfg.FW - wi - ww if form.side == 'left' else cfg.W - cfg.FW + wi
        xs = cfg.LEAVES[form.index][0] + wi if form.side == 'left' else cfg.LEAVES[form.index][2] - wi - ww
        for idx, y in enumerate(hinge_heights(cfg), 1):
            hid = f'H-{side}-{idx}'
            for pid, x, wing in [(pf, xf, 'FIXED'), (ps, xs, 'SASH')]:
                out.append(dict(hardware_id=hid, part_id=pid, layer='HINGE_REF',
                                box=[x, y - hl / 2, x + ww, y + hl / 2], hardware_type='HINGE', wing=wing,
                                depth_ref_mm=hw['hinge_depth_ref']))
    hx = meeting_stile_centres(cfg); hwd, hht = hw['handle_width'], hw['handle_height']
    cy = (cfg.LY0 + cfg.LY1) / 2
    for i, (x, form) in enumerate(zip(hx, cfg.FORMAT), 1):
        pid = form.handle_stile
        out.append(dict(hardware_id=f'HANDLE-{i}', part_id=pid, layer='LATCH_REF',
                        box=[x - hwd / 2, cy - hht / 2, x + hwd / 2, cy + hht / 2], hardware_type='HANDLE'))
    cs = hw['catch_size']; sy = cfg.LY1 - hw['catch_inset_from_leaf_top']
    fy = cfg.H - cfg.FW + hw['catch_inset_from_frame_inner_top']
    for i, (x, form) in enumerate(zip(hx, cfg.FORMAT), 1):
        if cfg.NLEAF == 1:
            # Provisional catch above the handle on its opposite-hinge stile.
            fx = cfg.W - cfg.FW / 2 if form.side == 'left' else cfg.FW / 2
            placements = [(form.handle_stile, x, cy + hht + cs),
                          ('F01-2' if form.side == 'left' else 'F01-1', fx, cy + hht + cs)]
        else:
            placements = [(form.top_rail, x, sy), ('F02-2', x, fy)]
        for pid, cx, cc in placements:
            out.append(dict(hardware_id=f'CATCH-{i}', part_id=pid, layer='LATCH_REF',
                            box=[cx - cs / 2, cc - cs / 2, cx + cs / 2, cc + cs / 2], hardware_type='CATCH'))
    return out
