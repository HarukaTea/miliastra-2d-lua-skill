# SPDX-License-Identifier: MPL-2.0
"""Refit overlong native strokes against the source silhouette and the visible drawing."""
import math

import numpy as np

from illustration_fit import compose, precise_patch, reference
from material_fidelity import erode
from ramp_refine import RAMP_AT_900, sampled_kernel


def stroke_axes(row, x, y, dims):
    w, h = dims
    dx, dy = x+.5-row["pos"][0]*w, (1-row["pos"][1])*h-y-.5
    c, s = math.cos(row["rot"]), math.sin(row["rot"])
    return c*dx+s*dy, -s*dx+c*dy


def stroke_window(row, axis, low, high, ramp, dims):
    half = .5*(high-low)
    shift = .5*(high+low)
    c, s = math.cos(row["rot"]), math.sin(row["rot"])
    vx, vy = (c,s) if axis==0 else (-s,c)
    pos = [row["pos"][0]+shift*vx/dims[0],row["pos"][1]+shift*vy/dims[1]]
    size, scale = list(row["size"]), list(row["scale"])
    if row.get("kind","splat")=="splat":
        raw = RAMP_AT_900*dims[1]/900 * half/min(ramp,half)
        size[axis],scale[axis] = 2*raw/dims[axis],half/raw
    else:
        size[axis] = 2*half/(scale[axis]*dims[axis])
    return {**row,"pos":pos,"size":size,"scale":scale}


def candidate_masks(row, x, y, mask, target_alpha, leaks, dims):
    axes = stroke_axes(row,x,y,dims)
    radii = .5*np.asarray(row["size"])*row["scale"]*dims
    axis = int(np.argmax(radii))
    t = axes[axis]
    # Low-opacity source pixels, including antialiasing and faint real tips, can
    # support an endpoint. Transparent intervals inside a stroke never split it.
    supported = (target_alpha>.015) & (mask*row["color"][3]>.012)
    if not np.any(supported):
        return
    lo,hi = float(t[supported].min()),float(t[supported].max())
    leaking = t[leaks & (mask*row["color"][3]>.015)]
    if not len(leaking):
        return
    left,right = leaking.min()<lo-1.5, leaking.max()>hi+1.5
    if not left and not right:
        return
    extent = radii[axis]
    splat = row.get("kind","splat")=="splat"
    old_ramp = min(row["size"][axis]*dims[axis]*.5,RAMP_AT_900*dims[1]/900)*row["scale"][axis]
    for cut_left,cut_right in sorted({(left,right),(left,False),(False,right)},reverse=True):
        if not (cut_left or cut_right):
            continue
        for margin in (.6,2.,4.):
            low = max(-extent,lo-margin) if cut_left else -extent
            high = min(extent,hi+margin) if cut_right else extent
            half = (high-low)*.5
            if half<.5 or half>=extent-.55:
                continue
            ramps = sorted({min(half,r) for r in (.8,2.5,6.,half*.12,half*.45,old_ramp)}) if splat else [1.]
            for ramp in ramps:
                choice = stroke_window(row,axis,low,high,ramp,dims)
                if splat:
                    coords = list(axes)
                    coords[axis] = t-(low+high)*.5
                    new_mask = sampled_kernel(choice,coords,dims)
                else:
                    patch = precise_patch(choice,dims)
                    if patch is None:
                        continue
                    (yy,xx),k = patch
                    inside = (y>=yy.start)&(y<yy.stop)&(x>=xx.start)&(x<xx.stop)
                    new_mask = np.zeros_like(mask)
                    new_mask[inside] = k[y[inside]-yy.start,x[inside]-xx.start]
                yield choice,new_mask


def matte_error(delta):
    return float(abs(delta[:,:3]-.1*delta[:,3:]).sum()+abs(delta[:,:3]-.9*delta[:,3:]).sum())


