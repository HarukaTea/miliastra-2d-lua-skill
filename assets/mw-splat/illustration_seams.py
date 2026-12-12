# SPDX-License-Identifier: MPL-2.0
"""Prevent new hard boundaries within areas of smoothly varying source colour."""
import math
import numpy as np
from PIL import Image, ImageFilter

from illustration_fit import compose, reference, weights
from illustration_focus import focal_weight
from illustration_surfaces import wash
from flat_seed import components
from illustration_detail import painted
from joint_refine import fitted_colors
from low_count import unpack_row, shape_row
from native_layers import precise_patch, quantize


def nearby_contrast(values, span=3):
    image = Image.fromarray(np.rint(np.clip(values, 0., 1.) * 255).astype("uint8"))
    return np.asarray(image.filter(ImageFilter.MaxFilter(span)), np.float32) / 255.


def edge_context(rgb):
    strength = np.zeros(rgb.shape[:2], np.float32)
    for axis in (0, 1):
        ends = np.take(rgb, [-1], axis=axis)
        diff = np.diff(rgb, axis=axis, append=ends)
        strength = np.maximum(strength, np.max(abs(diff), axis=2))
    return nearby_contrast(strength)


def paint_cost(target, rgb, support, weight):
    delta = target - rgb
    total = np.sum(weight[..., None] * (delta**2 + .053 * abs(delta)))
    for step in (1, 3):
        for axis in (0, 1):
            if target.shape[axis] <= step:
                continue
            a, b = (np.s_[step:, :], np.s_[:-step, :]) if axis == 0 else (np.s_[:, step:], np.s_[:, :-step])
            draw_edge = rgb[a] - rgb[b]
            real_edge = target[a] - target[b]
            real_size = np.max(abs(real_edge), axis=2)
            threshold = np.maximum(real_size, np.maximum(support[a], support[b]))
            strength = np.max(abs(draw_edge), axis=2)
            invented = np.maximum(0., strength - threshold*1.25 - .012*math.sqrt(step))
            smooth = np.exp(-10.*threshold)
            total += np.sum(weight[a] * ((.66/step)*np.sum((draw_edge-real_edge)**2, axis=2)
                            + (14./step)*smooth*(invented**2+.11*invented)))
    return float(total)


def seam_stats(target, frame):
    src, fit = target[..., :3], frame[..., :3]
    context = edge_context(src)
    false = known = matched = opportunities = 0
    strength = np.zeros(src.shape[:2], np.float32)
    for axis in (0, 1):
        last = np.take(fit, [-1], axis=axis)
        strength = np.maximum(strength, np.max(abs(np.diff(fit, axis=axis, append=last)), axis=2))
    available = nearby_contrast(strength, 5)
    for axis in (0, 1):
        if src.shape[axis] <= 2:
            continue
        a, b = (np.s_[2:, :], np.s_[:-2, :]) if axis == 0 else (np.s_[:, 2:], np.s_[:, :-2])
        low = np.maximum(context[a], context[b]) <= 5/255.
        false += int(np.sum(low & (np.max(abs(fit[a]-fit[b]), axis=2) > 15/255.)))
        opportunities += int(np.sum(low))
        strong = np.max(abs(src[a]-src[b]), axis=2) > 44/255.
        known += int(strong.sum())
        matched += int(np.sum(strong & (available[a] > 16/255.)))
    return {"new_jumps": false, "quiet_pairs": opportunities,
            "supported_edges": matched, "source_edges": known}


