# SPDX-License-Identifier: MPL-2.0
"""Fit a small stack against the visible composite, keeping the standard mw_splat IR."""
import math

import numpy as np
from PIL import Image

from material_fidelity import material_regions
from micro_detail import edge_strength
from ramp_refine import RAMP_AT_900, TEXTURE_OFFSET, patch_geometry, render, sampled_kernel


def resize_field(field, size):
    if field.shape[:2] == (size[1], size[0]):
        return field
    return np.stack([np.asarray(Image.fromarray(channel).resize(size, Image.Resampling.LANCZOS))
                     for channel in field.transpose(2, 0, 1)], axis=-1).clip(0, 1)


def unpack_row(row, width, height):
    dims = np.array([width, height])
    raw = np.array(row["size"]) * dims / 2
    extent = np.maximum(.18, raw * row["scale"])
    fraction = np.minimum(1., (RAMP_AT_900 * height / 900) / np.maximum(raw, 1e-8))
    color = np.array(row["color"])
    straight = np.clip(color[:3] / max(color[3], 1e-8), 0., 1.)
    return [row["pos"][0]*width, (1-row["pos"][1])*height,
            *np.log(extent), row["rot"], *np.log(np.maximum(fraction, 1e-6)), *straight, color[3]]


def pack_rows(ir, parameters, width, height):
    dims = np.array([width, height])
    cap = RAMP_AT_900*height/900
    rows = []
    for old, p in zip(ir["splats"], parameters):
        raw_before = np.array(old["size"]) * dims / 2
        # When the whole footprint is the ramp, many size/scale pairs draw the
        # same thing. Keep the original factorisation for native consumers.
        raw = np.where(p[5:7] >= -1e-7, np.minimum(raw_before, cap), cap/np.exp(p[5:7]))
        raw = np.maximum(raw, 1e-8)
        if old.get("kind","splat") != "splat":
            raw = np.exp(p[2:4])
        rows.append({**old, "pos": [p[0]/width, 1-p[1]/height], "rot": p[4],
                     "size": (2*raw/dims).tolist(), "scale": (np.exp(p[2:4])/raw).tolist(),
                     "color": [*(p[7:10]*p[10]), p[10]]})
    return {**ir, "splats": rows}


def footprint(p, width, height, kind="splat"):
    """Native opacity and its geometric derivatives in the covered rectangle."""
    cx, cy, _, _, angle = p[:5]
    hx, hy = np.exp(p[2:4])
    rx, ry = np.exp(p[2:4]+p[5:7])
    c, s = math.cos(angle), math.sin(angle)
    ex, ey = abs(c)*hx+abs(s)*hy, abs(s)*hx+abs(c)*hy
    pad = 0 if kind=="splat" else 1
    l, r = max(0, math.floor(cx-ex)-pad), min(width, math.ceil(cx+ex)+pad)
    t, b = max(0, math.floor(cy-ey)-pad), min(height, math.ceil(cy+ey)+pad)
    if l >= r or t >= b:
        return None
    x = np.arange(l, r, dtype=np.float32)[None, :]+.5-np.float32(cx)
    y = np.float32(cy)-np.arange(t, b, dtype=np.float32)[:, None]-.5
    u, v = c*x+s*y, -s*x+c*y
    if kind != "splat":
        if kind == "ellipse":
            q = np.maximum(1e-7, np.hypot(u/hx,v/hy))
            gu, gv = -u/(hx*hx*q), -v/(hy*hy*q)
            length = np.maximum(1e-7,np.hypot(gu,gv))
            distance, gu, gv = (1-q)/length, gu/length, gv/length
        elif kind == "triangle":
            norm = math.hypot(2/hx,1/hy)
            side = (1-v/hy-2*np.abs(u)/hx)/norm
            base = v+hy
            use_side = side<base
            distance = np.minimum(side,base)
            gu = np.where(use_side,-np.sign(u)*2/(hx*norm),0)
            gv = np.where(use_side,-1/(hy*norm),1)
        elif kind == "rectangle":
            a,bottom = hx-np.abs(u),hy-np.abs(v)
            distance = np.minimum(a,bottom)
            gu,gv = np.where(a<bottom,-np.sign(u),0),np.where(a<bottom,0,-np.sign(v))
        else:
            raise ValueError(f"Unknown native shape {kind}")
        edge = np.abs(distance)<.5
        return np.s_[t:b,l:r], np.clip(distance+.5,0,1).astype(np.float32), (u,v,gu*edge,gv*edge,c,s,hx,hy)
    ax = np.maximum(0, np.abs(u)-np.float32(hx-rx)) / np.float32(rx)
    ay = np.maximum(0, np.abs(v)-np.float32(hy-ry)) / np.float32(ry)
    a = np.sign(u)*ax-TEXTURE_OFFSET
    d = np.sign(v)*ay+TEXTURE_OFFSET
    distance = np.hypot(a, d)
    inside = (np.abs(u) <= hx) & (np.abs(v) <= hy) & (distance < 1)
    z = np.where(inside, 1-distance, 0)
    kernel = z*(.5+z*(1.5-z))
    slope = np.where(inside, -(.5+3*z*(1-z))/np.maximum(distance, 1e-8), 0)
    du = slope*a*(ax > 0)/np.float32(rx)
    dv = slope*d*(ay > 0)/np.float32(ry)
    return np.s_[t:b, l:r], kernel, (u, v, du, dv, c, s, hx, hy)


