# SPDX-License-Identifier: MPL-2.0
"""Trace tapered hair and gaps along the source's hair-to-skin boundary."""
from pathlib import Path
import math

import numpy as np
from PIL import Image, ImageFilter

from illustration_contours import contour_bank, traces
from illustration_detail import painted
from illustration_fit import compose, reference, refine, search_row, visible, weights
from illustration_parts import local_row, on_underpaint
from illustration_regions import full_row
from illustration_seams import edge_context, paint_cost
from illustration_surfaces import material_cost, material_fields
from illustration_strokes import capsule
from illustration_union import fitted_union
from native_layers import quantize


def ends_from_outline(values, anchor, threshold):
    """Follow both sides of each pointed turn, at increasing distances along the boundary."""
    height, width = values.shape
    for outline, closed in traces(values, threshold):
        if len(outline) < 13:
            continue
        if closed:
            outline = np.vstack((outline[-8:], outline, outline[:8]))
        distance = np.r_[0., np.cumsum(np.linalg.norm(np.diff(outline, axis=0), axis=1))]
        arc = np.arange(0., distance[-1], 1.)
        if len(arc) < 13:
            continue
        points = np.column_stack([np.interp(arc, distance, c) for c in outline.T])
        for i in range(5, len(points)-5):
            x, y = points[i]
            if not 3 < x < width-3 or not 5 < y < height-3:
                continue
            if y >= np.interp(x, np.arange(width), anchor):
                continue
            for direction in (1, -1):
                nearby = direction * (y-points[i-3:i+4, 1])
                earlier = direction * (y-points[i-5, 1])
                later = direction * (y-points[i+5, 1])
                if nearby.min() < -.2 or min(earlier, later) < 1.5 or max(earlier, later) < 2.8:
                    continue
                below = int(y+3*direction)
                if not 0 <= below < height or (values[below, int(x)] < threshold) == (direction>0):
                    continue
                resolved = []
                for step in (7, 12, 20, 29):
                    if i-step<0 or i+step>=len(points):
                        break
                    a,b=points[[i-step,i+step]]
                    if min(direction*(y-a[1]),direction*(y-b[1])) < step*.17:
                        break
                    foot=(a+b)*.5
                    tip=np.array([x,y]); motion=tip-foot
                    length=np.linalg.norm(motion)
                    if length<2.2:
                        continue
                    unit=motion/length
                    cross=abs((a-b)@np.array([-unit[1],unit[0]]))
                    if not .85<cross<length*1.85:
                        continue
                    skew=abs((a-b)@unit)/max(1.,cross)
                    if skew>1.3:
                        continue
                    quality=length**.85*(.45+min(1.,length/max(1.,cross)))/(1+.65*skew)
                    resolved.append((quality,tip,foot,cross/2,direction,points[i-step:i+step+1]))
                if resolved:
                    yield max(resolved,key=lambda p:p[0])


def source_fringe(target, pair):
    """Use the paired focal points to locate a coherent forehead paint transition."""
    h,w=target.shape[:2]
    left,right=np.array([row[:2] for row in pair])*[w,h]
    span=right[0]-left[0]
    if span<28:
        return None
    midpoint=(left+right)*.5
    l=max(0,round(left[0]-.31*span));r=min(w,round(right[0]+.20*span))
    t=max(0,round(min(left[1],right[1])-.61*span));b=min(h,round(max(left[1],right[1])+.045*span))
    sample=target[max(0,round(midpoint[1]+.05*span)):min(h,round(midpoint[1]+.48*span)),
                  max(0,round(midpoint[0]-.12*span)):min(w,round(midpoint[0]+.12*span))]
    if sample.size==0:
        return None
    skin=np.quantile(sample[...,:3].reshape(-1,3),.69,axis=0)
    if skin[0]<.76 or skin[1]<.65:
        return None
    area=target[t:b,l:r]
    if min(area.shape[:2])<12:
        return None
    values=area[...,:3]@np.array([.22,.61,.17])
    light=float(skin@np.array([.22,.61,.17]))
    fields=tuple(light-s for s in (.15,.23,.31))
    dark=values<fields[1]
    if np.mean(dark[:max(2,round(.17*(b-t)))])<.47:
        return None
    x=np.arange(l,r)+.5
    baseline=np.linspace(left[1],right[1],len(x))-.03*span
    for cx,cy,dx,dy,_ in pair:
        # Restrict the trace above whichever eye is immediately underneath.
        around=np.maximum(0,1-((x-cx*w)/(.78*dx*w))**2)
        guard=cy*h-.91*dy*h*np.sqrt(around)
        baseline=np.where(around>0,np.minimum(baseline,guard),baseline)
    groups=[]
    for cost,tip,foot,radius,direction,outline in sorted(
            (g for level in fields for g in ends_from_outline(values,baseline-t,level)),
            key=lambda p:-p[0]):
        if any(direction == d and abs(tip[0]-p[0])<max(3.4,.024*span)
               and np.linalg.norm(tip-p)<.086*span for _,p,_,_,d,_ in groups):
            continue
        groups.append((cost,tip,foot,radius,direction,outline))
        if len(groups)>=18:
            break
    if len(groups)<3 or not any(group[4]>0 for group in groups):
        return None
    return (l,t,r,b), values, fields[1], baseline-t, groups