def source_patches(row, original, dims, pixel_bounds, target, without, under, tail):
    """Find the adjoining source pigment for a visibly rectangular strip of paint."""
    top,bottom,left,right=pixel_bounds
    if row.get("kind","splat") not in ("rectangle","splat") or original.sum()<4:
        return []
    color=np.asarray(row["color"])
    direction=tail[...,None]*(color[:3]-color[3]*under[...,:3])
    power=np.sum(direction**2,axis=2)
    improvement=np.sum(direction*(target[...,:3]-without[...,:3]),axis=2)
    desired=improvement/np.maximum(.0003,power)
    cut=(desired>.30)&(power>.019)&(improvement>.008)
    if not np.any(cut&(original>.3)):
        return []
    best=None
    for ys,xs in components(cut,4):
        overlap=np.sum(original[ys,xs]*np.clip(desired[ys,xs],0,1))
        if overlap < max(2., original.sum()*.067):
            continue
        if best is None or overlap>best[0]:
            best=overlap,ys,xs
    if best is None:
        return []
    _,ys,xs=best
    xy=np.column_stack((xs+left+.5,ys+top+.5))
    wgt=np.clip(desired[ys,xs],0,1)*np.clip(power[ys,xs]**.35,.25,.95)
    mid=np.average(xy,axis=0,weights=wgt);offset=xy-mid
    values,vec=np.linalg.eigh((offset*wgt[:,None]).T@offset/wgt.sum())
    rx,ry=2*np.sqrt(np.maximum(.16,values[::-1]))
    axis=vec[:,1]; angle=-math.atan2(axis[1],axis[0])
    data=[]
    for factor,ramp in ((1.05,.67),(1.34,.94),(1.50,.98),(.98,.28)):
        soft=shape_row((*mid,rx*factor,ry*factor,angle,ramp),dims)
        data.append({**row,**soft,"kind":"splat","color":row["color"]})
    data.append({**row,**painted("ellipse",mid,rx,ry,angle,dims,[1.,1.,1.]),"color":row["color"]})
    return data


def soften_boundaries(model, source, pair, side=264):
    if len(model["splats"]) < 18 or source.getchannel("A").getextrema() != (255, 255):
        return model, 0
    target = reference(source, side)
    h, w = target.shape[:2]; dims = (w, h)
    priority = weights(target) * np.sqrt(focal_weight(target, pair))
    support = edge_context(target[..., :3])
    rows = list(model["splats"])
    patches = [precise_patch(row, dims) for row in rows]
    transit = np.ones((h, w), np.float32); tails = [None] * len(rows)
    for i in reversed(range(len(rows))):
        tails[i] = transit.copy()
        if patches[i] is not None:
            reg, k = patches[i]
            transit[reg] *= 1 - rows[i]["color"][3]*k
    frame = compose(model, *dims)
    prefix = np.broadcast_to(model["background"], (h,w,4)).astype(np.float32).copy()
    updates = 0
    for i, row in enumerate(rows):
        if patches[i] is None:
            continue
        old_reg, old_k = patches[i]
        ink = np.asarray(row["color"], np.float32)
        p = np.array(unpack_row(row, w, h))
        ex, ey = np.exp(p[2:4])
        if (min(ex,ey) < 1.3 or max(ex,ey)<min(w,h)*.025 or row.get("ink_group")
                or row.get("feature") or row.get("region_fit") in ("open coat","measured reflection")):
            prefix[old_reg] += old_k[...,None]*(ink-ink[3]*prefix[old_reg])
            continue
        choices = [(row, patches[i])]
        geometry = [(1.,1.,1.30), (.60,.78,1.12), (.28,.88,1.09), (.87,.28,1.09), (1.,1.,1.68)]
        for fx, fy, scale in geometry:
            brush = wash(row, dims, p, fx, fy, scale)
            patch = precise_patch(brush, dims)
            if patch is not None:
                choices.append((brush, patch))
        # Real paint often has a sharp edge on one side and a fading shadow
        # on the other. Shift the native ramp along either of its local axes.
        for axis_index, extent in enumerate((ex, ey)):
            angle = -p[4]+axis_index*math.pi/2
            for sign in (-1., 1.):
                shift = sign*.22*extent
                brush = wash(row, dims, p, 1. if axis_index==0 else .35,
                             1. if axis_index==1 else .35, 1.25)
                brush["pos"] = [row["pos"][0]+math.cos(angle)*shift/w, row["pos"][1]-math.sin(angle)*shift/h]
                patch = precise_patch(brush, dims)
                if patch is not None:
                    choices.append((brush, patch))
        top = max(0,min(q[0].start for _,(q,_) in choices)-3)
        bottom = min(h,max(q[0].stop for _,(q,_) in choices)+3)
        left = max(0,min(q[1].start for _,(q,_) in choices)-3)
        right = min(w,max(q[1].stop for _,(q,_) in choices)+3)
        reg = np.s_[top:bottom,left:right]
        def mask(patch):
            k = np.zeros((bottom-top,right-left),np.float32)
            (ys,xs),values = patch
            k[ys.start-top:ys.stop-top,xs.start-left:xs.stop-left] = values
            return k
        original = mask(patches[i])
        before = frame[reg]; under = prefix[reg]; tail = tails[i][reg]
        without = before-(original*tail)[...,None]*(ink-ink[3]*under)
        goal = target[reg]; wt=priority[reg]; nearby=support[reg]
        for brush in source_patches(row, original, dims, (top,bottom,left,right), goal, without, under, tail):
            candidate = precise_patch(brush,dims)
            if candidate is None:
                continue
            (ys,xs),_ = candidate
            if top<=ys.start and ys.stop<=bottom and left<=xs.start and xs.stop<=right:
                choices.append((brush,candidate))
        best = paint_cost(goal[...,:3],before[...,:3],nearby,wt)
        chosen, pigment, footprint, drawn = row,ink,original,before
        for opt, patch in choices:
            k = mask(patch); visible = k*tail
            if visible.max() < .012:
                continue
            colors = fitted_colors(visible,under,goal-without,wt,ink)
            candidates = [ink, colors[-1]]
            if len(colors)>1:
                candidates.append(colors[1])
            if opt is row:
                candidates.extend((ink*.75, ink*.45))
            for color in candidates:
                if color[3]<.5/255:
                    continue
                draw = without+visible[...,None]*(color-color[3]*under)
                loss = paint_cost(goal[...,:3],draw[...,:3],nearby,wt)
                if loss < best-.0002:
                    best,chosen,pigment,footprint,drawn = loss,opt,color,k,draw
        if chosen is not row or pigment is not ink:
            updates += 1
            rows[i] = {**chosen,"color":np.asarray(pigment).tolist()}
            frame[reg] = drawn
        under += footprint[...,None]*(pigment-pigment[3]*under)
    return quantize({**model,"splats":rows}),updates


