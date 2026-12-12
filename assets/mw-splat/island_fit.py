# SPDX-License-Identifier: MPL-2.0
"""Allocate native paint to visible islands and branches before adding smaller accents."""
import math

import numpy as np

from flat_seed import components, region_shape
from low_count import resize_field, shape_row
from native_layers import precise_patch, solid_row
from stroke_seed import centreline


def skeleton_paths(mask):
    skeleton = centreline(mask)
    coords = set(zip(*np.nonzero(skeleton)))
    links = {}
    for y,x in coords:
        neighbors=[]
        for dy,dx in ((-1,0),(0,-1),(0,1),(1,0),(-1,-1),(-1,1),(1,-1),(1,1)):
            other=(y+dy,x+dx)
            if other not in coords:
                continue
            if dx and dy and ((y,x+dx) in coords or (y+dy,x) in coords):
                continue
            neighbors.append(other)
        links[(y,x)]=neighbors
    visited=set()
    terminals=sorted(p for p in links if len(links[p])!=2)
    for start in terminals+sorted(coords):
        for second in links[start]:
            if (start,second) in visited:
                continue
            path=[start,second]
            visited.update(((start,second),(second,start)))
            while len(links[path[-1]])==2:
                choices=[point for point in links[path[-1]] if (path[-1],point) not in visited]
                if not choices:
                    break
                point=choices[0]
                visited.update(((path[-1],point),(point,path[-1])))
                path.append(point)
            if len(path)>=4:
                yield np.asarray(path,dtype=np.float32)


def branch_groups(mask, unit):
    y,x=np.nonzero(mask)
    if len(y)<22:
        return
    coords=np.column_stack((y,x)).astype(np.float32)
    paths=list(skeleton_paths(mask))
    if not paths:
        return
    spine=np.concatenate(paths)
    nearest=[]
    for offset in range(0,len(coords),192):
        delta=coords[offset:offset+192,None,:]-spine[None,:,:]
        nearest.extend(np.argmin(np.einsum("ijk,ijk->ij",delta,delta),axis=1))
    nearest=np.asarray(nearest)
    start=0
    for path in paths:
        belong=(nearest>=start)&(nearest<start+len(path))
        local=nearest-start
        start+=len(path)
        def pieces(lo,hi):
            delta=path[hi]-path[lo]
            length=np.linalg.norm(delta)
            indices=np.flatnonzero(belong&(local>=lo-1)&(local<=hi+1))
            if len(indices)<4 or hi-lo<3:
                return
            yield y[indices],x[indices]
            if hi-lo<8:
                return
            segment=path[lo:hi+1]-path[lo]
            normal=np.array([-delta[1],delta[0]])/max(.1,length)
            bend=np.abs(segment@normal)
            allowed=max(.65*unit,.38*len(indices)/max(1,len(segment)))
            pivot=lo+int(np.argmax(bend[2:-2]))+2
            if bend[pivot-lo]>allowed or length<.68*(hi-lo):
                yield from pieces(lo,pivot)
                yield from pieces(pivot,hi)
        yield from pieces(0,len(path)-1)


def local_shapes(ys,xs,dims):
    overlap,best=region_shape(ys,xs,dims)
    if overlap<.33:
        return []
    x,y=xs+.5,ys+.5
    dx,dy=x-x.mean(),y-y.mean()
    angle=.5*math.atan2(2*np.sum(dx*dy),np.sum(dx*dx-dy*dy))
    c,s=math.cos(angle),math.sin(angle)
    u,v=x*c+y*s,-x*s+y*c
    p,q=(u.min()+u.max())*.5,(v.min()+v.max())*.5
    cx,cy=p*c-q*s,p*s+q*c
    ex,ey=(np.ptp(u)+1)*.5,(np.ptp(v)+1)*.5
    rows=[best,solid_row("ellipse",cx,cy,ex*1.03,ey*1.03,-angle,dims),
          shape_row((cx,cy,ex*1.09,ey*1.10,-angle,.22),dims)]
    if ex>2.1*ey:
        rows.extend(solid_row("triangle",cx,cy,ey*1.24,ex*1.03,-angle+turn,dims)
                    for turn in (-math.pi/2,math.pi/2))
    return rows


