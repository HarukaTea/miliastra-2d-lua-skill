# SPDX-License-Identifier: MPL-2.0
"""Repaint the continuous skin surface under the portrait details."""
import math

import numpy as np
from PIL import Image, ImageFilter

from flat_seed import components
from illustration_fit import compose, reference, render_in_order, remove_costs, visible, weights
from illustration_seams import edge_context, interior_brushes, paint_cost
from illustration_surfaces import wash
from joint_refine import fitted_colors
from low_count import shape_row, unpack_row
from native_layers import precise_patch, quantize


def skin_domain(target, pair):
    """Find the connected face below the eyes, excluding eyelids and dark hair."""
    h, w = target.shape[:2]
    a, b = np.array([v[:2] for v in pair])*[w,h]
    direction=b-a
    span=np.linalg.norm(direction)
    side=direction/span
    down=np.array([-side[1],side[0]])
    center=(a+b)/2
    y,x=np.mgrid[:h,:w]+.5
    coords=np.stack((x-center[0],y-center[1]),axis=-1)
    across=coords@side/span
    depth=coords@down/span
    r,g,blue=target[...,:3].transpose(2,0,1)
    central=(abs(across)<.15)&(depth>.22)&(depth<.52)
    if central.sum()<9:
        return None
    skin=np.quantile(target[central,:3],.68,axis=0)
    if min(skin)<.68 or skin[0]<.84:
        return None
    warm=(r>skin[0]-.10)&(g>skin[1]-.235)&(blue>skin[2]-.23)&(abs(blue-g)<.17)
    scope=(abs(across)<.86)&(depth>-.19)&(depth<1.01)
    eyelids=np.zeros((h,w),bool)
    for cx,cy,dx,dy,_ in pair:
        eyelids|=((x-cx*w)/(dx*w*.71+2))**2+((y-cy*h)/(dy*h*.59+2))**2<1.
    best=None
    for yy,xx in components(warm&scope&~eyelids,int(.08*span**2)):
        contact=np.count_nonzero(central[yy,xx])
        if contact==0:continue
        score=contact+len(xx)*.08
        if best is None or score>best[0]:best=score,yy,xx
    if best is None:
        return None
    _,yy,xx=best
    support=np.zeros((h,w),np.uint8);support[yy,xx]=255
    original=Image.fromarray(support)
    # The detection includes small holes from line art. The draw-order and
    # original contrast protect the mouth, while the matte covers the skin behind it.
    radius=max(1,round(span*.017))
    filled=original.filter(ImageFilter.MaxFilter(2*radius+1)).filter(ImageFilter.MinFilter(2*radius+1))
    allowed=np.asarray(filled,np.float32)/255
    allowed[eyelids]=0
    safe=Image.fromarray(np.uint8(allowed*255)).filter(ImageFilter.MinFilter(2*radius+1))
    safe=safe.filter(ImageFilter.GaussianBlur(max(.75,.012*float(span))))
    return allowed,np.asarray(safe,np.float32)/255,(a,b,center,span,across,depth,skin)


def wash_brushes(target, matte, features, current):
    """Offer brush sizes measured from the unobstructed portions of the face."""
    h,w=matte.shape
    a,b,center,span,across,depth,skin=features
    heading=-math.atan2(b[1]-a[1],b[0]-a[0])
    u=(b-a)/span;v=np.array([-u[1],u[0]])
    rgb=target[...,:3]
    error=np.linalg.norm(target[...,:3]-current[...,:3],axis=2)
    trouble=np.maximum(0,edge_context(current[...,:3])-1.20*edge_context(rgb)-.006)
    heat=(error+2.5*trouble)*matte
    sites=[]
    for j in np.argsort(-heat.ravel()):
        y,x=divmod(int(j),w)
        if heat[y,x]<.017 or len(sites)>=24:break
        if all((x-sx)**2+(y-sy)**2>(span*.067)**2 for sx,sy in sites):
            sites.append((x,y))
    for y in (.23,.40,.57,.71):
        for x in (-.31,0.,.31):
            pt=(center+span*(x*u+y*v)).astype(int)
            if 0<=pt[0]<w and 0<=pt[1]<h and matte[pt[1],pt[0]]>.2:
                sites.append(tuple(pt))
    for x,y in sites:
        ink=np.median(rgb[max(0,y-1):y+2,max(0,x-1):x+2],axis=(0,1))
        for ex,ey in ((.24,.16),(.34,.23),(.34,.12),(.12,.24),(.18,.10),(.43,.23),(.45,.33),(.20,.30),(.34,.35),(.59,.26),(.69,.20)):
            for softness in (.48,.91):
                row=shape_row((x+.5,y+.5,ex*span,ey*span,heading,softness),(w,h))
                yield {**row,"color":[*ink,1.]}
        yield from interior_brushes(rgb,np.array([x,y]),(w,h))
    # Locate the lower-frequency cheek pigment independently on both sides.
    # Read its relative strength from the source rather than assuming a blush colour.
    response=np.maximum(0.,(rgb[...,0]-rgb[...,1])-(skin[0]-skin[1])-.017)
    for sign in (-1.,1.):
        zone=(across*sign>.13)&(across*sign<.72)&(depth>.13)&(depth<.65)
        density=matte*zone*response**2
        yy,xx=np.nonzero(density>.00007)
        if len(xx)<15:continue
        xy=np.column_stack((xx+.5,yy+.5));power=density[yy,xx]
        mid=np.average(xy,axis=0,weights=power);delta=xy-mid
        val,axis=np.linalg.eigh((delta*power[:,None]).T@delta/power.sum())
        heading=-math.atan2(axis[1,1],axis[0,1])
        ink=np.average(rgb[yy,xx],axis=0,weights=power)
        for factor in (1.55,2.15,2.9):
            ex,ey=np.sqrt(np.maximum(.4,val[::-1]))*factor
            row=shape_row((*mid,ex,ey,heading,.92),(w,h))
            yield {**row,"color":[*ink,1.]}


