# SPDX-License-Identifier: MPL-2.0
"""Seed thin, disconnected brushwork using straight runs along the source centreline."""
import math

import numpy as np

from low_count import box_average, resize_field


def centreline(mask):
    skeleton = np.pad(mask,1)
    for _ in range(min(mask.shape)):
        edits=0
        for alternate in (False,True):
            ring=(skeleton[:-2,1:-1],skeleton[:-2,2:],skeleton[1:-1,2:],skeleton[2:,2:],
                  skeleton[2:,1:-1],skeleton[2:,:-2],skeleton[1:-1,:-2],skeleton[:-2,:-2])
            neighbors=sum(r.astype(np.uint8) for r in ring)
            joins=sum((~r & ring[(i+1)%8]).astype(np.uint8) for i,r in enumerate(ring))
            n,e,s,w=ring[::2]
            if alternate:
                clear=(~(n&e&w))&(~(n&s&w))
            else:
                clear=(~(n&e&s))&(~(e&s&w))
            mid=skeleton[1:-1,1:-1]
            remove=mid&(neighbors>=2)&(neighbors<=6)&(joins==1)&clear
            edits+=np.count_nonzero(remove)
            mid[remove]=False
        if not edits:
            break
    return skeleton[1:-1,1:-1]


def thickness(mask):
    inside=np.pad(mask,1)
    dist=np.zeros(mask.shape,dtype=np.float32)
    while inside.any():
        dist+=inside[1:-1,1:-1]
        mid=inside[1:-1,1:-1]
        smaller=mid&inside[1:-1,:-2]&inside[1:-1,2:]&inside[:-2,1:-1]&inside[2:,1:-1]
        mid[:]=smaller
    return np.maximum(.6,dist*.88-.10)


def line_bank(mask):
    skeleton=centreline(mask)
    ys,xs=np.nonzero(skeleton)
    if len(xs)<8:
        return []
    radii=thickness(mask)[ys,xs]
    candidates={}
    h,w=mask.shape
    for angle in np.arange(64)*math.pi/64:
        c,s=math.cos(angle),math.sin(angle)
        u=xs*c+ys*s
        v=-xs*s+ys*c
        bins=np.rint(v/1.75).astype(int)
        order=np.lexsort((u,bins))
        breaks=(np.diff(bins[order])!=0)|(np.diff(u[order])>3.25)
        for group in np.split(order,np.flatnonzero(breaks)+1):
            if len(group)<4:
                continue
            # A plume and its much thinner stalk may share a tangent. Give
            # each its own candidate as well as keeping the continuous run.
            middle=np.median(radii[group])
            thick=radii[group]>max(1.5,1.45*middle)
            segments=[group]
            if np.any(thick):
                segments.extend(np.split(group,np.flatnonzero(np.diff(thick))+1))
            for part in segments:
                if len(part)<4:
                    continue
                lo,hi=u[part[0]],u[part[-1]]
                length=hi-lo+1
                halfwidth=float(np.median(radii[part]))
                if length<max(3.8,halfwidth*2.4):
                    continue
                p=(lo+hi)*.5
                q=float(np.median(v[part]))
                x,y=p*c-q*s+.5,p*s+q*c+.5
                key=(round(x/2),round(y/2),round(angle/.12),round(length/3))
                rank=length*min(2.,halfwidth)
                value=(rank,x,y,length*.5,halfwidth,-angle)
                if key not in candidates or rank>candidates[key][0]:
                    candidates[key]=value
    return sorted(candidates.values(),reverse=True)[:360]


def traced_seed(ir,reference,focus,budget):
    from native_layers import precise_patch, solid_row
    h,w=reference.shape[:2]
    s=min(1.,150/max(h,w))
    dims=max(2,round(w*s)),max(2,round(h*s))
    target=resize_field(reference,dims)
    alpha=target[...,3]
    mask=alpha>.48
    # Dense silhouettes already have region/ellipse candidates. Here the
    # covered area has many narrow, separated brushmarks.
    density=box_average(mask.astype(np.float32),3)
    if mask.sum()<10 or float((density[mask]<.62).mean())<.30:
        return None
    lines=line_bank(mask)
    if not lines:
        return None
    priority=resize_field(focus[...,None],dims)[...,0]
    weight=(1+priority)*(1+7.5*mask*(1-density)**2+1.3*(alpha<.08))
    bank=[]
    for _,x,y,ex,ey,angle in lines:
        for kind,a,b,rot in (("rectangle",ex,ey*.88,angle),("ellipse",ex*1.06,ey*1.15,angle),
                              ("triangle",ey*1.38,ex*1.04,angle-math.pi/2),
                              ("triangle",ey*1.38,ex*1.04,angle+math.pi/2)):
            row=solid_row(kind,x,y,a,b,rot,dims)
            patch=precise_patch(row,dims)
            if patch is None:
                continue
            roi,k=patch
            painted=k*target[roi][...,3]
            if painted.sum()<2. or painted.sum()<k.sum()*.61:
                continue
            straight=np.einsum("ij,ijk->k",k,target[roi][...,:3])/painted.sum()
            opacity=float(np.clip(np.sum(k*alpha[roi]**2)/painted.sum()*1.06,.1,1))
            color=np.array([*np.clip(straight,0,1)*opacity,opacity],dtype=np.float32)
            bank.append(({**row,"color":color.tolist()},roi,k[...,None],color))
    canvas=np.empty_like(target)
    canvas[:]=ir["background"]
    rows=[]
    for _ in range(budget):
        diff=target-canvas
        winner,gain_best=None,0.
        for i,(_,roi,k,color) in enumerate(bank):
            delta=k*(color-color[3]*canvas[roi])
            gains=np.einsum("ij,ijk,ijk->k",weight[roi],delta,2*diff[roi]-delta)
            gain=float(gains[:3].sum()+3*gains[3])
            if gain>gain_best:
                winner,gain_best=i,gain
        if winner is None:
            break
        row,roi,k,color=bank.pop(winner)
        canvas[roi]+=k*(color-color[3]*canvas[roi])
        rows.append(row)
    return {**ir,"splats":rows} if rows else None