def forward(parameters, background, width, height, kinds=None):
    pixels = np.empty((height, width, 4), dtype=np.float32)
    pixels[:] = background
    tape = []
    for i,p in enumerate(parameters):
        kind = kinds[i] if kinds else "splat"
        patch = footprint(p, width, height, kind)
        if patch is None:
            tape.append(None)
            continue
        area, kernel, geometry = patch
        under = pixels[area]
        ink = np.array([*p[7:10], 1.], dtype=np.float32)
        difference = ink - under
        under += (kernel*p[10]).astype(np.float32)[..., None]*difference
        tape.append((area, kernel, geometry, difference,kind))
    return pixels, tape


def backward(parameters, tape, image_gradient):
    # Reverse source-over composition. Each upper layer attenuates every
    # change below it, including changes to the alpha of an underlying splat.
    grad = np.zeros_like(parameters)
    for i in reversed(range(len(tape))):
        if tape[i] is None:
            continue
        p = parameters[i]
        area, kernel, (u, v, du, dv, c, s, hx, hy), difference,kind = tape[i]
        image_grad = image_gradient[area]
        ink_grad = np.einsum("ijk,ijk->ij", image_grad, difference)
        coverage_grad = (ink_grad*p[10]).astype(np.float32)
        gu, gv = coverage_grad*du, coverage_grad*dv
        sx, sy = gu.sum(), gv.sum()
        grad[i, 0] = -c*sx+s*sy
        grad[i, 1] = s*sx+c*sy
        grad[i, 2] = -(gu*u).sum()
        grad[i, 3] = -(gv*v).sum()
        grad[i, 4] = (gu*v-gv*u).sum()
        if kind=="splat":
            grad[i, 5] = (gu*(hx*np.sign(u)-u)).sum()
            grad[i, 6] = (gv*(hy*np.sign(v)-v)).sum()
        grad[i, 7:10] = np.einsum("ij,ijk->k", kernel, image_grad[..., :3])*p[10]
        grad[i, 10] = (ink_grad*kernel).sum()
        image_grad *= (1-p[10]*kernel).astype(np.float32)[..., None]
    return grad


