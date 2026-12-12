# SPDX-License-Identifier: MPL-2.0
"""Fit hollow elliptical ink and attached strokes with existing native primitives."""
import math

import numpy as np

from flat_seed import components
from low_count import resize_field, shape_row
from native_layers import compose, precise_patch, solid_row
from outline_refine import ContourCheck


def hole_model(reference):
    h,w=reference.shape[:2]
    alpha=reference[...,3]
    if alpha.min()>.12 or np.count_nonzero(alpha>.8)<20:
        return
    enclosed=[(ys,xs) for ys,xs in components(alpha<.5,18)
              if xs.min()>0 and ys.min()>0 and xs.max()<w-1 and ys.max()<h-1]
    if not enclosed:
        return
    ys,xs=max(enclosed,key=lambda item:len(item[0]))
    points=np.column_stack((xs+.5,ys+.5))
    center=points.mean(axis=0)
    values,axes=np.linalg.eigh(np.cov((points-center).T,bias=True))
    radius=2*np.sqrt(np.maximum(0.,values))
    if radius.min()<4 or radius.max()>2.4*radius.min():return
    normalized=(points-center)@axes/radius
    if np.abs(np.percentile(np.linalg.norm(normalized,axis=1),[50,98])-[.707,.990]).max()>.05:return
    ys,xs=np.indices((h,w)); all_points=np.stack((xs+.5,ys+.5),axis=-1)
    local=(all_points-center)@axes/radius
    rho=np.linalg.norm(local,axis=-1)
    ang=np.arctan2(local[...,1],local[...,0])%(2*np.pi)
    width=[]
    for i in range(64):
        sample=(ang>=2*math.pi*i/64)&(ang<2*math.pi*(i+1)/64)&(alpha>.5)
        if sample.any():width.append(np.percentile(rho[sample],92))
    if len(width)<54:return
    ratio=np.median(width)
    if not 1.02<ratio<1.8:return
    # Radial maxima from a handle are outliers. Recover the outer boundary at
    # half opacity via subpixel interpolation along each ray.
    theta=np.arange(96)*2*np.pi/96
    rgrid=np.linspace(.78,min(2.5,ratio*1.7),220)
    grid=((np.stack((np.cos(theta),np.sin(theta)),axis=-1)[:,None,:]*radius*rgrid[None,:,None])@axes.T)+center-.5
    xgrid,ygrid=grid[...,0],grid[...,1]
    x0,y0=np.floor(xgrid).astype(int),np.floor(ygrid).astype(int)
    dx,dy=xgrid-x0,ygrid-y0
    samples=0
    for xx in (0,1):
        for yy in (0,1):
            samples=samples+alpha[np.clip(y0+yy,0,h-1),np.clip(x0+xx,0,w-1)]*(dx if xx else 1-dx)*(dy if yy else 1-dy)
    visible=samples>.5
    rays=visible.any(axis=1)
    inside=np.median(rgrid[visible[rays].argmax(axis=1)])
    outside=np.median(rgrid[len(rgrid)-1-visible[rays,::-1].argmax(axis=1)])
    paint=(rho>inside-.015)&(rho<outside+.015)&(alpha>.94)
    if paint.sum()<12:return
    tint=np.median(reference[paint,:3]/alpha[paint,None],axis=0)
    if np.quantile(np.abs(reference[paint,:3]/alpha[paint,None]-tint).max(axis=1),.88)>.065:return
    color=[*map(float,tint),1.]
    # Recover attachments independently of the regular ring, extending them
    # to the centre line so joints overlap without a visible notch.
    attach=[]
    for ry,rx in components((rho>outside+.025)&(alpha>.5),5):
        pts=np.column_stack((rx+.5,ry+.5))
        cen=pts.mean(axis=0)
        values2,arr=np.linalg.eigh(np.cov((pts-cen).T,bias=True))
        if values2.max()<2*values2.min():return
        direction=arr[:,1]
        if (cen-center)@direction<0:direction=-direction
        normal=np.array([-direction[1],direction[0]])
        along=(pts-cen)@direction
        norm=(pts-cen)@normal
        lo,hi=along.min()-.5,along.max()+.5
        section=np.arange(lo,-2*max(w,h),-.25)
        cross=np.linalg.norm(((cen+section[:,None]*direction-center)@axes)/radius,axis=1)<(outside+inside)*.5
        if not cross.any():return
        lo=section[cross.argmax()]
        join=cen+np.linspace(lo,along.min(),12)[:,None]*direction
        if np.mean(alpha[np.clip(join[:,1].astype(int),0,h-1),np.clip(join[:,0].astype(int),0,w-1)]>.4)<.80:
            return
        angle=-math.atan2(direction[1],direction[0])
        thick=np.percentile(norm,99)-np.percentile(norm,1)+.85
        near=(np.abs((all_points-cen)@normal)<thick+3)&(rho>outside+.04)&((all_points-cen)@direction>lo-2)
        best=None
        for end_adjust in (-.65,0.,.65):
            tip=hi+end_adjust
            for size_adjust in (-.55,0.,.55):
                half=(thick+size_adjust)*.5
                for rounded in (False,True):
                    joint=tip-half if rounded else tip
                    c=cen+(lo+joint)*.5*direction
                    rows=[{**solid_row("rectangle",*c,(joint-lo)*.5,half,angle,(w,h)),"color":color}]
                    if rounded:
                        ec=cen+joint*direction
                        rows.append({**solid_row("ellipse",*ec,half,half,0.,(w,h)),"color":color})
                    sample=np.zeros_like(alpha)
                    for row in rows:
                        roi,k=precise_patch(row,(w,h))
                        sample[roi]+=(1-sample[roi])*k
                    cost=float(np.mean((sample[near]-alpha[near])**2))+.00025*int(rounded)
                    if best is None or cost<best[0]:best=(cost,rows)
        attach.extend(best[1])
    return center,axes,radius,inside,outside,attach,color

