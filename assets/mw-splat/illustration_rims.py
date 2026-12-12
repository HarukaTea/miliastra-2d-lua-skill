# SPDX-License-Identifier: MPL-2.0
"""Reconstruct a cropped coloured rim with layer centres allowed outside the canvas."""
import math
import numpy as np
from PIL import Image

from illustration_detail import painted
from illustration_fit import weights
from native_layers import compose


def curve_ellipse(u,v,orientation,origin,dims,ink):
    n=len(u);span=np.ptp(u)
    if n<6 or span<6:return None
    middle=(u[0]+u[-1])*.5;best=None
    for off in (-.43,-.2,0.,.2,.43):
        uc=middle+off*span;min_a=np.max(abs(u-uc))+.09
        for factor in (1.015,1.055,1.15,1.33,1.65,2.1):
            a=min_a*factor;z=np.sqrt(np.maximum(0,1-((u-uc)/a)**2))
            design=np.column_stack((np.ones(n),u-uc,z))
            vc,shear,bb=np.linalg.lstsq(design,v,rcond=None)[0]
            if bb<=.5 or bb>max(dims)*2.8 or abs(shear)>2.8:continue
            pred=vc+shear*(u-uc)+bb*z
            err=float(np.mean(np.sqrt((pred-v)**2+.36)))
            if vc>np.median(v)*1.1 or np.min(vc+shear*(u-uc)-bb*z)>1.5:continue
            price=err+.005*(a+bb)/max(1,span)+.06*max(0,vc)
            if best is None or price<best[0]:
                matrix=orientation@np.array([[a,0],[shear*a,bb]])
                axes,radii,_=np.linalg.svd(matrix)
                center=origin+orientation@np.array([uc,vc])
                row=painted("ellipse",center,*radii,-math.atan2(axes[1,0],axes[0,0]),dims,ink)
                best=price,row
    return best[1] if best else None


def profiles(mask,side):
    # Coordinate v runs from the frame into the image for every orientation.
    if side==8:return mask[::-1,:].T
    if side==2:return mask.T
    if side==1:return mask
    return mask[:,::-1]


def rim_groups(target,under,edges):
    h,w=target.shape[:2];dims=(w,h)
    if not edges:return []
    rgb=target[...,:3];red,green,blue=rgb.transpose(2,0,1);lum=.27*red+.54*green+.19*blue
    im=Image.fromarray(np.uint8(rgb*255+.5));labels=np.asarray(im.quantize(10,dither=Image.Dither.NONE))
    masks=[lum>.84,lum>.91,(red-green>.17)&(red>.66),(red-blue>.19)&(red>.65),
           (blue-green>.12)&(blue>.62)]+[labels==i for i in np.unique(labels)]
    wt=weights(target)
    original=np.sum(wt[...,None]*(target-under)**2)
    best=[];max_rows=7
    for side in edges:
        rotation,origin={8:(np.array([[1.,0],[0,-1.]]),np.array([0.,h])),
                         2:(np.eye(2),np.zeros(2)),
                         1:(np.array([[0.,1],[1.,0]]),np.zeros(2)),
                         4:(np.array([[0.,-1],[1.,0]]),np.array([w,0.]))}[side]
        candidates=[]
        for mask in masks:
            if np.sum(mask)<12:continue
            uv=profiles(mask,side);n,depth=uv.shape
            positions=np.arange(depth)[None,:]
            extent=np.max(np.where(uv,positions,-1),axis=1)+1
            valid=(extent>1)&(extent<depth-1)&(uv.sum(1)>=1)
            gaps=np.flatnonzero(np.diff(np.r_[False,valid,False]))
            for a,b in zip(gaps[::2],gaps[1::2]):
                if b-a<max(8,n*.15):continue
                reach=extent[a:b].astype(float)
                if np.ptp(reach)<1.6:continue
                support=uv[a:b,:]
                pixels=profiles(np.arange(h*w).reshape(h,w),side)[a:b,:]
                ink=np.median(rgb.reshape(-1,3)[pixels[support]],axis=0)
                breaks=[(a,b)]
                smooth=np.convolve(np.pad(reach,(2,2),mode="edge"),[.1,.2,.4,.2,.1],mode="valid")
                valleys=np.flatnonzero((smooth[1:-1]<=smooth[:-2])&(smooth[1:-1]<smooth[2:]))+1
                splits=[j for j in valleys if j>=max(5,len(reach)*.18) and len(reach)-j>=max(5,len(reach)*.18)]
                if splits:
                    valley=max(splits,key=lambda z:min(smooth[:z].max(),smooth[z:].max())-smooth[z])
                    if min(smooth[:valley].max(),smooth[valley:].max())-smooth[valley]>1.4:
                        breaks=[(a,a+valley+1),(a+valley,b)]
                rows=[]
                for x0,x1 in breaks:
                    row=curve_ellipse(np.arange(x0,x1)+.5,extent[x0:x1]-.1,rotation,origin,dims,ink)
                    if row is not None:rows.append(row)
                if not rows:continue
                # Smaller edge-filled surfaces can carve the larger coloured coat.
                mid=float(np.median(reach));at_edge=float(np.mean(uv[a:b,0]))
                candidates.append((rows,mid,at_edge))
        if not candidates:continue
        def evaluate(group):
            coating=compose({"background":[0.,0.,0.,0.],"splats":group},w,h)
            frame=under*(1-coating[...,3:])+coating
            return float(original-np.sum(wt[...,None]*(target-frame)**2))
        scored=[]
        for rows,outer,_ in candidates:
            scored.append((evaluate(rows),rows))
            for fill,inner,contact in candidates:
                if inner>=outer-1 or contact<.44 or len(rows)+len(fill)>max_rows:continue
                both=rows+fill;scored.append((evaluate(both),both))
        if scored:
            gain,group=max(scored,key=lambda it:it[0])
            if gain>.02:best.append(group)
    return best