def select_end(row, item, target, core, outside, frame, below, dims):
    x,y,k,through = item
    desired,base,current = target[y,x],below[y,x],frame[y,x]
    outer,inner = outside[y,x],core[y,x]
    ink = np.asarray(row["color"],np.float32)
    influence = through[:,None]*(ink - ink[3]*base)
    spill = outer & (current[:,3]>.1)
    count = int(spill.sum())
    if not count:
        return None
    source_alpha = desired[:,3]
    holes = int(np.sum(inner & (current[:,3]<.90)))
    # Losing a faint but genuine thin line is visible even if the line has no
    # fully opaque interior. Protect already reproduced pixels at all opacities.
    retained = (source_alpha>.08) & (current[:,3]>=source_alpha*.72)
    error = matte_error(current-desired)
    best_key = (count, error)
    best = None
    for candidate,mask in candidate_masks(row,x,y,k,source_alpha,spill,dims):
        trial = current+(mask-k)[:,None]*influence
        new_count = int(np.sum(outer & (trial[:,3]>.1)))
        if new_count>=count or new_count>best_key[0]:
            continue
        if np.sum(inner & (trial[:,3]<.90))>holes:
            continue
        if np.any(retained & (trial[:,3] < np.minimum(source_alpha*.72,current[:,3]-.06))):
            continue
        loss = matte_error(trial-desired)
        if loss>error or (new_count,loss)>=best_key:
            continue
        best_key,best = (new_count,loss),(candidate,trial)
    return best


def trim_stroke_ends(model, source):
    if source.getchannel("A").getextrema()[0]>=3 or model["background"][3]>.1:
        return model,{}
    target = reference(source, min(max(source.size),2048))
    h,w = target.shape[:2]
    dims = w,h
    outside = erode(target[...,3]<.012,2)
    if not np.any(outside):
        return model,{}
    frame = compose(model,*dims)
    spill = outside & (frame[...,3]>.10)
    before = int(spill.sum())
    if before==0:
        return model,{"before":0,"after":0,"adjusted":0,"size":[w,h]}
    core = erode(target[...,3]>=.98,2)
    rows = model["splats"].copy()
    through = np.ones((h,w),np.float32)
    active = {}
    # Store only the pixels inside each rotated footprint. A long diagonal
    # string can occupy a tiny fraction of its axis-aligned bounding rectangle.
    for i in reversed(range(len(rows))):
        row = rows[i]
        patch = precise_patch(row,dims)
        if patch is None:
            continue
        (yy,xx),k = patch
        a = k*row["color"][3]
        trans = through[yy,xx]
        radii = .5*np.asarray(row["size"])*row["scale"]*dims
        bad = spill[yy,xx] & (a*trans>.015)
        if radii.max()>=3 and radii.max()>=2*radii.min() and bad.sum()>=2:
            # Shrinking an ellipse/triangle can expose a different part of the
            # old bounding rectangle. Include those previously empty corners.
            margin = .01 if row.get("kind","splat")=="splat" else 1.
            u,v = stroke_axes(row,np.arange(xx.start,xx.stop)[None,:],np.arange(yy.start,yy.stop)[:,None],dims)
            keep = (abs(u)<=radii[0]+margin)&(abs(v)<=radii[1]+margin)
            y,x = np.where(keep)
            active[i] = x+xx.start,y+yy.start,k[y,x],trans[y,x].copy()
        trans *= 1-a
    adjusted = 0
    if active:
        below = np.broadcast_to(model["background"],frame.shape).astype(np.float32).copy()
        for i,row in enumerate(rows):
            if i in active:
                best = select_end(row,active[i],target,core,outside,frame,below,dims)
                if best is not None:
                    row,trial = best
                    rows[i] = row
                    x,y,*_ = active[i]
                    frame[y,x] = trial
                    adjusted += 1
            patch = precise_patch(row,dims)
            if patch is not None:
                area,k = patch
                ink = np.asarray(row["color"],np.float32)
                below[area] += k[...,None]*(ink-ink[3]*below[area])
    result = {**model,"splats":rows} if adjusted else model
    after = int(np.sum(outside & (frame[...,3]>.10)))
    return result,{"before":before,"after":after,"adjusted":adjusted,"size":[w,h]}
