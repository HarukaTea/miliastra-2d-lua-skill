# SPDX-License-Identifier: MPL-2.0
"""Reassign a control to a compact patch of source colour missing from a sprite."""
from itertools import combinations
import math
import numpy as np

from flat_seed import components
from illustration_fit import compose, quantize, reference, remove_costs, search_row, visible
from illustration_hybrid import protected
from illustration_regions import full_row
from material_fidelity import erode
from native_layers import byte_color, precise_patch, solid_row


def missing_accents(target, frame):
    rgb = target[...,:3]
    residual = np.max(abs(frame[...,:3]-rgb),axis=2)
    inside = erode(target[...,3]>.96,2)
    seeds = inside & (residual>.21)
    h,w = inside.shape
    candidates = []
    for y,x in components(seeds,6):
        if len(x)>max(24,seeds.size*.007):
            continue
        margin = max(5,round(max(x.max()-x.min(),y.max()-y.min())*.7))
        left,right = max(0,x.min()-margin),min(w,x.max()+margin+1)
        top,bottom = max(0,y.min()-margin),min(h,y.max()+margin+1)
        if min(right-left,bottom-top)<7 or max(right-left,bottom-top)>.42*max(h,w):
            continue
        roi = np.s_[top:bottom,left:right]
        pigment = np.median(rgb[y,x],axis=0)
        difference = np.max(abs(rgb[roi]-pigment),axis=2)
        similar = (difference<.105) & inside[roi]
        seed = np.zeros_like(similar)
        seed[y-top,x-left] = True
        matching = max(components(similar,4),key=lambda c:np.sum(seed[c]),default=None)
        if matching is None or not np.any(seed[matching]):
            continue
        yy,xx = matching
        if xx.min()<2 or yy.min()<2 or xx.max()>=right-left-2 or yy.max()>=bottom-top-2:
            continue
        mask = np.zeros_like(similar)
        mask[yy,xx] = True
        ring = ~erode(~mask,2)&~mask
        if not ring.any() or np.mean(inside[roi][ring])<.95:
            continue
        contrast = float(np.median(difference[ring]))
        if contrast<.18 or np.mean(residual[roi][mask])<.13:
            continue
        merit = float(np.sum(residual[roi][mask]**2)*contrast)
        candidates.append((merit,tuple(map(int,(left,top,right,bottom))),mask))
    return sorted(candidates,key=lambda c:-c[0])


def accuracy(frame,target):
    d = frame-target
    return .5*(abs(d[...,:3]-.1*d[...,3:])+abs(d[...,:3]-.9*d[...,3:])).mean(axis=2)


def combine_backings(model,target):
    """Enclose two early coverage ellipses in one native strip inside opaque paint."""
    dims = target.shape[1::-1]
    rows = model["splats"]
    backings = []
    for i,row in enumerate(rows[:8]):
        if (row.get("kind")!="ellipse" or protected(row) or row["color"][3]!=1
                or abs(row["rot"])>1.e-6 or max(row["size"])>.16 or not np.allclose(row["scale"],1.)):
            break
        backings.append(i)
    best,score = None,float("inf")
    for i,j in combinations(backings,2):
        pair = [rows[i],rows[j]]
        centers = np.array([[r["pos"][0],1-r["pos"][1]] for r in pair])*dims
        radii = np.array([r["size"] for r in pair])*dims*.5
        axis = centers[1]-centers[0]
        length = np.linalg.norm(axis)
        if length<1:
            continue
        u = axis/length
        v = np.array([-u[1],u[0]])
        along = np.linalg.norm(radii*u,axis=1)
        across = np.linalg.norm(radii*v,axis=1)
        low,high = min(-along[0],length-along[1])-.6,max(along[0],length+along[1])+.6
        center = centers[0]+u*((low+high)*.5)
        strip = {**solid_row("rectangle",*center,(high-low)*.5,max(across)+.6,
                             -math.atan2(u[1],u[0]),dims),"color":rows[i]["color"]}
        patch = precise_patch(strip,dims)
        if patch is None:
            continue
        area,k = patch
        if np.any((k>.015)&(target[area][...,3]<.965)):
            continue
        kept = list(rows)
        kept[i]=strip
        del kept[j]
        candidate = {**model,"splats":kept}
        loss = float(accuracy(compose(candidate,*dims),target).sum())
        if loss<score:
            best,score = candidate,loss
    return best