def rebuild_skin_underpaint(model,target,matte,keep_eyes,context,tone):
    """Replace unsupported edges in existing coats before adding new paint."""
    h,w=matte.shape;dims=(w,h);rgb=target[...,:3]
    before,changes=visible(model,dims)
    candidates=[]
    for i,(row,change) in enumerate(zip(model["splats"],changes)):
        if change is None or row.get("feature") or row.get("ink_group") or row.get("region_fit")=="hair fringe":
            continue
        reg,delta=change
        effect=np.sum(abs(delta[...,:3]),axis=2)
        impact=np.sum(effect*matte[reg])
        if impact>2 and impact>.17*effect.sum():
            candidates.append((impact,i))
    edits=0
    for _,i in sorted(candidates,reverse=True)[:14]:
        rows=model["splats"];row=rows[i]
        under,through,frame=render_in_order(model,dims,[i,i+1])
        tail=through[i+1];lower=under[i]
        original=precise_patch(row,dims)
        if original is None:
            continue
        unpainted=frame.copy()
        reg,k=original;old=np.array(row["color"])
        unpainted[reg]-=(tail[reg]*k)[...,None]*(old-old[3]*lower[reg])
        old_loss=paint_cost(rgb,frame[...,:3],context,tone)
        old_err=np.mean(abs(rgb-frame[...,:3]))
        p=np.array(unpack_row(row,*dims))
        shapes=[row]
        shapes.extend(wash(row,dims,p,fx,fy,grow) for fx,fy,grow in ((1.,1.,1.23),(.75,1.,1.13),(1.,.70,1.13),(.47,.47,1.04),(.90,.90,1.46)))
        best=None
        estimate=tone+2.0*(1-matte)+10*keep_eyes
        for brush in shapes:
            patch=precise_patch(brush,dims)
            if patch is None:continue
            area,k=patch;gain=tail[area]*k;underlay=lower[area]
            goal=target[area]-unpainted[area]
            options=fitted_colors(gain,underlay,goal,estimate[area],old)
            for c in (*options,old*.66,old*.36):
                if c[3]<.5/255:
                    continue
                rendered=unpainted[...,:3].copy()
                rendered[area]+=gain[...,None]*(c[:3]-c[3]*underlay[...,:3])
                contrast=np.mean(abs(rendered[keep_eyes]-before[keep_eyes,:3]))
                if contrast>.0021:
                    continue
                drift=np.sum(abs(rendered-frame[...,:3])*(1-matte)[...,None])/(h*w*3)
                if drift>.0008 or np.mean(abs(rgb-rendered))>old_err+.00036:
                    continue
                cost=paint_cost(rgb,rendered,context,tone)
                score=cost+drift*850
                if cost<old_loss*.996 and (best is None or score<best[0]):
                    best=score,{**brush,"color":c.tolist()}
        if best:
            rows=rows.copy();rows[i]=best[1]
            model=quantize({**model,"splats":rows});edits+=1
    return model,edits