def touching_coat(rgb, side):
    """Trace the two sides of a coloured band directly from its pale open end."""
    strips = np.stack([profiles(channel, side) for channel in rgb.transpose(2, 0, 1)], axis=-1)
    count, depth = strips.shape[:2]
    if min(count, depth) < 7:
        return None
    light = strips.min(axis=2) > .86
    runs = []
    for lane, bright in zip(strips, light):
        dark = np.flatnonzero(~bright)
        if not len(dark) or not 2 <= dark[0] < .75 * depth:
            continue
        a = dark[0]
        sample = lane[a:min(depth, a + max(4, round(depth * .14)))]
        pig = sample[np.argmin(sample.mean(axis=1))]
        if np.ptp(pig) > .17 and pig.mean() > .38:
            runs.append(pig)
    if len(runs) < max(5, .17 * count):
        return None
    pigments = np.asarray(runs)
    distances = np.linalg.norm(pigments[:, None] - pigments[None, :], axis=2)
    neighbours = distances < .20
    cluster = neighbours[np.argmax(neighbours.sum(axis=1))]
    if cluster.sum() < .43 * len(runs):
        return None
    interior = np.median(strips[light & (np.arange(depth)[None, :] < max(3, depth * .22))], axis=0)
    typical = np.median(pigments[cluster], axis=0) - interior
    direction = typical / max(.001, np.linalg.norm(typical))
    along = (pigments - interior) @ direction
    orthogonal = np.linalg.norm(pigments - interior - along[:, None] * direction, axis=1)
    same = (orthogonal < .103) & (along > .1)
    if not same.any():
        return None
    ink = np.clip(interior + direction * np.quantile(along[same], .78), 0., 1.)
    axis = ink - interior
    contrast = np.linalg.norm(axis)
    if contrast < .25:
        return None
    signal = (strips - interior) @ axis / contrast**2
    residual = np.linalg.norm(strips - interior - signal[..., None] * axis, axis=2)
    coat = (signal > .225) & (signal < 1.24) & (residual < .046 + .096 * contrast)
    inside = np.zeros(count)
    outside = np.zeros(count)
    for u, line in enumerate(coat):
        crossings = np.flatnonzero(np.diff(np.r_[False, line, False]))
        for lo, hi in zip(crossings[::2], crossings[1::2]):
            if hi - lo < 2 or hi >= depth - 1:
                continue
            if lo >= 2 and (not light[u, :lo].mean() > .68 or lo > .82 * depth):
                continue
            inside[u], outside[u] = lo, hi
            break
    good = outside > 0
    if good.sum() < .33 * count:
        return None
    indices = np.flatnonzero(good)
    # Keep the contiguous run with the most painted area, tolerating a few
    # fading samples on a highlight. Distant background streaks stay separate.
    segments = np.split(indices, np.flatnonzero(np.diff(indices) > max(3, .055 * count)) + 1)
    run = max(segments, key=lambda a: outside[a].sum())
    if np.ptp(run) < .39 * count:
        return None
    low, high = run[0], run[-1]
    positions = np.arange(low, high + 1)
    for curve in (inside, outside):
        vals = np.interp(positions, run, curve[run])
        smooth = np.lib.stride_tricks.sliding_window_view(np.pad(vals, 2, mode="edge"), 5)
        curve[:] = 0.
        curve[positions] = np.median(smooth, axis=-1)
    if inside.max() < 4 or np.max(outside) < 6 or np.ptp(inside[positions]) < 3:
        return None
    selected = coat & (np.arange(depth)[None, :] >= inside[:, None]) & (np.arange(depth)[None, :] < outside[:, None])
    if selected.sum() < 9:
        return None
    return inside, outside, np.median(strips[selected], axis=0), interior