def half_image(array):
    # Crop one trailing row/column at odd dimensions. Gradients below use
    # exactly this support; the full resolution term still sees those pixels.
    h, w = array.shape[:2]
    return array[:h//2*2, :w//2*2].reshape(h//2, 2, w//2, 2, -1).mean(axis=(1, 3))


class AppearanceLoss:
    def __init__(self, target, focus, preserve_inner):
        self.target = target
        alpha = target[..., 3]
        self.clear = alpha < .025
        priority = 1+2*focus
        solid, flat, translucent = material_regions(target)
        self.solid = solid.astype(np.float32)*priority
        self.flat = flat.astype(np.float32)*priority
        self.translucent = translucent.astype(np.float32)*priority
        self.weight = (priority*(.8+.35*alpha+1.3*np.minimum(1, 4*edge_strength(target))))[..., None]
        density=box_average((alpha>.45).astype(np.float32),2)
        self.weight *= (1+1.8*alpha*(1-density)**2)[...,None]
        self.edge_weights = []
        for axis in (0, 1):
            diff = np.abs(np.diff(target, axis=axis)).max(axis=-1)
            sides = (np.s_[:-1, :], np.s_[1:, :]) if axis == 0 else (np.s_[:, :-1], np.s_[:, 1:])
            weight = (.09+np.minimum(1., 4.5*diff))*(priority[sides[0]]+priority[sides[1]])*.5
            if preserve_inner:
                weight *= 1+.9*(np.minimum(alpha[sides[0]], alpha[sides[1]]) > .82)
            weight += 1.5*(flat[sides[0]] & flat[sides[1]])
            self.edge_weights.append(weight[..., None])

    def gradient(self, image):
        diff = image-self.target
        # A robust color term keeps high-contrast ink at its original color;
        # the quadratic component still pulls deep holes back into the shape.
        grad = self.weight*(diff/np.sqrt(diff*diff+.075**2)+1.8*diff)
        # Protect solid underpaint and translucent washes independently. Both
        # are measured against the source alpha, including faded materials.
        grad[..., 3] += 3.0*self.solid*np.minimum(0., diff[..., 3]) / np.sqrt(diff[...,3]**2+.035**2)
        grad[..., 3] += 1.1*self.translucent*diff[..., 3] / np.sqrt(diff[...,3]**2+.045**2)
        grad[..., :3] += .85*self.flat[...,None]*diff[..., :3]/np.sqrt(diff[..., :3]**2+.045**2)
        grad[..., 3] += .98*self.clear*np.minimum(1., np.maximum(0., diff[..., 3])*20)
        for axis, weights in enumerate(self.edge_weights):
            edge = np.diff(diff, axis=axis)
            derivative = .70*weights*edge/np.sqrt(edge*edge+.055**2)
            if axis == 0:
                grad[:-1] -= derivative
                grad[1:] += derivative
            else:
                grad[:, :-1] -= derivative
                grad[:, 1:] += derivative
        grad[..., 3] *= 1.55
        return grad.astype(np.float32, copy=False)


def train_stack(ir, reference, focus, display_width, preserve_inner, steps=106, *, active_rows=None, repair_mask=None):
    """Yield IR checkpoints; selection uses the full-size quantized export."""
    h, w = reference.shape[:2]
    # At tiny budgets the working image resolves the display and a finer
    # scale. Full-canvas verification is independent of this bounded fit.
    scale = min(1., 152/max(h, w))
    width, height = max(2, round(w*scale)), max(2, round(h*scale))
    target = resize_field(reference, (width, height))
    priorities = resize_field(focus[..., None], (width, height))
    if repair_mask is not None:
        priorities=priorities+10*resize_field(repair_mask[...,None],(width,height))
    loss = AppearanceLoss(target, priorities[..., 0], preserve_inner)
    coarse = AppearanceLoss(half_image(target), half_image(priorities)[..., 0], preserve_inner)
    params = np.array([unpack_row(row, width, height) for row in ir["splats"]], dtype=np.float64)
    fixed=None if active_rows is None else ~np.isin(np.arange(len(params)),active_rows)
    original=params.copy() if fixed is not None else None
    kinds = [row.get("kind","splat") for row in ir["splats"]]
    mean, variance = np.zeros_like(params), np.zeros_like(params)
    rates = np.array([.48, .48, .041, .041, .033, .11, .11, .028, .028, .028, .032])
    checkpoints = {max(1, steps//4), max(1, steps//2), steps}
    for index in range(1, steps+1):
        image, tape = forward(params, ir["background"], width, height,kinds)
        image_grad = loss.gradient(image)
        half_grad = coarse.gradient(half_image(image))
        # Each coarse pixel represents four fine ones. The scale here is
        # relative to the summed, rather than averaged, fine-pixel loss.
        for y in (0, 1):
            for x in (0, 1):
                image_grad[y:height//2*2:2, x:width//2*2:2] += .75*half_grad
        gradient = backward(params, tape, image_grad)
        mean = .9*mean+.1*gradient
        variance = .99*variance+.01*gradient*gradient
        decay = .20+.80*(1-index/steps)**1.25
        params -= rates*decay*(mean/(1-.9**index))/(np.sqrt(variance/(1-.99**index))+1e-7)
        params[:, 0] = np.clip(params[:, 0], -width, 2*width)
        params[:, 1] = np.clip(params[:, 1], -height, 2*height)
        params[:, 2:4] = np.clip(params[:, 2:4], math.log(.27), math.log(3*max(width,height)))
        soft_min = np.minimum(.9, np.maximum(.045, .34/np.exp(params[:, 2:4])))
        params[:, 5:7] = np.clip(params[:, 5:7], np.log(soft_min), 0.)
        np.clip(params[:, 7:], 0., 1., out=params[:, 7:])
        if fixed is not None:
            params[fixed]=original[fixed]
        if index in checkpoints:
            model=pack_rows(ir, params, width, height)
            if fixed is not None:
                for i in np.flatnonzero(fixed):
                    model["splats"][i]=ir["splats"][i]
            yield index, model


def box_average(field, radius):
    padded = np.pad(field, radius, mode="constant")
    sums = np.pad(padded.cumsum(0, dtype=np.float64).cumsum(1), ((1, 0), (1, 0)))
    span = 2*radius+1
    return ((sums[span:, span:]-sums[span:, :-span]-sums[:-span, span:]+sums[:-span, :-span])
            / span**2).astype(np.float32)


def sites(importance, visible):
    side = max(importance.shape)
    response = importance+.7*box_average(importance, max(1, round(side*.035)))
    response += .6*box_average(importance, max(2, round(side*.09)))
    response *= visible
    peaks = response.copy()
    radius = max(2, round(.07*side))
    for _ in range(9):
        y, x = np.unravel_index(np.argmax(peaks), peaks.shape)
        if peaks[y, x] < 1e-7:
            break
        yield int(x), int(y)
        peaks[max(0, y-radius):y+radius+1, max(0, x-radius):x+radius+1] = 0


def moment_shapes(x, y, target, residual):
    """Orient each proposal using the local residual of a similar paint colour."""
    h, w = target.shape[:2]
    side = max(h, w)
    at = residual[y, x]
    for reach in (max(2.4, .052*side), .12*side, .25*side, .52*side):
        radius = math.ceil(1.8*reach)
        l, r = max(0, x-radius), min(w, x+radius+1)
        t, b = max(0, y-radius), min(h, y+radius+1)
        ys, xs = np.ogrid[t:b, l:r]
        local = target[t:b,l:r]
        likeness = np.sum((local-target[y, x])**2, axis=2)
        alignment = np.maximum(0., np.einsum("ijk,k->ij", residual[t:b,l:r], at))
        kernel = np.exp(-.83*((xs-x)**2+(ys-y)**2)/reach**2)
        weights = kernel*alignment*np.exp(-likeness/(.075 if reach < .2*side else .23))
        mass = weights.sum()
        if mass < 1e-5:
            continue
        weights /= mass
        cx, cy = float((weights*xs).sum()), float((weights*ys).sum())
        dx, dy = xs-cx, ys-cy
        xx, yy, xy = (weights*dx*dx).sum(), (weights*dy*dy).sum(), (weights*dx*dy).sum()
        gap = math.hypot(xx-yy, 2*xy)
        sx = max(.85, 1.85*math.sqrt(max(0., (xx+yy+gap)*.5)))
        sy = max(.65, 1.85*math.sqrt(max(0., (xx+yy-gap)*.5)))
        angle = -.5*math.atan2(2*xy, xx-yy)
        for scale, soft in ((.82, .24), (1.16, .65)):
            yield cx+.5, cy+.5, sx*scale, sy*scale, angle, soft


def stroke_shapes(x, y, target):
    """Measure contiguous paint runs. The perpendicular run estimates stroke width."""
    h, w = target.shape[:2]
    n = 24
    directions = np.arange(2*n)*math.pi/n
    dx, dy = np.cos(directions), np.sin(directions)
    distance = np.arange(1, max(w,h)+1)
    def lengths(ox, oy, reference):
        xs = np.rint(ox+dx[:, None]*distance).astype(np.int32)
        ys = np.rint(oy+dy[:, None]*distance).astype(np.int32)
        in_frame = (xs >= 0)&(xs < w)&(ys >= 0)&(ys < h)
        values = target[np.clip(ys,0,h-1), np.clip(xs,0,w-1)]
        close = (np.square(values-reference).sum(axis=2) < .185)
        # Keep at least part of the paint across anti-aliased fine strokes.
        close &= values[..., 3] >= max(.08, reference[3]*.42)
        good = close & in_frame
        return np.argmax(np.pad(~good, ((0,0),(0,1)), constant_values=True), axis=1)

    runs = lengths(x, y, target[y,x])
    spans = runs[:n]+runs[n:]+1
    cross = np.roll(spans, n//2)
    ranked = np.argsort(-(spans/(1+cross)**.32))
    chosen = []
    for i in ranked:
        if any(min(abs(i-k), n-abs(i-k)) < 3 for k in chosen):
            continue
        chosen.append(i)
        mid = (runs[i]-runs[i+n])*.5
        cx, cy = x+mid*dx[i], y+mid*dy[i]
        px, py = int(np.clip(round(cx),0,w-1)), int(np.clip(round(cy),0,h-1))
        across = lengths(cx, cy, target[py,px])
        k = (i+n//2)%(2*n)
        breadth = across[k]+across[(k+n)%(2*n)]+1
        offset = (across[k]-across[(k+n)%(2*n)])*.5
        cx, cy = cx+dx[k]*offset+.5, cy+dy[k]*offset+.5
        for length, width, soft in ((.50,.43,.23),(.53,.54,.43)):
            yield cx, cy, max(.65,spans[i]*length), max(.53,breadth*width), -directions[i], soft
        if len(chosen) == 3:
            break


def shape_row(geometry, dims):
    x, y, ex, ey, angle, softness = geometry
    w, h = dims
    cap = RAMP_AT_900*h/900
    raw = cap/softness
    return {"pos":[x/w, 1-y/h], "size":[2*raw/w, 2*raw/h], "scale":[ex/raw, ey/raw],
            "rot":float(angle)}


def ink_patch(row,dims):
    kind = row.get("kind","splat")
    if kind=="splat":
        bounds = patch_geometry(row,*dims)
        if bounds is None:
            return None
        (t,b,l,r),axes = bounds
        return np.s_[t:b,l:r],sampled_kernel(row,axes,dims).astype(np.float32)
    p = unpack_row({**row,"color":[0,0,0,1]},*dims)
    patch = footprint(np.array(p),*dims,kind)
    return patch[:2] if patch is not None else None


def paint_gain(row, canvas, residual, weight, dims):
    """Solve the colour and alpha of one new layer against its actual underpaint."""
    patch = ink_patch(row,dims)
    if patch is None:
        return None
    area,mask = patch
    wk = weight[area]*mask
    wk2 = wk*mask
    mass = wk2.sum()
    if mass < 1e-6:
        return None
    base = canvas[area]
    diff = residual[area]
    rgb = base[..., :3]
    pull = np.einsum("ij,ijk->k", wk, diff[..., :3])
    avg = np.einsum("ij,ijk->k", wk2, rgb)/mass
    rgb_var = np.einsum("ij,ijk,ijk->", wk2, rgb-avg, rgb-avg)
    free = 1-base[..., 3]
    alpha_weight = 2.65
    energy = rgb_var+alpha_weight*np.sum(wk2*free*free)
    dot = (np.einsum("ij,ijk,ijk->", wk, diff[..., :3], avg-rgb)
           +alpha_weight*np.sum(wk*diff[..., 3]*free))
    opt = float(np.clip(dot/max(energy,1e-7),0,1))
    # Fully opaque is also useful when the exact unconstrained color falls
    # outside the premultiplied RGBA gamut.
    best = None
    for alpha in (opt, 1.):
        color = np.array([*np.clip(pull/mass+alpha*avg,0,alpha),alpha], dtype=np.float32)
        delta = mask[..., None] * (color-alpha*base)
        gain = np.einsum("ij,ijk,ijk->k",weight[area],delta,2*diff-delta)
        gain = float(gain[:3].sum()+alpha_weight*gain[3])
        if best is None or gain > best[0]:
            best = gain, color, area, delta
    return best


def paint_structure(ir, reference, focus, ink_count, retained=(), shape_options=None):
    """Place the given number of layers over the retained stack from residual structure."""
    h, w = reference.shape[:2]
    factor = min(1., 120/max(w,h))
    dims = max(2, round(w*factor)), max(2, round(h*factor))
    target = resize_field(reference, dims)
    priority = resize_field(focus[..., None], dims)[..., 0]
    weight = (1+1.5*priority)*(1+.85*np.minimum(1, edge_strength(target)*4))
    weight *= 1+.48*(target[..., 3] < .025)
    rows = list(retained)
    canvas = np.empty((*target.shape[:2],4),dtype=np.float32)
    canvas[:] = ir["background"]
    for row in rows:
        patch = ink_patch(row,dims)
        if patch is not None:
            region,mask = patch
            color = np.array(row["color"],dtype=np.float32)
            canvas[region] += mask[...,None]*(color-canvas[region]*color[3])
    for _ in range(ink_count):
        residual = target-canvas
        error = (np.square(residual[..., :3]).sum(axis=2)+2.65*residual[..., 3]**2)*weight
        best, best_row = None, None
        for x, y in sites(error, target[..., 3] > .05):
            candidates = [*moment_shapes(x,y,target,residual), *stroke_shapes(x,y,target)]
            for geometry in candidates:
                options = shape_options(geometry,dims) if shape_options else (shape_row(geometry,dims),)
                for row in options:
                    result = paint_gain(row,canvas,residual,weight,dims)
                    if result is not None and (best is None or result[0]>best[0]):
                        best, best_row = result, row
        if best is None or best[0] <= 0:
            break
        _, color, area, delta = best
        rows.append({**best_row,"color":color.tolist()})
        canvas[area] += delta
    return {**ir,"splats":rows}


def removal_order(ir, reference, focus):
    """Evaluate exactly what is exposed when one layer is removed from a stack."""
    h, w = reference.shape[:2]
    scale = min(1., 128/max(w,h))
    width, height = max(2, round(w*scale)), max(2, round(h*scale))
    target = resize_field(reference, (width,height))
    priority = resize_field(focus[...,None], (width,height))[...,0]
    params = np.array([unpack_row(row,width,height) for row in ir["splats"]])
    image,tape = forward(params,ir["background"],width,height,[r.get("kind","splat") for r in ir["splats"]])
    weight = (1+2*priority)*(1+2*np.minimum(1,5*edge_strength(target)))
    error = image-target
    through = np.ones((height,width), dtype=np.float32)
    costs = []
    for i in reversed(range(len(tape))):
        if tape[i] is None:
            costs.append((0.,i))
            continue
        area,kernel,_,difference,_ = tape[i]
        alpha = kernel*params[i,10]
        delta = (alpha*through[area])[...,None]*difference
        gain = np.einsum("ij,ijk,ijk->k",weight[area],delta,delta-2*error[area])
        costs.append((float(gain[:3].sum()+2.5*gain[3]),i))
        through[area] *= 1-alpha
    return [i for _,i in sorted(costs)]


def without(ir, indices):
    dropped = set(indices)
    return {**ir, "splats":[row for i,row in enumerate(ir["splats"]) if i not in dropped]}


def acceptable(candidate, baseline, materials, base_materials, support):
    more_solid = (materials["holes_below_90pct"]+.008 < base_materials["holes_below_90pct"]
                  and materials["flat_color_error"] <= base_materials["flat_color_error"])
    color_allowance = .008 if more_solid else .00025+.015*baseline["color_rmse"]
    if (candidate["score"] > baseline["score"]+1e-8 or
        candidate["edge_error"] > baseline["edge_error"]+.0007 or
        candidate["color_rmse"] > baseline["color_rmse"]+color_allowance or
        candidate.get("interior_error",0) > baseline.get("interior_error",0)+.0018 or
        candidate["contour_f1"]+.006 < baseline["contour_f1"] or
        candidate["inner_line_recall"]+.009 < baseline["inner_line_recall"] or
        candidate["thin_coverage"]+.01 < baseline["thin_coverage"] or
        candidate["gap_fill"] > baseline["gap_fill"]+.008 or
        candidate["alpha_spill"] > baseline["alpha_spill"]+.001):
        return False
    tolerance = (("opaque_shortfall","opaque_pixels",.0012),("holes_below_90pct","opaque_pixels",.0018),
                 ("flat_roughness","flat_pixels",.001),("flat_color_error","flat_pixels",.002),
                 ("translucent_alpha_error","translucent_pixels",.002))
    return all((materials[name]-base_materials[name])*min(1.,support[group]/32) <= slack
               for name,group,slack in tolerance)


def refine_low_count(ir, target, focus, display_width, preserve_inner, measure, original_image):
    """Compare topology changes, then reduce the count only while keeping the artwork."""
    from material_fidelity import EdgeCheck, MaterialCheck
    from ramp_refine import encode

    h,w = target.shape[:2]
    check = MaterialCheck(target)
    edges = EdgeCheck(target,display_width)
    support=check.support()
    def measured(image):
        rgba = np.asarray(encode(image), dtype=np.float32)/255
        rgba[..., :3] *= rgba[..., 3:]
        return {**measure(rgba),**edges.measure(rgba)}, check.measure(rgba)

    base, base_material = measured(original_image)
    best = (ir,original_image,base,base_material,"previous",0)
    def consider(method, iteration, candidate, *, compact=False):
        nonlocal best
        pixels = render(candidate,w,h)
        scores, materials = measured(pixels)
        if not acceptable(scores,base,materials,base_material,support):
            return
        if compact:
            # Budget savings have to be competitive with the best new fit as
            # well as the previous tool. Compare against the unpruned winner.
            limit = dict(unpruned[2])
            limit["score"] += min(.004,.012*limit["score"])
            if not acceptable(scores,limit,materials,unpruned[3],support):
                return
        n, previous_count = len(candidate["splats"]),len(best[0]["splats"])
        if (compact and n<previous_count) or (n==previous_count and scores["score"]<best[2]["score"]):
            best = (candidate,pixels,scores,materials,method,iteration)

    def optimize(method,start,steps,compact=False):
        for step,candidate in train_stack(start,target,focus,display_width,preserve_inner,steps):
            consider(method,step,candidate,compact=compact)

    count = len(ir["splats"])
    optimize("joint_stack", ir, 110)
    if count >= 4:
        order = removal_order(best[0],target,focus)
        recycled = max(1, round(.24*count))
        retained = without(best[0],order[:recycled])["splats"]
        refit = paint_structure(ir,target,focus,recycled,retained)
        if len(refit["splats"])==count:
            optimize("replaced_structure",refit,108)
        if count <= 32:
            full = paint_structure(ir,target,focus,count)
            if len(full["splats"])==count:
                optimize("rebuilt_structure",full,138)
    unpruned = best
    if count >= 3:
        order = removal_order(unpruned[0],target,focus)
        for drop in sorted({max(1,round(.17*count)),max(1,round(.075*count)),1},reverse=True):
            reduced = without(unpruned[0],order[:drop])
            consider("compressed",0,reduced,compact=True)
            optimize("compressed",reduced,72,compact=True)
            if len(best[0]["splats"]) < count:
                break
    final,pixels,scores,materials,method,iteration = best
    report = {"applied":method!="previous", "method":method, "iterations":iteration,
              "before_splats":count, "after_splats":len(final["splats"]), "before":base,
              "after":scores, "regions":check.support(), "material_before":base_material,
              "material_after":materials, "unpruned_method":unpruned[4]}
    return final,pixels,report