def fit_accent(model,target,cap,box,mask,work):
    left,top,right,bottom = box
    dims = target.shape[1::-1]
    area = np.s_[top:bottom,left:right]
    frame,changes = visible(model,dims)
    error = accuracy(frame,target)
    old_focus = float(error[area][mask].mean())
    if old_focus<.065:
        return model
    rows = model["splats"]
    weight = np.ones(target.shape[:2],np.float32)
    costs = remove_costs(target,weight,frame,changes)
    eligible = [i for i,r in enumerate(rows) if not protected(r)]
    positions = [None] if len(rows)<cap else []
    core = erode(target[...,3]>=.98,2)
    for cut in sorted(eligible,key=costs.__getitem__):
        if len(positions)>=3:
            break
        change = changes[cut]
        if change is not None:
            at,delta = change
            alpha = frame[at][...,3]
            if np.any(core[at] & (alpha>=.90) & (alpha-delta[...,3]<.90)):
                continue
        positions.append(cut)
    # Also consider the row currently painting this mark. Removing an incorrect
    # wide mark allows the background beneath it to become visible again.
    overlap = []
    cy,cx = np.nonzero(mask)
    for i in eligible:
        change = changes[i]
        if change is None:
            continue
        (ys,xs),delta = change
        y,x = cy+top-ys.start,cx+left-xs.start
        hit = (x>=0)&(x<xs.stop-xs.start)&(y>=0)&(y<ys.stop-ys.start)
        if hit.any():
            mass = float(abs(delta[y[hit],x[hit]]).sum())
            if mass>.02:
                overlap.append((mass,i))
    positions.extend(i for _,i in sorted(overlap,reverse=True)[:2])
    outside = erode(target[...,3]<.012,2)
    old_holes = np.sum(core & (frame[...,3]<.90))
    old_spill = np.sum(outside & (frame[...,3]>.10))
    best, best_loss = model, float(error.sum())
    priority = 1.+2.*mask.astype(np.float32)
    for cut in dict.fromkeys(positions):
        kept = rows.copy()
        under = frame[area].copy()
        if cut is not None:
            del kept[cut]
            change = changes[cut]
            if change is not None:
                (ys,xs),delta = change
                t,b = max(top,ys.start),min(bottom,ys.stop)
                l,r = max(left,xs.start),min(right,xs.stop)
                if t<b and l<r:
                    under[t-top:b-top,l-left:r-left] -= delta[t-ys.start:b-ys.start,l-xs.start:r-xs.start]
        result = search_row(under,target[area]-under,np.ones_like(priority),priority,work,
                            3793,2400,contained=True)
        if result is None:
            continue
        row = full_row(result[1],box,dims)
        candidate = quantize({**model,"splats":[*kept,row]})
        drawn = compose(candidate,*dims)
        loss = accuracy(drawn,target)
        total = float(loss.sum())
        if total>=best_loss or loss[area][mask].mean()>=old_focus*.78:
            continue
        if np.sum(core & (drawn[...,3]<.90))>old_holes or np.sum(outside & (drawn[...,3]>.10))>old_spill:
            continue
        best,best_loss = candidate,total
    return best


def refit_surrounding_ink(model,target,box,mask):
    """Keep essential opacity under the recovered mark while refitting its old colour."""
    left,top,right,bottom = box
    dims = target.shape[1::-1]
    frame = compose(model,*dims)
    old = frame[top:bottom,left:right].copy()
    trans = np.ones(target.shape[:2],np.float32)
    nearby = []
    rows = model["splats"].copy()
    for i in reversed(range(len(rows))):
        row = rows[i]
        patch = precise_patch(row,dims)
        if patch is None:
            continue
        (ys,xs),k = patch
        t,b = max(top,ys.start),min(bottom,ys.stop)
        l,r = max(left,xs.start),min(right,xs.stop)
        if t<b and l<r and i<len(rows)-1 and not protected(row):
            support = k[t-ys.start:b-ys.start,l-xs.start:r-xs.start]*trans[t:b,l:r]
            at = mask[t-top:b-top,l-left:r-left]
            near = float(support[~at].sum())
            if near>1 and support[at].sum()>.25:
                nearby.append((near,i,(ys,xs),k*trans[ys,xs]))
        trans[ys,xs] *= 1-k*row["color"][3]
    for _,i,area,coeff in sorted(nearby,key=lambda q:-q[0])[:4]:
        ink = np.array(rows[i]["color"])
        # For fixed geometry/alpha, final RGB is linear in this row's pigment.
        residual = target[area]-frame[area]
        correction = np.einsum("ij,ijk->k",coeff,residual[...,:3]-.5*residual[...,3:])/max(.001,float((coeff*coeff).sum()))
        tint = byte_color([*np.clip(ink[:3]+correction,0,ink[3]),ink[3]])/255
        color = np.array([*(tint[:3]*tint[3]),tint[3]])
        trial = frame[area].copy()
        trial[...,:3] += coeff[...,None]*(color[:3]-ink[:3])
        if accuracy(trial,target[area]).sum()<accuracy(frame[area],target[area]).sum():
            rows[i] = {**rows[i],"color":color.tolist()}
            frame[area] = trial
    candidate = {**model,"splats":rows}
    new = frame[top:bottom,left:right]
    truth = target[top:bottom,left:right]
    previous = accuracy(old,truth)
    final = accuracy(new,truth)
    return candidate if final[mask].mean()<=previous[mask].mean()+1/255 and final[~mask].mean()<previous[~mask].mean() else model


def recover_accents(model,source,budget,work):
    if budget>256 or not model["splats"] or source.getchannel("A").getextrema()[0]>=3:
        return model,{}
    cap = budget-int(model["background"][3]>=.5/255)
    target = reference(source,min(800,max(source.size)))
    frame = compose(model,*target.shape[1::-1])
    proposals = missing_accents(target,frame)
    changed = []
    for _,box,mask in proposals[:4]:
        candidate = fit_accent(model,target,cap,box,mask,work)
        if candidate is model and len(model["splats"])==cap:
            merged = combine_backings(model,target)
            if merged is not None:
                revised = fit_accent(merged,target,cap,box,mask,work)
                if revised is not merged:
                    before = compose(model,*target.shape[1::-1])
                    after = compose(revised,*target.shape[1::-1])
                    core = erode(target[...,3]>=.98,2)
                    exterior = erode(target[...,3]<.012,2)
                    if (accuracy(after,target).sum()<accuracy(before,target).sum()
                            and np.sum(core&(after[...,3]<.90))<=np.sum(core&(before[...,3]<.90))
                            and np.sum(exterior&(after[...,3]>.10))<=np.sum(exterior&(before[...,3]>.10))):
                        candidate = revised
        if candidate is not model:
            model = refit_surrounding_ink(candidate,target,box,mask)
            changed.append(list(box))
    return model,{"size":list(target.shape[1::-1]),"examined":min(4,len(proposals)),"accepted_boxes":changed}
