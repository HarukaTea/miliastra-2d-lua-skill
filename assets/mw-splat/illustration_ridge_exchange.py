# SPDX-License-Identifier: MPL-2.0
"""Find coherent thin features in colour and luminance for a fixed-size drawing."""
import math
import numpy as np
from PIL import Image, ImageFilter
from illustration_fit import (best_insert, reference, refine, remove_costs,
                              visible, weights)
from illustration_focus import focal_weight
from illustration_strokes import chains, segments, skeleton
from low_count import unpack_row


def ridge_bank(target, donor, work):
    h, w = target.shape[:2]
    rgb = target[..., :3] + .5*(1 - target[..., 3:])
    blurred = Image.fromarray(np.uint8(np.clip(rgb, 0, 1)*255+.5)).filter(ImageFilter.GaussianBlur(.85))
    r, g, b = (np.asarray(blurred, np.float32)/255).transpose(2, 0, 1)
    radius = max(2, round(min(h, w)*.011))
    ridge = np.zeros((h, w), np.float32)
    bank = []
    for values in (.26*r+.53*g+.21*b, r-b, g-.5*(r+b)):
        pad = np.pad(values, radius, mode="edge")
        high = np.zeros_like(values)
        low = np.zeros_like(values)
        for dy, dx in ((radius, 0), (0, radius), (radius, radius), (radius, -radius)):
            a = pad[radius+dy:radius+dy+h,radius+dx:radius+dx+w]-values
            bside = pad[radius-dy:radius-dy+h,radius-dx:radius-dx+w]-values
            high = np.maximum(high, np.minimum(a, bside))
            low = np.maximum(low, np.minimum(-a, -bside))
        for response in (high, low):
            mask = (response > .026) & (target[..., 3] > .95)
            for path in chains(skeleton(mask)):
                if len(path) < max(8, min(h,w)*.03):
                    continue
                yy, xx = path.astype(int).T[::-1]
                for start, end in segments(path, .85):
                    points = path[start:end+1]
                    dx, dy = points[-1]-points[0]
                    length = math.hypot(dx,dy)
                    if length < 3:
                        continue
                    y, x = yy[start:end+1], xx[start:end+1]
                    strength = np.clip(response[y, x]*12, 0, 1)
                    np.maximum.at(ridge, (y, x), strength)
                    cx, cy = (points[0]+points[-1])*.5
                    for width in (.70, 1.40):
                        bank.append([1,cx,cy,.55*length,width,-math.atan2(dy,dx),.6])
    from illustration_fit import KINDS
    for row in donor["splats"]:
        x,y,lx,ly,angle,fx,fy,*_ = unpack_row(row,w,h)
        bank.append([KINDS.index(row.get("kind","splat")),x,y,np.exp(lx),np.exp(ly),
                     angle,math.exp(.5*(fx+fy))])
    path = work/"residual-ridges.txt"
    np.savetxt(path, np.asarray(bank).reshape(-1,7), fmt="%d %.5f %.5f %.4f %.4f %.6f %.4f")
    expanded = Image.fromarray(np.uint8(255*ridge)).filter(ImageFilter.MaxFilter(3))
    field = np.asarray(expanded.filter(ImageFilter.GaussianBlur(1.1)),np.float32)/255
    return path, field


def fill_ridges(model, donor, source, pair, cap, work):
    from illustration_hybrid import protected
    side = 305
    target = reference(source,side)
    dims = target.shape[1::-1]
    bank, ridge = ridge_bank(target,donor,work)
    if not ridge.any():
        return model
    priority = weights(target)*focal_weight(target,pair)*(1+3.8*ridge)
    expanded = model
    spare = min(28,max(3,round(cap*.16)))
    for j in range(spare):
        n = len(expanded["splats"])
        proposal = best_insert(expanded,target,priority,[n, round(n*(.55+.22*(j%2)))],
                               work, 9473+271*j, 920, bank)
        if proposal is expanded:
            break
        # Track the added ink through subsequent optimisation and pruning.
        original_rows = {id(row) for row in expanded["splats"]}
        for row in proposal["splats"]:
            if id(row) not in original_rows:
                row["ridge_search"] = True
        expanded = proposal
    fixed = [i for i,row in enumerate(expanded["splats"]) if protected(row)]
    expanded = refine(expanded,source,side,170,work,priority=priority,rate=.85,edge=.55,
                      aa=1.40,frozen_rows=fixed,clean_weight=.25)
    rows = list(expanded["splats"])
    scale = np.array([1.,1.,1.,1.75],np.float32)
    # Only the fit inside this function is overcomplete. Charge every retained control.
    while len(rows)>cap:
        frame, changes = visible({**expanded, "splats":rows},dims)
        costs = remove_costs(target*scale,priority,frame*scale,
                             [None if v is None else (v[0],v[1]*scale) for v in changes])
        free = [i for i,row in enumerate(rows) if not protected(row)]
        if not free:
            return model
        del rows[min(free,key=costs.__getitem__)]
    reduced = {**expanded, "splats":rows}
    return refine(reduced,source,side,310,work,priority=priority,rate=.88,aa=1.3,edge=.53,
                  frozen_rows=[i for i,row in enumerate(rows) if protected(row)],clean_weight=.27)