def ring_models(seed,reference,budget,hole):
    h,w=reference.shape[:2]
    center,axes,radius,inside,outside,attachments,color=hole
    slots=budget-len(attachments)
    if slots<5:return
    quantities={slots,max(5,round(slots*.82))}
    quantities.update(x for x in (10,12,16,20) if x<=slots)
    for n in sorted(quantities):
        for phase in (0.,.25,.5,.75):
            theta=(np.arange(n)+phase)*2*np.pi/n
            unit=np.stack((np.cos(theta),np.sin(theta)),axis=-1)
            pos=(unit*radius)@axes.T
            tangent=(np.stack((-unit[:,1],unit[:,0]),axis=-1)*radius)@axes.T
            angled=[-math.atan2(y,x) for x,y in tangent]
            direction=tangent/np.linalg.norm(tangent,axis=1)[:,None]
            radial_height=np.abs(pos[:,0]*direction[:,1]-pos[:,1]*direction[:,0])
            mid=(inside+outside)*.5
            # Share faceting error between chord midpoints and joints.
            for placement in (.42,.62):
                centres=center+pos*(1-placement*(1-np.cos(np.pi/n)))*mid
                for kind,length,width in (("rectangle",1.02,1.),("rectangle",1.07,1.),("ellipse",1.35,1.13),
                         ("ellipse",1.52,1.08),("splat",1.13,1.08),("splat",1.19,1.025)):
                    rows=list(attachments)
                    for c,t,r,a in zip(centres,tangent,radial_height,angled):
                        ex=np.linalg.norm(t)*np.sin(np.pi/n)*mid*length
                        ey=r*(outside-inside)*.5*width
                        if kind=="splat":
                            row=shape_row((*c,ex,ey,a,.18),(w,h))
                        else:row=solid_row(kind,*c,ex,ey,a,(w,h))
                        rows.append({**row,"color":color})
                    yield {**seed,"splats":rows}


def hollow_candidates(seed,reference,display_width,budget):
    if budget<6 or seed["background"][3]>.004:
        return []
    height,width=reference.shape[:2]
    density=min(1.,176/max(width,height))
    dims=max(2,round(width*density)),max(2,round(height*density))
    target=resize_field(reference,dims) if density<1 else reference
    hole=hole_model(target)
    if hole is None:
        return []
    check=ContourCheck(target,display_width)
    solid=target[...,3]>.98
    choices=[]
    for model in ring_models(seed,target,min(budget,26),hole):
        drawn=compose(model,*dims)
        errors=check.measure(drawn)
        count=errors["burr_regions"]+errors["burr_regions_2x"]
        colour=float(np.mean(np.abs(drawn-target)))
        pinholes=float((drawn[...,3][solid]<.9).mean()) if solid.any() else 0.
        choices.append((model,count,errors["peak_burr"],colour+.02*pinholes))
    if not choices:
        return []
    # Keep the best visual fit and the cleanest geometry; make both available
    # to the full resolution checks, which also inspect thin ink and real gaps.
    best=min(choices,key=lambda c:c[3])
    smooth=min(choices,key=lambda c:(c[1],round(c[2],1),c[3]))
    clean=[c for c in choices if not c[1]]
    selected=[best,smooth]
    if clean:
        selected.append(min(clean,key=lambda c:(len(c[0]["splats"]),c[3])))
    result=[]
    for candidate in selected:
        if all(candidate[0] is not m for m in result):
            result.append(candidate[0])
    # In narrow rings a fraction of a pixel changes how much of the hole and
    # the ink survive at display size. Keep jointly clean alternatives so the
    # caller can compare their actual gap fill and thin-stroke coverage.
    fixed=len(hole[-2])
    center=hole[0]/np.asarray(dims)
    cx,cy=float(center[0]),float(1-center[1])
    for seed_model in list(result):
        if check.measure(compose(seed_model,*dims))["peak_burr"]>.16:
            continue
        for thickness in (.975,.982,.987,.992,.997,1.003,1.01):
            for radial in (.998,1.,1.002):
                rows=list(seed_model["splats"][:fixed])
                for row in seed_model["splats"][fixed:]:
                    x,y=row["pos"]
                    rows.append({**row,"pos":[cx+(x-cx)*radial,cy+(y-cy)*radial],
                                 "scale":[row["scale"][0],row["scale"][1]*thickness]})
                model={**seed_model,"splats":rows}
                preview=check.measure(compose(model,*dims))
                if preview["burr_regions"] or preview["burr_regions_2x"]:
                    continue
                direct=check.measure(None,draw_at=lambda dw:compose(model,dw,max(1,round(dw*dims[1]/dims[0]))))
                if not (direct["burr_regions"] or direct["burr_regions_2x"]):
                    result.append(model)
    return result