def strand_bank(source, area, values, groups, guard, folder):
    path=contour_bank(source,max(source.size),folder)
    combined=folder/"fringe-contours.txt"
    rows=[]
    for _,tip,foot,radius,_,_ in groups:
        arm=tip-foot
        length=np.linalg.norm(arm);u=arm/length
        triangle_angle=math.atan2(-u[0],-u[1])
        ellipse_angle=-math.atan2(u[1],u[0])
        for extend in (.09,.30,.54):
            base=foot-extend*arm
            for shrink in (.68,1.,1.26):
                center=(tip+base)*.5
                rows.append([2,*center,max(.55,radius*shrink),length*(1+extend)*.5,triangle_angle,.55])
                rows.append([3,*center,length*(1+extend)*.60,max(.70,radius*shrink),ellipse_angle,.87])
                rows.append([1,*center,length*(1+extend)*.54,max(.50,radius*shrink*.65),ellipse_angle,.55])
    width,height=source.size
    for curve in contour_strokes(area,values,groups,guard):
        for row in curve:
            cx,cy=row["pos"]
            rx,ry=np.array(row["size"])*row["scale"]*[width,height]/2
            rows.append([3,cx*width,(1-cy)*height,rx,ry,row["rot"],.78])
    with combined.open('wb') as f:
        f.write(path.read_bytes())
        np.savetxt(f,rows,fmt="%d %.5f %.5f %.5f %.5f %.7f %.3f")
    return combined


def contour_strokes(area, values, groups, guard):
    """Fit short tapered strokes along the swept side of each measured hair tip."""
    h,w=values.shape
    for _,_,_,_,_,outline in groups:
        mid=len(outline)//2
        for path in (outline[:mid+1],outline[mid:][::-1]):
            if len(path)<9:
                continue
            a,z=path[1],path[-1];chord=z-a
            length=np.linalg.norm(chord)
            if length<5 or abs(chord[1])<3.5:continue
            deviation=np.max(abs((path-a)@np.array([-chord[1],chord[0]])/length))
            if deviation>length*.33:continue
            tangent=path[2:]-path[:-2]
            normals=np.column_stack((-tangent[:,1],tangent[:,0]))/np.maximum(.001,np.linalg.norm(tangent,axis=1,keepdims=True))
            def sample(points, field):
                x,y=np.floor(points).astype(int).T
                return field[y.clip(0,h-1),x.clip(0,w-1)]
            interior=path[1:-1]
            delta=sample(interior+2.2*normals,values)-sample(interior-2.2*normals,values)
            flip=-1 if np.median(delta)>0 else 1
            if abs(np.median(delta))<.061 or np.mean(flip*delta<0)<.64:
                continue
            inward=interior+flip*normals*.86
            inside=sample(interior+flip*normals*2.45,area[...,:3])
            variants=[]
            for lo,hi in ((0,len(inward)-1),(int(len(inward)*.26),len(inward)-1)):
                if hi-lo<4:continue
                parts=[lo,hi]
                part=inward[lo:hi+1];line=part[-1]-part[0]
                bend=abs((part-part[0])@np.array([-line[1],line[0]])/max(.01,np.linalg.norm(line)))
                kink=int(np.argmax(bend))+lo
                if bend.max()>.72 and lo+3<=kink<=hi-3:parts.insert(1,kink)
                rows=[]
                for p,q in zip(parts,parts[1:]):
                    aa,bb=inward[p],inward[q];axis=bb-aa
                    if np.max([aa[1]-guard[int(np.clip(aa[0],0,w-1))],bb[1]-guard[int(np.clip(bb[0],0,w-1))]])>-.5:
                        continue
                    ink=np.quantile(inside[p:q+1],.46,axis=0)
                    row=capsule(aa,bb,1.20 if q==hi else 1.63,ink,(w,h))
                    if row:rows.append(row)
                if rows:variants.append(rows)
            yield from variants