def open_disks(curve, color, side, rect, dims):
    """Fit a union in coordinates whose lower edge is the real source frame."""
    from illustration_union import optimize
    l, t, r, b = rect
    count = len(curve)
    depth = b - t if side in (2, 8) else r - l
    active = np.flatnonzero(curve > .5)
    if len(active) < 6:
        return []
    lo, hi = active[0], active[-1] + 1
    smooth = np.convolve(np.pad(curve, (3, 3), mode="edge"), np.array([1, 2, 3, 4, 3, 2, 1]) / 16, mode="valid")
    peaks = [i for i in range(lo + 2, hi - 2) if smooth[i] >= smooth[i - 1] and smooth[i] > smooth[i + 1]]
    main = int(np.argmax(smooth))
    peaks = [j for j in peaks if abs(j - main) >= max(5, .16 * (hi - lo)) and smooth[j] > .37 * smooth[main]]
    centers = [main]
    if peaks:
        def relief(j):
            a, b = sorted((main, j))
            return smooth[j] - smooth[a:b + 1].min()
        second = max(peaks, key=relief)
        if relief(second) > max(1.1, .038 * smooth[main]):
            centers = sorted((main, second))
    if len(centers) == 2:
        a, z = centers
        saddle = int(a + np.argmin(smooth[a:z + 1]))
        blocks = [(lo, saddle), (saddle, hi), (a, z)]
        centers += [saddle]
    else:
        blocks = [(lo, hi)]
    seed = []
    for cx, (u0, u1) in zip(centers, blocks):
        height = max(2., smooth[cx])
        width = max(cx - u0, u1 - cx, 3.)
        seed.append((cx + .5, depth + .34 * height, width * 1.25, 1.34 * height, 0.))
    y = np.arange(depth)[:, None] + .5
    mask = np.clip(curve[None, :] - depth + y + .5, 0., 1.)
    # Preserve surrounding blank columns while fitting partly off-canvas ellipses.
    pad = max(5, round((hi - lo) * .13))
    padded = np.pad(mask, ((0, 0), (pad, pad)))
    seed = [[cx + pad, cy, hx, hy, a] for cx, cy, hx, hy, a in seed]
    pars = optimize(["ellipse"] * len(seed), seed, padded, (0, 0, count + 2 * pad, depth), steps=48)
    # Convert the two canonical pixel axes back to image space, including reflections.
    transforms = {8: ([[1, 0], [0, 1]], (l, t)), 2: ([[1, 0], [0, -1]], (l, b)),
                  1: ([[0, -1], [1, 0]], (r, t)), 4: ([[0, 1], [1, 0]], (l, t))}
    matrix, offset = transforms[side]
    matrix = np.array(matrix, float)
    result = []
    for cx, cy, ex, ey, angle in pars:
        center = np.array(offset) + matrix @ [cx - pad, cy]
        vector = matrix @ [math.cos(angle), -math.sin(angle)]
        result.append(painted("ellipse", center, ex, ey, -math.atan2(vector[1], vector[0]), dims, color))
    return result


def preserve_open_coats(model, source, cap, parts, pair):
    from illustration_fit import reference, visible, remove_costs
    from illustration_focus import focal_weight
    from native_layers import quantize
    if cap < 40 or source.getchannel("A").getextrema() != (255, 255):
        return model, []
    target = reference(source, 384)
    h, w = target.shape[:2]
    dims = (w, h)
    records = []
    priority = weights(target) * focal_weight(target, pair)
    for part in parts:
        if part["kind"] != "cropped rim":
            continue
        box = tuple(round(v * dims[i % 2]) for i, v in enumerate(part["bounds"]))
        l, t, r, b = box
        reg = np.s_[t:b, l:r]
        for side, touches in zip((1, 2, 4, 8), (l == 0, t == 0, r == w, b == h)):
            if not touches:
                continue
            measurement = touching_coat(target[reg][..., :3], side)
            if measurement is None:
                continue
            inner, outer, ink, pale = measurement
            rim = open_disks(outer, ink, side, box, dims)
            fill = open_disks(inner, pale, side, box, dims)
            if not rim or not fill:
                continue
            group = [{**row, "region_fit": "open coat"} for row in rim + fill]
            candidate = quantize({**model, "splats": [*model["splats"], *group]})
            before = compose(model, w, h)
            reference_rgb = target[..., :3]
            initial = abs(before[..., :3] - reference_rgb).mean(axis=2)
            direct = compose(candidate, w, h)
            if abs(direct[reg][..., :3] - reference_rgb[reg]).mean() >= initial[reg].mean() * .96:
                continue
            rows = candidate["splats"]
            for _ in range(max(0, len(rows) - cap)):
                frame, changes = visible(candidate, dims)
                costs = remove_costs(target, priority, frame, changes)
                for j, row in enumerate(rows[:-len(group)]):
                    if row.get("feature") or row.get("ink_group") or row.get("region_fit") == "open coat":
                        costs[j] = np.inf
                del rows[int(np.argmin(costs[:-len(group)]))]
            frame = compose(candidate, w, h)
            error = abs(frame[..., :3] - reference_rgb).mean(axis=2)
            if error[reg].mean() < .955 * initial[reg].mean() and error.mean() <= initial.mean() + .00008:
                model = candidate
                records.append({"bounds": part["bounds"], "controls": len(group),
                                "local_rgb_error_ratio": round(float(error[reg].mean() / initial[reg].mean()), 4)})
    return model, records
