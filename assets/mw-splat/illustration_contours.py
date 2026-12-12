# SPDX-License-Identifier: MPL-2.0
"""Trace source colour boundaries and propose real native ellipses, points and strokes."""
import math
from pathlib import Path

import numpy as np
from PIL import Image


def traces(values, level):
    """Subpixel marching squares. Border crossings remain open curves."""
    mask = values >= level
    code = (mask[:-1, :-1].astype(np.int8) + 2*mask[:-1, 1:] +
            4*mask[1:, 1:] + 8*mask[1:, :-1])
    h, w = mask.shape
    links = {}
    segments = ((), ((3,0),), ((0,1),), ((3,1),), ((1,2),), (),
                ((0,2),), ((3,2),), ((2,3),), ((2,0),), (), ((2,1),),
                ((1,3),), ((1,0),), ((0,3),), ())
    for y, x in zip(*np.nonzero((code != 0) & (code != 15))):
        y, x = int(y), int(x)
        key = 2*(y*w+x)
        edge = (key, key+3, key+2*w, key+1)
        case = code[y, x]
        pairs = segments[case]
        if not pairs:
            center = np.mean(values[y:y+2, x:x+2]) >= level
            pairs = ((0,1),(2,3)) if (case==5) == center else ((3,0),(1,2))
        for a, b in pairs:
            u,v = edge[a],edge[b]
            links.setdefault(u, []).append(v)
            links.setdefault(v, []).append(u)
    def point(key):
        y, x = divmod(key//2, w)
        dy = key % 2
        lo, hi = values[y,x], values[y+dy,x+1-dy]
        mix = (level-lo)/(hi-lo) if hi!=lo else .5
        return (x+.5+(1-dy)*mix, y+.5+dy*mix)
    ends = [k for k, adj in links.items() if len(adj)==1]
    seen = set()
    for key in [*ends, *links.keys()]:
        if key in seen:
            continue
        arc = []
        here = key
        while here not in seen:
            arc.append(point(here))
            seen.add(here)
            onward = [q for q in links[here] if q not in seen]
            if not onward:
                break
            here = onward[0]
        closed = len(arc)>2 and key in links[here]
        if len(arc)>=6:
            yield np.array(arc, np.float64), closed


def fitted_ellipse(points, size):
    center = points.mean(0)
    scale = np.ptp(points, axis=0).max()
    if scale < 3:
        return None
    x,y = ((points-center)/scale).T
    design = np.column_stack((x*x, x*y, y*y, x, y, np.ones(len(x))))
    _, vectors = np.linalg.eigh(design.T @ design)
    a,b,c,d,e,f = vectors[:,0]
    q = np.array([[a,.5*b],[.5*b,c]])
    if np.linalg.det(q) < 1.e-7:
        return None
    mid = -.5*np.linalg.solve(q,[d,e])
    value = mid @ q @ mid-f
    if abs(value)<1.e-10:
        return None
    eig, axes = np.linalg.eigh(q/value)
    if eig[0]<=0:
        return None
    radii = scale / np.sqrt(eig)
    if radii[0] > 2.2*size or radii[1] < .45:
        return None
    offset = (np.column_stack((x,y))-mid) @ axes * scale
    distance = abs(np.sum((offset/radii)**2,axis=1)-1) / np.maximum(1.e-6,2*np.linalg.norm(offset/radii**2,axis=1))
    error = np.percentile(distance,85)
    if error>max(1.15, min(2.5, scale*.018)):
        return None
    coverage = (np.linalg.norm(np.diff(points, axis=0),axis=1).sum()/max(radii))
    if coverage<.28 and scale < .18*size:
        return None
    angle = -math.atan2(axes[1,0],axes[0,0])
    return [1, *(center+mid*scale), *radii, angle, .45]


def principal(points):
    mid = points.mean(axis=0)
    delta = points-mid
    _, vec = np.linalg.eigh(delta.T @ delta)
    u = vec[:,1]
    v = np.array([-u[1],u[0]])
    a,b = delta@u, delta@v
    lo,hi = np.quantile(a,[.015,.985])
    top,bottom = np.quantile(b,[.015,.985])
    return mid + .5*(lo+hi)*u + .5*(top+bottom)*v, u, v, (hi-lo)*.5, (bottom-top)*.5


def contour_bank(source, side, work):
    work = Path(work)
    path = work / f"contours-{side}.txt"
    if path.exists():
        return path
    scale = min(1.,side/max(source.size))
    size = tuple(max(1,round(x*scale)) for x in source.size)
    sample = np.asarray(source.resize(size,Image.Resampling.LANCZOS),np.float32)/255
    rgb = sample[...,:3]*sample[...,3:] + .5*(1-sample[...,3:])
    r,g,b = rgb.transpose(2,0,1)
    luma = .25*r+.57*g+.18*b
    fields = [(luma, np.linspace(.07,.95,14)),(r-b,np.linspace(-.54,.58,10)),
              (r-g,np.linspace(-.43,.51,10)),(b-g,np.linspace(-.40,.45,10)),
              (np.max(rgb,axis=2)-np.min(rgb,axis=2),[.105,.225,.36,.49])]
    if sample[...,3].min()<.98:
        fields.append((sample[...,3],[.18,.58,.88]))
    options = {}
    def add(q):
        kind,x,y,ex,ey,angle,soft=q
        w,h=size
        if ex<.38 or ey<.32 or not(-2*w<x<3*w and -2*h<y<3*h):
            return
        key=(kind,round(x*2/3),round(y*2/3),round(math.log(ex)*10),
             round(math.log(ey)*10),round((angle%(2*math.pi if kind==2 else math.pi))*13))
        options.setdefault(key,q)
    for field, levels in fields:
        for lev in levels:
            for points,closed in traces(field, lev):
                size0=len(points)
                if size0<8:
                    continue
                # Uniform arc spacing removes the sampling bias of diagonal gradients.
                distance=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(points,axis=0),axis=1))]
                if distance[-1]<5:
                    continue
                steps=np.linspace(0,distance[-1],min(96,max(7,round(distance[-1]/1.5))))
                arc=np.column_stack([np.interp(steps,distance,col) for col in points.T])
                n=len(arc)
                windows=[arc]
                if n>=14:
                    extended=np.concatenate((arc,arc),axis=0) if closed else arc
                    for frac in (.27,.53,.78):
                        length=max(7,round(n*frac))
                        for start in range(0, n if closed else n-length+1, max(5,round(n*.22))):
                            windows.append(extended[start:start+length])
                for j,part in enumerate(windows):
                    if len(part)<6:
                        continue
                    q=fitted_ellipse(part,max(size))
                    if q:
                        add(q)
                    mid,u,v,ex,ey=principal(part)
                    angle=-math.atan2(u[1],u[0])
                    if ex>2.1 and (ey<ex*.20 or (closed and j==0)):
                        add([1,*mid,ex,max(.59,ey),angle,.4])
                        if closed and j==0:
                            add([3,*mid,ex*1.16,max(.85,ey*1.16),angle,.65])
                        if ex>3 and ey<ex*.34:
                            # Thin dark or bright lines and tapered points.
                            for turn in (-1,1):
                                add([2,*mid,max(.73,ey*1.08),ex,angle+turn*math.pi/2,.5])
    bank=np.asarray(list(options.values()),float)
    if len(bank):
        np.savetxt(path,bank,fmt="%d %.5f %.5f %.5f %.5f %.7f %.3f")
    else:
        path.write_text("",encoding="ascii")
    return path