def clean_skin(model, source, pair, cap):
    """Replace a few low-impact rows with edge-safe, continuous skin washes."""
    if len(pair)!=2 or cap<52 or source.getchannel("A").getextrema()!=(255,255):
        return model,{}
    target=reference(source,256);h,w=target.shape[:2];dims=(w,h)
    found=skin_domain(target,pair)
    if found is None:
        return model,{}
    allowed,matte,features=found
    rgb=target[...,:3];context=edge_context(rgb)
    tone=weights(target)*(.18+2.8*matte*(1+.9*np.exp(-20*context)))
    interest=weights(target)*(1+2.8*matte)
    xx,yy=np.meshgrid(np.arange(w)+.5,np.arange(h)+.5)
    keep_eyes=np.zeros((h,w),bool)
    for cx,cy,dx,dy,_ in pair:
        interest+=6*np.exp(-((xx-cx*w)/(w*dx*.63))**2-((yy-cy*h)/(h*dy*.66))**2)
        keep_eyes|=((xx-cx*w)/(w*dx*.60+1))**2+((yy-cy*h)/(h*dy*.67+1))**2<1.
    outset=compose(model,w,h);initial=paint_cost(rgb,outset[...,:3],context,tone)
    model,edits=rebuild_skin_underpaint(model,target,matte,keep_eyes,context,tone)
    added=0
    use=min(9,max(3,round(cap*.053)))
    for _ in range(use):
        rows=model["splats"]
        at=next((i for i,row in enumerate(rows) if row.get("feature")=="traced_line"),len(rows))
        if at==len(rows):
            at=next((i for i,row in enumerate(rows) if row.get("region_fit")=="hair fringe"),at)
        before,after,frame=render_in_order(model,dims,[at])
        prefix=before[at];trans=after[at]
        remaining=target-frame
        best=[]
        for brush in wash_brushes(target,matte,features,frame):
            patch=precise_patch(brush,dims)
            if patch is None:continue
            reg,k=patch
            influence=k*trans[reg]
            if np.sum(influence*keep_eyes[reg])>0.025*influence.sum():
                continue
            main=influence*matte[reg]
            if main.sum()<1. or main.sum()<.70*influence.sum():continue
            under=prefix[reg];need=remaining[reg];goal=rgb[reg];imp=tone[reg]
            baseline=paint_cost(goal,frame[reg][...,:3],context[reg],imp)
            colors=fitted_colors(influence,under,need,imp,np.asarray(brush["color"]))
            for color in (colors[-1],colors[1] if len(colors)>1 else colors[0]):
                if color[3]<.12:continue
                effect=influence[...,None]*(color[:3]-color[3]*under[...,:3])
                spill=np.sum(abs(effect)*(1-allowed[reg])[...,None])
                if spill>max(.12,.12*np.sum(abs(effect))):continue
                val=paint_cost(goal,frame[reg][...,:3]+effect,context[reg],imp)
                gain=baseline-val
                if gain>.05:
                    best.append((gain,{**brush,"color":color.tolist(),"region_fit":"skin wash"}))
        chosen=None
        merit=paint_cost(rgb,frame[...,:3],context,tone)
        for _,brush in sorted(best,key=lambda p:-p[0])[:5]:
            candidate=quantize({**model,"splats":[*rows[:at],brush,*rows[at:]]})
            current,changes=visible(candidate,dims)
            costs=remove_costs(target,interest,current,changes)
            def permitted(j,row):
                if j==at or row.get("feature") or row.get("ink_group") or "region_fit" in row:
                    return False
                change=changes[j]
                if change is None:
                    return True
                patch,delta=change
                ink=np.sum(abs(delta[...,:3]),axis=2)
                eye_effect=np.sum(ink*keep_eyes[patch])
                return eye_effect<max(.018,.10*ink.sum()) and eye_effect<.45
            choices=sorted((i for i,row in enumerate(candidate["splats"]) if permitted(i,row)),key=costs.__getitem__)[:8]
            if len(rows)<cap:choices.append(None)
            for index in choices:
                result=current[...,:3].copy()
                if index is not None and changes[index]:
                    area,delta=changes[index]
                    result[area]-=delta[...,:3]
                val=paint_cost(rgb,result,context,tone)
                drift=np.mean(abs(rgb-result))-np.mean(abs(rgb-frame[...,:3]))
                outside=np.sum(abs(result-frame[...,:3])*(1-allowed)[...,None])/(h*w*3)
                eye_drift=np.mean(abs(result[keep_eyes]-outset[keep_eyes,:3]))
                if val<merit*.996 and drift<.00065 and outside<.0011 and eye_drift<.0027:
                    merit=val;chosen=(candidate,index)
        if chosen is None:break
        model,index=chosen
        if index is not None:del model["splats"][index]
        added+=1
    final=compose(model,w,h)
    eye_difference=np.mean(abs(final[keep_eyes,:3]-outset[keep_eyes,:3]))
    return model,{"new_washes":added,"adjusted_underpaint":edits,"analysis_width":w,
                  "mean_eye_rgb_change":round(float(eye_difference)*255,3),
                  "weighted_surface_ratio":round(paint_cost(rgb,final[...,:3],context,tone)/max(initial,1.e-7),4)}
