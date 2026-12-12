# SPDX-License-Identifier: MPL-2.0
"""Use the target image scale when hundreds of controls are available."""
import numpy as np
from illustration_fit import (assessment, compose, new_drawing, precise_patch, quantize,
                              reference, remove_costs, search_row, support_opacity, visible, weights)
from illustration_focus import focal_pair, focal_weight
from illustration_hybrid import LEARNER, VERSION, learn_upstream
from illustration_regions import full_row, windows
from illustration_seams import seam_stats
from material_fidelity import erode


def release_slots(model, target, count, importance):
    dims = target.shape[1::-1]
    rows = list(model["splats"])
    # Remove up to four disjoint visible contributions at once. Overlapping
    # strokes have to be repriced after the first one is gone.
    while len(rows) > count:
        frame, changes = visible({**model, "splats": rows}, dims)
        scale = np.array([1,1,1,1.8], np.float32)
        costs = remove_costs(target*scale,importance,frame*scale,
                             [None if c is None else (c[0],c[1]*scale) for c in changes])
        occupied = np.zeros(importance.shape, bool)
        cuts = set()
        for j in np.argsort(costs):
            if changes[j] is not None:
                region, delta = changes[j]
                covered = np.max(abs(delta),axis=2) > .001
                if np.any(occupied[region] & covered):
                    continue
                occupied[region] |= covered
            cuts.add(j)
            if len(cuts) >= min(4,len(rows)-count):
                break
        rows = [r for j,r in enumerate(rows) if j not in cuts]
    return {**model,"splats":rows}


def repair_at_scale(base, source, cap, pair, work):
    small = reference(source, 392)
    keep = cap - min(30, max(8, round(cap*.032)))
    trimmed = release_slots(base,small,keep,weights(small)*focal_weight(small,pair))
    low_frame = compose(trimmed,*small.shape[1::-1])
    boxes = windows(small, low_frame, pair, limit=8)
    target = reference(source, min(2048,max(source.size)))
    h,w = target.shape[:2]
    boxes = [tuple(round(v*(w/small.shape[1] if j%2==0 else h/small.shape[0])) for j,v in enumerate(b)) for b in boxes]
    # Cap the search patch in panorama-like inputs; every sample remains at source scale.
    patches = [(l,t,min(r,l+480),min(b,t+480)) for l,t,r,b in boxes if r-l>=8 and b-t>=8]
    frame = compose(trimmed,w,h)
    importance = weights(target)*focal_weight(target,pair)
    rows = trimmed["splats"].copy()
    cache = {}
    for step in range(cap-len(rows)):
        for i,(l,t,r,b) in enumerate(patches):
            if i in cache:
                continue
            area = np.s_[t:b,l:r]
            under = frame[area]
            priority = importance[area]
            proposal = search_row(under,target[area]-under,np.ones_like(priority),priority,work,
                                  7129+i*991+step*263,1350,contained=True)
            cache[i] = None if proposal is None else (proposal[0],full_row(proposal[1],patches[i],(w,h)))
        ready = [v for v in cache.values() if v is not None]
        if not ready:
            break
        _,row = max(ready,key=lambda item:item[0])
        area,k = precise_patch(row,(w,h))
        ink = np.asarray(row["color"],np.float32)
        frame[area] += k[...,None]*(ink-ink[3]*frame[area])
        rows.append(row)
        yy,xx = area
        for i,(l,t,r,b) in enumerate(patches):
            if l<xx.stop and r>xx.start and t<yy.stop and b>yy.start:
                cache.pop(i,None)
    return quantize({**base,"splats":rows}),len(rows)-len(trimmed["splats"])


def measure(model, source, pair):
    target = reference(source, min(2048,max(source.size)))
    frame = compose(model,*target.shape[1::-1])
    delta = frame-target
    matte = np.mean([np.abs(delta[...,:3]-bg*delta[...,3:]).mean() for bg in (.1,.9)])
    # Compare derivatives at actual detail scale, as well as the icon-sized drawing.
    gradient = [abs(np.diff(delta,axis=a)).mean() for a in (0,1) if delta.shape[a]>1]
    score = float(matte+.50*(np.mean(gradient) if gradient else 0)+.14*assessment(model,source,pair,280))
    core = erode(target[...,3] >= .98,2)
    outside = erode(target[...,3] < .012,2)
    return {"score":score,"matte_mae":float(matte),"quiet_jumps":seam_stats(target,frame)["new_jumps"],
            "core_holes":int(np.sum(core & (frame[...,3]<.90))),"spill":int(np.sum(outside & (frame[...,3]>.10)))}


def large_fit(source,budget,work,iterations,fine):
    if budget<=256 or max(source.size)<640 or not LEARNER.is_file() or source.getchannel("A").getextrema()[1]==0:
        return None
    background = new_drawing(source)["background"] if source.getchannel("A").getextrema()==(255,255) else [0.,0.,0.,0.]
    cap = budget-int(background[3] != 0)
    print(f"Fitting {cap} foreground controls at up to 2048 pixels...", flush=True)
    base,status = learn_upstream(source,cap,background,work,iterations,fine,2048)
    if base is None:
        print(f"Using existing illustration fitter ({status}).",flush=True)
        return None
    pair = focal_pair(source)
    initial, checked = support_opacity(base,source,cap)
    best = measure(initial,source,pair)
    candidate, placed = repair_at_scale(initial,source,cap,pair,work)
    candidate, repair = support_opacity(candidate,source,cap)
    after = measure(candidate,source,pair)
    accepted = (after["score"]<best["score"] and after["quiet_jumps"]<=best["quiet_jumps"]*1.05+2
                and after["core_holes"]<=best["core_holes"]+2 and after["spill"]<=best["spill"]+2)
    return (candidate if accepted else initial), {
        "focal_regions":pair, **(repair if accepted else checked),
        "hybrid":{"upstream":VERSION,"selected":"full_resolution_details" if accepted else "full_resolution_seed",
                  "detail_controls_tried":placed,"fitting_long_side":min(2048,max(source.size)),
                  "candidates":{"full_resolution_seed":best,"full_resolution_details":after}}}