def narrow_strands(area, values, level, guard):
    """Link the measured width of an individual lock from root towards its tip."""
    h,w=values.shape
    tracks=[]
    active=[]
    for y,line in enumerate(values<level+.025):
        edges=np.flatnonzero(np.diff(np.r_[False,line,False]))
        row=[]
        for a,b in zip(edges[::2],edges[1::2]):
            if a<=2 or b>=w-2 or not 2<=b-a<=.126*w or y+3>=guard[(a+b)//2]:
                continue
            matches=[j for j, tr in enumerate(active)
                     if a<=tr[-1][2]+2 and b>=tr[-1][1]-2 and abs(a+b-tr[-1][1]-tr[-1][2])<8.2]
            if matches:
                closest=min(matches,key=lambda j:abs(a+b-active[j][-1][1]-active[j][-1][2]))
                tr=active.pop(closest)
            else:
                tr=[]
            row.append([*tr,(y,a,b)])
        tracks.extend(active)
        active=row
    tracks.extend(active)
    result=[]
    support=np.zeros((h,w),np.float32)
    for tr in tracks:
        if len(tr)<11:continue
        y,a,b=np.asarray(tr).T
        width=b-a
        if width[-1]>=.68*np.mean(width[:5]) or not .50*h<y[-1]<h-5:
            continue
        x=(a+b)*.5
        if y[-1]-y[0]<.70*abs(x[-1]-x[0]):
            continue
        mask=np.zeros((h,w),np.float32)
        for j,lo,hi in tr:mask[j,lo:hi]=1
        support=np.maximum(support,mask)
        start=np.array([x[0],y[0]+.5]);tip=np.array([x[-1],y[-1]+.5]);axis=tip-start
        color=np.quantile(area[y,x.astype(int),:3],.54,axis=0)
        angle=-math.atan2(axis[1],axis[0])
        seed=painted("ellipse",.5*(start+tip),np.linalg.norm(axis)*.60,width.mean()*.65,
                     angle,(w,h),color)
        fitted=fitted_union([seed],mask,0,0,(w,h),steps=36)
        result.extend(fitted)
    return result[:12],support


def outline_cost(goal, paint, key, importance, flat):
    value=material_cost(goal,paint,flat,importance)
    # Preserve the signed contrast on each side of every taper.
    error=(paint[...,:3]-goal[...,:3])@np.array([.22,.61,.17])
    for axis in (0,1):
        lo,hi=(np.s_[:-2,:],np.s_[2:,:]) if axis==0 else (np.s_[:,:-2],np.s_[:,2:])
        value+=2.6*np.sum(np.maximum(key[hi],key[lo])*(error[hi]-error[lo])**2)
    return float(value)


def refit_fringe(model, source, pair, cap, work):
    if len(pair)!=2 or cap<55 or source.getchannel("A").getextrema()!=(255,255):
        return model,{}
    target=reference(source,554);h,w=target.shape[:2];dims=(w,h)
    measured=source_fringe(target,pair)
    if measured is None:
        return model,{}
    rect,values,level,guard,groups=measured
    l,t,r,b=rect;reg=np.s_[t:b,l:r];area=target[reg];hh,ww=values.shape
    y,x=np.mgrid[:hh,:ww]+.5
    key=np.zeros((hh,ww),np.float32)
    for _,tip,foot,radius,_,_ in groups:
        line=tip-foot;length=np.linalg.norm(line);v=line/length
        px=x-tip[0];py=y-tip[1]
        along=px*v[0]+py*v[1];across=px*v[1]-py*v[0]
        weight=np.exp(-((along+length*.19)/(length*.71+1))**2-(across/(radius*.83+2.))**2)
        key=np.maximum(key,weight)
    boundary=np.exp(-((values-level)/.16)**2)*np.clip((guard[None,:]-y)/4,0.,1.)
    smooth=Image.fromarray(np.uint8(np.clip(boundary,0,1)*255)).filter(ImageFilter.MaxFilter(7))
    edge=np.asarray(smooth,np.float32)/255
    key=np.maximum(key,.62*edge)*np.clip((guard[None,:]-y+3.)/6,0.,1.)
    strands,track=narrow_strands(area,values,level,guard)
    band=Image.fromarray(np.uint8(track*255)).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(1.55))
    track_field=np.asarray(band,np.float32)/255
    key=np.maximum(key,1.23*track_field)
    priority=weights(area)*(.83+5.8*key+.98*edge)
    inside_guard=np.clip((guard[None,:]-y+2)/6,0,1)
    priority+=1.5*(1-inside_guard)
    directory=Path(work)/"fringe";directory.mkdir(exist_ok=True)
    image=Image.fromarray(np.rint(area*255).astype("uint8"))
    bank=strand_bank(image,area,values,groups,guard,directory)
    flat=material_fields(area)
    rows=model["splats"];current,changes=visible(model,dims);local=[]
    for i,change in enumerate(changes):
        if change is None:continue
        (ys,xs),delta=change
        ya,yb=max(t,ys.start),min(b,ys.stop);xa,xb=max(l,xs.start),min(r,xs.stop)
        if ya>=yb or xa>=xb or rows[i].get("feature") or rows[i].get("ink_group"):
            continue
        inside=abs(delta[ya-ys.start:yb-ys.start,xa-xs.start:xb-xs.start,:3]).sum(2)
        energy=inside.sum();ratio=energy/(abs(delta[...,:3]).sum()+1.e-7)
        contact=float(np.sum(inside*key[ya-t:yb-t,xa-l:xb-l]))
        guarded=float(np.sum(inside*(1-inside_guard[ya-t:yb-t,xa-l:xb-l])))
        if ratio>.65 and contact>.15 and guarded<.18*energy:
            local.append((contact*ratio,i))
    owned=[i for _,i in sorted(local,reverse=True)[:max(3,min(12,round(cap*.064)))]]
    goal=area*inside_guard[...,None]+current[reg]*(1-inside_guard[...,None])
    goal_image=Image.fromarray(np.rint(goal*255).astype("uint8"))
    old_cost=outline_cost(goal,current[reg],key,priority,flat)
    context=edge_context(area[...,:3])
    old_seams=paint_cost(goal[...,:3],current[reg][...,:3],context,priority)
    old_err=float(np.mean(abs(target[...,:3]-current[...,:3])))
    best=None
    from illustration_fit import prune
    variants=[([],[],False),(owned,[],False)]
    if strands:
        variants.append((owned,strands,True))
    for version,(remove,seed_rows,tight) in enumerate(variants):
        start={**model,"splats":[row for i,row in enumerate(rows) if i not in remove]}
        under=compose(start,*dims)[reg]
        count=min(24,len(remove)+max(8,min(13,round(cap*.077))))
        accents=list(seed_rows)
        locked=len(accents)
        # The part around a tracked tip can be retouched without repainting
        # the neighbouring forehead and lids.
        nearby=np.clip(np.maximum(track_field,edge*.65)*1.48,0.,1.)[...,None] if tight else 1.
        local_goal=current[reg]+nearby*(goal-current[reg])
        for shot in range(len(accents),count):
            painted,trans=on_underpaint(accents,under)
            top=search_row(painted,local_goal-painted,np.ones_like(priority),priority,directory,
                           1151+shot*197+version*477,2400,bank,contained=True,allowed=14,width_limit=.38)
            lower=None
            if accents and shot%3==1:
                lower=search_row(under,local_goal-painted,trans,priority,directory,
                                 6839+shot*157+version*397,1250,bank,contained=True,allowed=14,width_limit=.38)
            if top is None and lower is None:break
            if lower is not None and (top is None or lower[0]>top[0]):
                accents.insert(0,lower[1])
            else:
                accents.append(top[1])
        blank={"background":[0.,0.,0.,0.],"aspect_ratio":ww/hh,"splats":accents}
        attempts=[accents]
        if not locked:
            tuned=refine(blank,goal_image,max(ww,hh),310,directory,underpaint=under,priority=priority,edge=.70,aa=1.42)
            attempts.append(tuned["splats"])
        for attempt in attempts:
            if any(2*(abs(math.cos(row["rot"]))*row["size"][0]*row["scale"][0]*ww*.5
                     +abs(math.sin(row["rot"]))*row["size"][1]*row["scale"][1]*hh*.5)>.48*ww for row in attempt):
                continue
            added=[{**full_row(row,rect,dims),"region_fit":"hair fringe"} for row in attempt]
            candidate=quantize({**start,"splats":[*start["splats"],*added]})
            if len(candidate["splats"])>cap:
                candidate=prune(candidate,source,cap,211,pair,keep_last=len(added))
            frame=compose(candidate,*dims)
            cost=outline_cost(goal,frame[reg],key,priority,flat)
            seams=paint_cost(goal[...,:3],frame[reg][...,:3],context,priority)
            delta=float(np.mean(abs(target[...,:3]-frame[...,:3])))-old_err
            score=.6*cost/old_cost+.4*seams/old_seams+42*delta
            if (len(candidate["splats"])==len(rows) and cost<old_cost*.972 and seams<old_seams*1.015
                    and delta<.0014 and (best is None or score<best[0])):
                best=score,candidate,len(added),cost/old_cost,locked
    report={"bounds":[l/w,t/h,r/w,b/h],
            "taper_points":[[round(float(p[0]+l)/w,5),round(float(p[1]+t)/h,5),d] for _,p,_,_,d,_ in groups],
            "retained":best is not None}
    if best:
        report.update(controls=best[2],local_cost_ratio=round(best[3],4))
        if best[4]:
            report["tracked_strand_controls"]=best[4]
        model=best[1]
    return model,report