def interior_brushes(rgb, center, dims):
    """Measure opposing spans of the local material; the shorter ones protect its outline."""
    w,h=dims;cx,cy=center
    ink=rgb[cy,cx]
    angles=np.arange(12)*math.pi/6
    unit=np.column_stack((np.cos(angles),np.sin(angles)))
    reach=np.arange(1,max(5,round(min(dims)*.34)))
    probes=center+reach[:,None,None]*unit[None,:,:]
    x,y=np.floor(probes[...,0]).astype(int),np.floor(probes[...,1]).astype(int)
    valid=(x>=0)&(x<w)&(y>=0)&(y<h)
    sample=rgb[y.clip(0,h-1),x.clip(0,w-1)]
    distance=np.linalg.norm(sample-ink,axis=2)
    blocked=(~valid)|(distance>.118)
    stops=np.where(blocked.any(0),np.argmax(blocked,axis=0)+1,len(reach))
    radii=(stops[:6]+stops[6:])*.5
    balance=np.minimum(stops[:6],stops[6:])/np.maximum(1,np.maximum(stops[:6],stops[6:]))
    scores=radii*(.3+.7*balance)
    for a in np.argsort(-scores)[:2]:
        b=(a+3)%12
        ex=(stops[a]+stops[a+6])*.5
        ey=(stops[b]+stops[(b+6)%12])*.5
        if min(ex,ey)<2.4:continue
        offset=.33*((stops[a]-stops[a+6])*unit[a]+(stops[b]-stops[(b+6)%12])*unit[b])
        mid=center+offset
        for scale in (.78,1.23):
            row=shape_row((*mid,ex*scale,ey*scale,-angles[a],.95),dims)
            yield {**row,"color":[*ink,1.]}


