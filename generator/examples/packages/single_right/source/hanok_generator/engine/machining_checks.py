"""Measure actual pocket/relief unions on each part and shared depth interval."""
from collections import defaultdict
from itertools import combinations
import math
from shapely.geometry import LineString
from shapely.ops import unary_union
from .cad_helpers import meta
from .numeric_policy import LENGTH_TOL_MM, curve_error


def cut_interval(data, thickness):
    depth = data['depth_mm']
    if depth <= 0 or depth > thickness+LENGTH_TOL_MM:
        raise ValueError('Invalid machining depth')
    if data['machining_face'] == 'A':
        return thickness-depth, thickness
    if data['machining_face'] == 'B':
        return 0., depth
    raise ValueError('Unknown machining face')


def _bbox_distance(a, b):
    dx = max(0., a[0]-b[2], b[0]-a[2])
    dy = max(0., a[1]-b[3], b[1]-a[3])
    return math.hypot(dx, dy) if dx and dy else (dx or dy)


def _edge_distances(geom, bounds, x0, y0, x1, y1, edges):
    gx0, gy0, gx1, gy1 = bounds
    if gx0 >= x0 and gx1 <= x1 and gy0 >= y0 and gy1 <= y1:
        return {'U_MIN': gx0-x0, 'U_MAX': x1-gx1, 'V_MIN': gy0-y0, 'V_MAX': y1-gy1}
    return {name: geom.distance(edge) for name, edge in edges.items()}


def measure_machining(pockets, dogs, geometry, part_geometry, thickness):
    children=defaultdict(list)
    for e in dogs:
        children[meta(e)['parent_pocket']].append(e)
    part_bounds={}
    part_edges={}
    for pid, pg in part_geometry.items():
        x0,y0,x1,y1=pg.bounds
        part_bounds[pid]=(x0,y0,x1,y1)
        part_edges[pid]={'U_MIN':LineString([(x0,y0),(x0,y1)]),'U_MAX':LineString([(x1,y0),(x1,y1)]),
                         'V_MIN':LineString([(x0,y0),(x1,y0)]),'V_MAX':LineString([(x0,y1),(x1,y1)])}
    groups=defaultdict(list)
    edge_failures=[];edge_measurements=[]
    for e in pockets:
        data=meta(e);pid=data['part_id'];fid=data['feature_id']
        kids=children[fid]
        nominal=geometry[e.dxf.handle]
        if kids:
            entities=[e]+kids
            cut=unary_union([geometry[q.dxf.handle] for q in entities])
            error=max(curve_error(q) for q in entities)
        else:
            cut=nominal
            error=curve_error(e)
        z0,z1=cut_interval(data,thickness)
        cut_bounds=cut.bounds
        groups[pid].append(dict(id=fid,joint=data['joint'],geometry=cut,bounds=cut_bounds,error=error,z0=z0,z1=z1))
        x0,y0,x1,y1=part_bounds[pid]
        edges=part_edges[pid]
        nom_dists=_edge_distances(nominal,nominal.bounds,x0,y0,x1,y1,edges)
        measured_open={name for name,dist in nom_dists.items() if dist<=LENGTH_TOL_MM}
        declared_open=set(data.get('open_edges',[]))
        if measured_open != declared_open:
            edge_failures.append(dict(part_id=pid,feature_id=fid,reason='open-edge intent differs from nominal geometry',
                                      declared=sorted(declared_open),measured=sorted(measured_open)))
        cut_dists=nom_dists if cut is nominal else _edge_distances(cut,cut_bounds,x0,y0,x1,y1,edges)
        for name,distance in cut_dists.items():
            if name in declared_open:
                continue
            row=dict(part_id=pid,feature_id=fid,edge=name,distance_mm=distance,
                     uncertainty_mm=error+LENGTH_TOL_MM)
            edge_measurements.append(row)
            if distance<=row['uncertainty_mm']:
                edge_failures.append(row)
    pairs_compared=0;closest=None;connections=[]
    for pid,cuts in groups.items():
        for a,b in combinations(cuts,2):
            shared=min(a['z1'],b['z1'])-max(a['z0'],b['z0'])
            if shared<=LENGTH_TOL_MM:
                continue
            pairs_compared+=1
            uncertainty=a['error']+b['error']+LENGTH_TOL_MM
            lower=_bbox_distance(a['bounds'],b['bounds'])
            if lower>uncertainty and closest is not None and lower>=closest['distance_mm']:
                continue
            distance=a['geometry'].distance(b['geometry'])
            row=dict(part_id=pid,features=[a['id'],b['id']],joints=[a['joint'],b['joint']],
                     shared_cut_depth_mm=shared,distance_mm=distance,uncertainty_mm=uncertainty)
            if closest is None or distance<closest['distance_mm']:
                closest=row
            if distance<=uncertainty:
                row['overlap_area_mm2']=a['geometry'].intersection(b['geometry']).area
                row['reason']='overlap, contact, or separation within numerical uncertainty'
                connections.append(row)
    edge_closest=min(edge_measurements,key=lambda q:q['distance_mm']) if edge_measurements else None
    return dict(
        separated=not connections,non_open_edges_preserved=not edge_failures,
        separation=dict(pairs_compared=pairs_compared,closest_pair=closest,connections=connections,
                        method='each nominal pocket union its own reliefs; same part and overlapping actual cut-depth intervals'),
        edges=dict(edges_compared=len(edge_measurements),closest_edge=edge_closest,failures=edge_failures),
        manufacturing_assessment=dict(
            status='PENDING',
            machined_web=dict(measured_mm=closest['distance_mm'] if closest else None,required_minimum_mm=None),
            edge_web=dict(measured_mm=edge_closest['distance_mm'] if edge_closest else None,required_minimum_mm=None),
            remaining_thickness=dict(measured_mm=min(thickness-meta(e)['depth_mm'] for e in pockets),required_minimum_mm=None),
            reason='Material/process-qualified minima and fit coupons are not supplied. Geometric separation is not strength or manufacturing approval.'))