def island_seed(template, reference, focus, display_width, budget):
    h,w=reference.shape[:2]
    density=min(1.,150/max(h,w))
    dims=max(2,round(w*density)),max(2,round(h*density))
    target=resize_field(reference,dims)
    alpha=target[...,3]
    if template["background"][3]>.08 or alpha.min()>.08 or alpha.max()<.18:
        return None
    unit=dims[0]/(display_width or dims[0])
    body=alpha>max(.08,.32*float(alpha.max()))
    components_list=sorted(components(body,max(3,round(.4*unit**2))),key=lambda g:-len(g[0]))
    if not components_list:
        return None
    relevant=[g for g in components_list if alpha[g].sum()>=max(1.6,.0009*alpha.sum())]
    if not relevant or len(relevant)>budget or (len(relevant)==1 and body.mean()>.42):
        return None
    straight=target[...,:3]/np.maximum(alpha[...,None],.0001)
    priority=resize_field(focus[...,None],dims)[...,0]
    weight=(1+priority)*(1+2.0*(alpha<.04))
    channels=np.array([1.,1.,1.,3.5],np.float32)
    bank=[]
    forced=[]
    seen=set()

    def add(ys,xs,color=None):
        if len(ys)<3:
            return []
        ids=[]
        ink=np.mean(target[ys,xs,:3],axis=0)/max(.001,float(alpha[ys,xs].mean())) if color is None else color
        ink=np.clip(ink,0,1)
        a=float(np.quantile(alpha[ys,xs],.90))
        if a>.97:a=1.
        tint=np.asarray([*(a*ink),a],np.float32)
        for row in local_shapes(ys,xs,dims):
            ident=(row.get("kind","splat"),*(round(float(v),3) for v in (*row["pos"],*row["size"],*row["scale"],row["rot"],*tint)))
            if ident in seen:continue
            seen.add(ident)
            patch=precise_patch(row,dims)
            if patch is None:continue
            roi,k=patch
            score=float(np.sum(k*alpha[roi]))/max(.01,float(k.sum()))
            if score<.40*a:continue
            ids.append(len(bank))
            bank.append(({**row,"color":tint.tolist()},roi,k[...,None],tint))
        return ids

    for ys,xs in relevant:
        weight[ys,xs]+=min(4.,.12*alpha.sum()/len(ys))
        ids=add(ys,xs)
        if ids and len(relevant)>1:
            forced.append(ids)
        mask=np.zeros_like(body)
        mask[ys,xs]=True
        if np.ptp(xs)+np.ptp(ys)>12:
            for yy,xx in branch_groups(mask,unit):
                add(yy,xx)
    # Separate chromatic regions so ink, inner glints and light leaf heads
    # can be fitted independently from the silhouette.
    chosen=body & (alpha>max(.20,float(alpha.max())*.55))
    colors=straight[chosen]
    if len(colors):
        bins=np.minimum(15,(colors.clip(0,1)*16).astype(np.int32))
        codes=bins[:,0]*256+bins[:,1]*16+bins[:,2]
        mass=np.bincount(codes,minlength=4096)
        palette=[]
        for code in np.argsort(-mass):
            if len(palette)>=min(18,budget) or mass[code]<3:break
            color=np.median(colors[codes==code],axis=0)
            if any(np.max(np.abs(color-v))<.088 for v in palette):continue
            palette.append(color)
            close=body & (np.max(np.abs(straight-color),axis=2)<.10)
            for ys,xs in components(close,max(3,round(.0009*body.sum()))):
                add(ys,xs,color)
    if not bank:return None
    canvas=np.empty_like(target)
    canvas[:]=template["background"]
    rows=[];used=set()
    def paint(indices):
        best=None;best_gain=1.e-6
        for i in indices:
            if i in used:continue
            row,roi,k,color=bank[i]
            delta=k*(color-color[3]*canvas[roi])
            gain=float(np.einsum("ij,ijk,ijk,k->",weight[roi],delta,2*(target[roi]-canvas[roi])-delta,channels))
            if gain>best_gain:best,best_gain=i,gain
        if best is not None:
            row,roi,k,color=bank[best]
            canvas[roi]+=k*(color-color[3]*canvas[roi])
            rows.append(row)
            used.add(best)
        return best is not None
    for indices in forced:
        paint(indices)
    while len(rows)<budget and paint(range(len(bank))):
        pass
    return {**template,"splats":rows} if rows else None