def fill_materials(model, source, pair, limit):
    from illustration_fit import blurred, remove_costs, visible
    if limit<1 or source.getchannel("A").getextrema()!=(255,255):
        return model,0
    target=reference(source,200);h,w=target.shape[:2];dims=(w,h)
    rgb=target[...,:3];support=edge_context(rgb)
    weight=weights(target)*np.sqrt(focal_weight(target,pair))
    rng=np.random.default_rng(7951)
    added=0
    for j in range(limit):
        rows=model["splats"];frame=compose(model,w,h);fit=frame[...,:3]
        surplus=np.maximum(0.,edge_context(fit)-support*1.35-.01)
        error=np.max(abs(fit-rgb),axis=2)
        heat=blurred((.6*error+2.6*surplus)*np.exp(-6.*support),2.6)+.0003
        sorted_ids=np.argsort(-heat.ravel());places=[]
        for i in sorted_ids:
            y,x=divmod(int(i),w)
            if all((px-x)**2+(py-y)**2>max(4,min(dims)*.067)**2 for px,py in places):
                places.append((x,y))
                if len(places)==15:break
        likelihood=heat.ravel()**1.7
        picks=rng.choice(h*w,size=min(52,h*w),replace=False,p=likelihood/likelihood.sum())
        places += [(int(k%w),int(k//w)) for k in picks]
        depths={len(rows),round(len(rows)*.56)}
        first_accent=next((i for i,row in enumerate(rows) if row.get("ink_group") or row.get("feature")),None)
        if first_accent is not None:depths.add(first_accent)
        contexts=[]
        for depth in depths:
            under=compose({**model,"splats":rows[:depth]},w,h)
            tail=np.ones((h,w),np.float32)
            for old in rows[depth:]:
                patch=precise_patch(old,dims)
                if patch:
                    reg,k=patch;tail[reg]*=1-k*old["color"][3]
            contexts.append((depth,under,tail))
        best=None
        for place in places:
            for brush in interior_brushes(rgb,np.array(place),dims):
                patch=precise_patch(brush,dims)
                if patch is None:continue
                reg,k=patch
                desired=target[reg]-frame[reg];goal=rgb[reg];pr=weight[reg];ctx=support[reg]
                prev=paint_cost(goal,fit[reg],ctx,pr)
                for depth,prefix,tail in contexts:
                    influence=k*tail[reg]
                    if influence.max()<.15:continue
                    base=prefix[reg]
                    colors=fitted_colors(influence,base,desired,pr,np.array(brush["color"]))
                    for ink in (colors[-1],colors[1] if len(colors)>1 else colors[0]):
                        if ink[3]<.04:continue
                        painted=fit[reg]+influence[...,None]*(ink[:3]-ink[3]*base[...,:3])
                        gain=prev-paint_cost(goal,painted,ctx,pr)
                        if gain>.025 and (best is None or gain>best[0]):
                            best=gain,depth,{**brush,"color":ink.tolist(),"region_fit":"interior glaze"}
        if best is None:break
        _,depth,brush=best
        proposal=quantize({**model,"splats":[*rows[:depth],brush,*rows[depth:]]})
        painted,changes=visible(proposal,dims)
        costs=remove_costs(target,weight,painted,changes)
        candidates=[i for i,row in enumerate(proposal["splats"]) if i!=depth and not row.get("feature") and not row.get("ink_group")
                    and row.get("region_fit") not in ("open coat","measured reflection","interior glaze")]
        # Include the visually redundant old underpaint among the possible exchanges.
        if not candidates:break
        candidates=sorted(candidates,key=lambda i:costs[i])[:9]
        start=paint_cost(rgb,fit,support,weight)
        choice=None
        for i in candidates:
            resulting=painted.copy()
            if changes[i]:
                reg,delta=changes[i];resulting[reg]-=delta
            merit=paint_cost(rgb,resulting[...,:3],support,weight)
            if merit<start-.025 and (choice is None or merit<choice[0]):choice=merit,i
        if choice is None:break
        del proposal["splats"][choice[1]]
        model=proposal;added+=1
    return model,added
