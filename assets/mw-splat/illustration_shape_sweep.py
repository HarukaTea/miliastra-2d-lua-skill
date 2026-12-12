# SPDX-License-Identifier: MPL-2.0
"""Reconsider a primitive's edge profile after all occluding layers are known."""
import math
import numpy as np

from illustration_fit import precise_patch, quantize, reference, weights
from illustration_focus import focal_weight
from low_count import unpack_row
from native_layers import byte_color, solid_row


def profiles(row, dims):
    w, h = dims
    x,y,lx,ly,angle,*_ = unpack_row(row,w,h)
    ex, ey = math.exp(lx), math.exp(ly)
    yield row
    # Match projected area when exchanging an ellipse and a rectangle.
    kind = row.get("kind","splat")
    for other in ("ellipse","rectangle","splat"):
        for factor in (.92,1.06):
            if other == kind and other != "splat":
                continue
            ratio = factor * (1.10 if other=="ellipse" and kind=="rectangle" else 1.)
            if other!="splat":
                yield solid_row(other,x,y,ex*ratio,ey*ratio,angle,dims)
                continue
            for fx,fy in ((.10,.12),(.27,.65),(.65,.27),(.70,.70),(1.,1.)):
                # The half-height of the ramp texture corresponds to 64 units at 900 high.
                raw = 64*h/900/np.array([fx,fy])
                extent = ratio*np.array([ex,ey])/(1-.48*np.array([fx,fy]))
                yield {"pos":row["pos"],"size":list(2*raw/dims),"scale":list(extent/raw),"rot":angle}


def adapt_profiles(model, source, pair, side):
    from illustration_hybrid import best_pigment, protected
    target = reference(source,side)
    h,w = target.shape[:2]
    dims = w,h
    priority = weights(target)*focal_weight(target,pair)
    rows = model["splats"]
    patches = [precise_patch(row,dims) for row in rows]
    # The remaining layers are immutable during a forward sweep. Keep their
    # transmittance only on the union of candidate footprints for this row.
    options = []
    tails = []
    through = np.ones((h,w),np.float32)
    for i in reversed(range(len(rows))):
        choices = [(r, p) for r in (profiles(rows[i],dims) if not protected(rows[i]) else ())
                   if (p:=precise_patch(r,dims)) is not None]
        if choices:
            areas = [p[0] for _,p in choices]
            union = tuple(slice(min(a[j].start for a in areas),max(a[j].stop for a in areas)) for j in (0,1))
            # Cache geometry only. The masks can be large for shape profiles outside a crop.
            options.append([r for r,_ in choices])
            tails.append((union,through[union].copy()))
        else:
            options.append([])
            tails.append(None)
        if patches[i] is not None:
            a,k = patches[i]
            through[a] *= 1-rows[i]["color"][3]*k
    frame = np.broadcast_to(model["background"],(h,w,4)).astype(np.float32).copy()
    for row,patch in zip(rows,patches):
        if patch is not None:
            a,k = patch
            ink = np.asarray(row["color"],np.float32)
            frame[a] += k[...,None]*(ink-ink[3]*frame[a])
    below = np.broadcast_to(model["background"],frame.shape).astype(np.float32).copy()
    output = []
    for row,patch,choices,tail in zip(rows,patches,reversed(options),reversed(tails)):
        chosen = row
        if choices and patch is not None:
            union,trans = tail
            def offset(a):
                return tuple(slice(s.start-u.start,s.stop-u.start) for s,u in zip(a,union))
            old_area,old_mask = patch
            ink = np.asarray(row["color"],np.float32)
            old_delta = (old_mask*trans[offset(old_area)])[...,None]*(ink-ink[3]*below[old_area])
            frame[old_area] -= old_delta
            residual = target[union]-frame[union]
            best = float(np.sum(priority[old_area][...,None]*old_delta*(2*residual[offset(old_area)]-old_delta)*[1,1,1,3]))
            for shape in choices:
                area,k = precise_patch(shape,dims)
                rel = offset(area)
                part = best_pigment(below[area],residual[rel],k*trans[rel],priority[area])
                if part is not None and part[0] > best + .0005:
                    best = part[0]
                    tint=byte_color(part[1])/255
                    chosen={**row,**shape,"kind":shape.get("kind","splat"),
                            "color":[*(tint[:3]*tint[3]),tint[3]]}
            patch = precise_patch(chosen,dims)
            area,k = patch
            ink = np.asarray(chosen["color"],np.float32)
            frame[area] += (k*trans[offset(area)])[...,None]*(ink-ink[3]*below[area])
        if patch is not None:
            area,k = patch
            ink = np.asarray(chosen["color"],np.float32)
            below[area] += k[...,None]*(ink-ink[3]*below[area])
        output.append(chosen)
    return quantize({**model,"splats":output})
