# SPDX-License-Identifier: MPL-2.0
"""Rebuild connected portrait materials and settle their final visible composite."""

import math
import numpy as np
from PIL import Image, ImageFilter
from illustration_fit import reference, visible, refine, weights, remove_costs
from illustration_detail import convex_hull, painted
from illustration_eye_aperture import moments
from illustration_union import optimize, coverage, fitted_union
from illustration_ears import ear_regions
from illustration_connected_strokes import join_marks
from illustration_seams import seam_stats
from low_count import shape_row
from native_layers import compose, quantize, precise_patch
from flat_seed import components


def materials(target, pair):
    h, w = target.shape[:2]
    yy, xx = np.mgrid[:h, :w] + 0.5
    a, b = np.array([q[:2] for q in pair]) * [w, h]
    delta = b - a
    span = np.linalg.norm(delta)
    cx, cy = (a + b) * 0.5
    if span < 25:
        return
    r, g, blue = target[..., :3].transpose(2, 0, 1)
    lum = target[..., :3] @ np.array([0.27, 0.54, 0.19])
    radius = max(2, round(0.026 * span))
    stripe = abs(xx[0] - cx) < 0.082 * span
    signal = np.median(lum[:, stripe], axis=1)
    sc = np.roll(signal, radius) - np.roll(signal, -radius)
    valid = (
        (np.arange(h) > cy + 0.48 * span)
        & (np.arange(h) < min(h - radius, cy + 1.29 * span))
        & (signal > 0.43)
    )
    if not valid.any():
        return
    peak = int(np.argmax(np.where(valid, sc, -1)))
    if sc[peak] < 0.13 or peak + 0.13 * span >= h:
        return
    scope = (abs(xx - cx) < span * 0.97) & (yy > peak - 0.49 * span) & (yy < peak + 1.02 * span)
    sample = (
        scope
        & (abs(xx - cx) < span * 0.09)
        & (yy > peak + span * 0.045)
        & (yy < peak + span * 0.13)
    )
    if sample.sum() < 4:
        return None
    tone = np.median(target[sample, :3], axis=0)
    dr, dg, db = tone
    if dr < 0.42 or dr - db < 0.055:
        return
    warm = (
        scope
        & (r > max(0.35, dr - 0.26))
        & (r - g > max(0.037, 0.37 * (dr - dg)))
        & (g - blue < 0.16)
        & (blue - g < 0.125)
        & (r < min(0.988, dr + 0.26))
    )
    neck = np.zeros_like(warm)
    for ys, xs in components(warm, max(14, int(span**2 * 0.033))):
        if sample[ys, xs].sum() > sample.sum() * 0.45:
            neck[ys, xs] = 1
            break
    if neck.sum() < span**2 * 0.11:
        return
    ny, nx = np.nonzero(neck)
    lb, rb = np.quantile(nx, [0.018, 0.985])
    if rb - lb > 1.1 * span:
        return
    scope &= (xx > lb - 0.47 * span) & (xx < rb + 0.47 * span)
    face = scope & (r > 0.88) & (g > 0.75) & (blue > 0.68) & (yy < peak + 0.06 * span)
    dark = scope & (lum < min(0.41, tone.mean() - 0.22))
    collar = scope & (blue > r + 0.012) & (lum > 0.28)
    return scope, neck, face, dark, collar, peak, span


def boundary_bank(mask, rgb):
    # Cross-sections supply native rectangles, tapers and curved alternatives.
    # Fit the union to the measured silhouette, retaining overlaps as underpaint.
    yy, xx = np.nonzero(mask)
    h, w = mask.shape
    if len(xx) < 20 or min(np.ptp(xx), np.ptp(yy)) < 3:
        return []
    ink = np.median(rgb[mask], axis=0)
    l = max(0, xx.min() - 5)
    r = min(w, xx.max() + 6)
    t = max(0, yy.min() - 5)
    b = min(h, yy.max() + 6)
    a = mask[t:b, l:r]
    hh, ww = a.shape
    dims = (w, h)
    xmin, xmax = np.quantile(xx, [0.02, 0.98])
    left, right = int(xmin + 1), int(xmax)
    top = np.array(
        [np.nonzero(mask[:, i])[0].min() if mask[:, i].any() else h for i in range(left, right)]
    )
    low = np.array(
        [np.nonzero(mask[:, i])[0].max() if mask[:, i].any() else 0 for i in range(left, right)]
    )
    if top.size < 3:
        return []
    hi = np.quantile(top, 0.9)
    lo = np.quantile(low, 0.79)
    cx = (xmin + xmax) * 0.5
    hw = (xmax - xmin) * 0.5

    def box(kind, x, y, rx, ry, rot=0):
        return [kind, [x - l, y - t, max(1.0, rx), max(1.0, ry), rot]]

    def wedge(tip, base, half):
        v = tip - base
        ctr = (tip + base) / 2
        return box("triangle", *ctr, half, np.linalg.norm(v) / 2, math.atan2(-v[0], -v[1]))

    center = box("rectangle", cx, (hi + lo) / 2, hw * 0.92, abs(lo - hi) * 0.53)
    pieces = [center]
    for sign in (-1, 1):
        part = (xx < cx) if sign < 0 else (xx >= cx)
        upper = part & (yy < hi + 1)
        if upper.sum() < 6:
            continue
        ay, ax = yy[upper], xx[upper]
        tip = np.array([np.median(ax[ay < np.quantile(ay, 0.13) + 1]) + 0.5, np.quantile(ay, 0.05)])
        xs = ax[ay > np.quantile(ay, 0.83) - 1]
        base = np.array([np.median(xs) + 0.5, hi + 1.0])
        pieces.append(wedge(tip, base, max(2.0, np.ptp(xs) * 0.58)))
    seeds = [pieces]
    # Overlapping ellipses and trapezoidal regions also occur at the collar.
    for split in ("horizontal", "vertical"):
        axis = xx if split == "horizontal" else yy
        parts = []
        for x0, x1 in zip(np.quantile(axis, [0, 0.31, 0.65]), np.quantile(axis, [0.35, 0.70, 1.0])):
            sub = (axis >= x0) & (axis <= x1)
            sm = np.zeros_like(mask)
            sm[yy[sub], xx[sub]] = 1
            if sm.sum() < 6:
                continue
            row = moments(sm, ink)
            px, py = row["pos"]
            ex, ey = row["size"]
            parts.append(box("ellipse", px * w, (1 - py) * h, ex * w / 2, ey * h / 2, row["rot"]))
        if len(parts) > 1:
            seeds.append(parts)
    best = None
    for group in seeds:
        kinds, parameters = zip(*group)
        fit = optimize(kinds, parameters, a.astype(float), (0, 0, ww, hh), steps=40)
        cover = np.zeros_like(mask, dtype=float)
        rows = []
        for k, (px, py, ex, ey, rot) in zip(kinds, fit):
            row = painted(k, (px + l, py + t), ex, ey, rot, dims, ink)
            rows.append(row)
            patch = precise_patch(row, dims)
            if patch:
                reg, amt = patch
                cover[reg] += amt * (1 - cover[reg])
        cost = np.sum(abs(cover - mask))
        if best is None or cost < best[0]:
            best = cost, rows
    return best[1]


def measured_regions(target, found):
    scope, neck, face, dark, collar, peak, span = found
    h, w = scope.shape
    y, x = np.mgrid[:h, :w]
    rgb = target[..., :3]
    gy, gx = np.nonzero(neck)
    middle = np.median(gx)
    # Extend the back hair only through its measured blue-black pigment. Stop
    # at brown hair in front and draw behind the blush and eyes.
    red, g, b = rgb.transpose(2, 0, 1)
    back = dark & (b > red * 0.985) & (y > peak - span * 0.51)

    def side_islands(mask, minsize):
        groups = []
        for side in (x < middle, x >= middle):
            items = list(components(mask & side, minsize))
            if not items:
                continue
            yy, xx = max(items, key=lambda z: len(z[0]))
            m = np.zeros_like(mask)
            m[yy, xx] = 1
            groups.append(m)
        return groups

    neckpaint = boundary_bank(neck, rgb)
    dark_regions = side_islands(back, 25)
    collars = side_islands(collar, 25)
    return neckpaint, [(m, coherent(m, rgb, 2)) for m in dark_regions + collars]


def wedge(rows, cols, dims, ink):
    xy = np.column_stack((cols + 0.5, rows + 0.5))
    poly = convex_hull(xy.tolist())

    def area(j):
        a, b, c = poly[j - 1], poly[j], poly[(j + 1) % len(poly)]
        return abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))

    while len(poly) > 3:
        poly = np.delete(poly, min(range(len(poly)), key=area), axis=0)
    if len(poly) < 3:
        return None
    best = None
    for j in range(3):
        tip = poly[j]
        p = poly[(j + 1) % 3]
        q = poly[(j + 2) % 3]
        foot = (p + q) / 2
        v = tip - foot
        leng = np.linalg.norm(v)
        if leng < 1:
            continue
        unit = v / leng
        half = abs(np.dot(q - p, [-unit[1], unit[0]])) * 0.5
        err = abs((q - p) @ unit)
        row = painted(
            "triangle",
            (tip + foot) / 2,
            max(0.48, half + 0.45),
            leng * 0.5 + 0.35,
            math.atan2(-unit[0], -unit[1]),
            dims,
            ink,
        )
        if best is None or err < best[0]:
            best = err, row
    return best[1] if best else None


def coherent(mask, rgb, budget=2):
    h, w = mask.shape
    yy, xx = np.nonzero(mask)
    if len(xx) < 16:
        return []
    l, t = max(0, xx.min() - 10), max(0, yy.min() - 10)
    r, b = min(w, xx.max() + 11), min(h, yy.max() + 11)
    m = mask[t:b, l:r]
    dims = (r - l, b - t)
    y, x = np.nonzero(m)
    ink = np.median(rgb[yy, xx], axis=0)
    seeds = []
    cloud = np.column_stack((x, y)).astype(float)
    cloud -= cloud.mean(0)
    _, axis = np.linalg.eigh(cloud.T @ cloud)
    along = cloud @ axis[:, -1]
    for split in (1, budget):
        for ordering in (along, y):
            parts = []
            for ix in np.array_split(np.argsort(ordering), split):
                if len(ix) < 4:
                    continue
                cm = np.zeros_like(m)
                cm[y[ix], x[ix]] = 1
                ellipse = moments(cm, ink)
                tri = wedge(y[ix], x[ix], dims, ink)
                parts.append([ellipse, tri or ellipse])
            if not parts:
                continue
            for combo in range(1 << len(parts)):
                initial = [o[(combo >> i) & 1] for i, o in enumerate(parts)]
                fitted = fitted_union(initial, m.astype(float), 0, 0, dims, steps=25)
                alpha = np.zeros(m.shape, np.float32)
                for q in fitted:
                    patch = precise_patch(q, dims)
                    if patch:
                        reg, k = patch
                        alpha[reg] += (1 - alpha[reg]) * k
                error = np.sum(abs(alpha - m)) + 0.017 * m.sum() * len(fitted)
                seeds.append((error, fitted))
    if not seeds:
        return []
    out = []
    for q in min(seeds, key=lambda z: z[0])[1]:
        px, py = q["pos"]
        sx, sy = q["size"]
        out.append(
            {
                **q,
                "pos": [(px * dims[0] + l) / w, 1 - ((1 - py) * dims[1] + t) / h],
                "size": [sx * dims[0] / w, sy * dims[1] / h],
            }
        )
    return out


def tangent_lobe(mask, ink, dims, left, top):
    """One smooth, pointed silhouette made from an ellipse and its two tangents."""
    h, w = mask.shape
    y, x = np.nonzero(mask)
    points = np.column_stack((x + 0.5, y + 0.5))
    if len(x) < 10 or min(np.ptp(x), np.ptp(y)) < 2:
        return []
    center = points.mean(0)
    d = points - center
    eig, vec = np.linalg.eigh(d.T @ d / len(x))
    axial = vec[:, -1]
    extent = np.sqrt(eig[-1]) * 2
    cross = max(0.7, np.sqrt(eig[0]) * 2)
    yy, xx = (np.mgrid[:h, :w].astype(float) + 0.5).reshape(2, -1)
    want = mask.ravel()

    def shapes(params):
        cx, cy, a, b, extra, angle = params
        unit = np.array([math.cos(angle), math.sin(angle)])
        distance = a + extra
        base = a * a / distance
        tangent = b * math.sqrt(max(0, 1 - (a / distance) ** 2))
        tc = np.array([cx, cy]) + unit * ((distance + base) * 0.5)
        ellipse = (cx, cy, a, b, -angle)
        tri = (
            *tc,
            max(0.24, tangent),
            max(0.24, (distance - base) * 0.5),
            math.atan2(-unit[0], -unit[1]),
        )
        return ellipse, tri

    def error(z):
        ellipse, tri = shapes(z)
        s = coverage(ellipse, "ellipse", xx, yy)
        k = coverage(tri, "triangle", xx, yy)
        residual = want - (s + k * (1 - s))
        return np.sum(residual**2)

    best = None
    for sign in (-1, 1):
        unit = axial * sign
        if unit[1] > 0:
            continue
        angle = math.atan2(unit[1], unit[0])
        mid = center - unit * extent * 0.30
        z = np.array([*mid, extent * 0.74, cross, extent * 0.97, angle])
        score = error(z)
        for scale in (1.0, 0.45, 0.18, 0.07):
            steps = scale * np.array(
                [extent * 0.20, extent * 0.20, extent * 0.22, cross * 0.22, extent * 0.28, 0.19]
            )
            for _ in range(12):
                improved = False
                for j, step in enumerate(steps):
                    pick = z
                    for s in (-1, 1):
                        trial = z.copy()
                        trial[j] += s * step
                        if min(trial[2:5]) < 0.5:
                            continue
                        value = error(trial)
                        if value < score - 0.0001:
                            score = value
                            pick = trial
                            improved = True
                    z = pick
                if not improved:
                    break
        if best is None or score < best[0]:
            best = score, z
    ellipse, tri = shapes(best[1])
    return [
        painted(kind, (cx + left, cy + top), a, b, ang, dims, ink)
        for kind, (cx, cy, a, b, ang) in zip(("ellipse", "triangle"), (ellipse, tri))
    ]


def ear_layers(target, pair):
    h, w = target.shape[:2]
    rgb = target[..., :3]
    out = []
    for side, (l, t, r, b), srcmask in ear_regions(target, pair):
        base = np.zeros((h, w), bool)
        area = rgb[t:b, l:r]
        red, g, blue = area.transpose(2, 0, 1)
        grow = np.asarray(Image.fromarray(srcmask).filter(ImageFilter.MaxFilter(33)), bool)
        warm = (
            (red - g > 0.254 * red + 0.004)
            & (red - blue > 0.21 * red)
            & (red > 0.29)
            & (red < 0.935)
            & (g < 0.82)
        )
        ext = srcmask.copy()
        for yy, xx in components(warm & grow, 4):
            if srcmask[yy, xx].any():
                ext[yy, xx] = True
        # Keep the broad visible lobe. Isolated reddish strands outside the lobe belong to the hair.
        for iy in range(len(ext)):
            cols = np.flatnonzero(ext[iy])
            ext[iy] = False
            if not len(cols):
                continue
            runs = np.split(cols, np.flatnonzero(np.diff(cols) > 2) + 1)
            run = max(runs, key=len)
            ext[iy, run[0] : run[-1] + 1] = True
        base[t:b, l:r] = ext
        col = np.quantile(rgb[base], 0.64, axis=0)
        parts = tangent_lobe(ext, col, (w, h), l, t)
        if not parts:
            continue
        group = f"ear-surface-{side}"
        out.extend(
            {**q, "color": [*col, 1.0], "ink_group": group, "region_fit": "ear surface"}
            for q in parts
        )
        lower = base & (rgb.mean(2) < np.quantile(rgb[base].mean(1), 0.48))
        if lower.sum() > 8:
            ink = np.maximum(col - 0.19, np.median(rgb[lower], axis=0))
            m = moments(lower, ink)
            ax, ay = m["pos"]
            rx, ry = np.array(m["size"]) * [w / 2, h / 2]
            soft = shape_row((ax * w, (1 - ay) * h, rx * 1.25, ry * 1.19, m["rot"], 0.98), (w, h))
            out.append({**soft, "color": [*ink * 0.85, 0.85], "region_fit": "ear tint"})
    return out


def drape(mask, neck, rgb, side, span):
    h, w = mask.shape
    y, x = np.nonzero(mask)
    margin = max(8, round(span * 0.38))
    l = max(0, x.min() - margin)
    r = min(w, x.max() + margin + 1)
    t = max(0, y.min() - round(0.20 * span))
    b = min(h, y.max() + round(0.16 * span) + 1)
    box = np.s_[t:b, l:r]
    m = mask[box]
    hidden = neck[box].copy()
    if m.sum() < 12:
        return [], []
    # Ignore narrow bright internal hairs connected to the shoulder. Measure
    # the silhouette from cross-sections of the connected garment instead.
    rad = max(1, round(span * 0.013))
    kernel = rad * 2 + 1
    open_mask = np.asarray(
        Image.fromarray(m)
        .filter(ImageFilter.MinFilter(kernel))
        .filter(ImageFilter.MaxFilter(kernel)),
        bool,
    )
    # At the canvas boundary no exterior samples exist: the cloth continues off-screen.
    m = m & (
        open_mask | np.asarray(Image.fromarray(open_mask).filter(ImageFilter.MaxFilter(3)), bool)
    )
    if m.sum() < 12:
        return [], []
    hh, ww = m.shape
    dims = (ww, hh)
    ys, xs = np.nonzero(m)
    nx = np.nonzero(hidden)[1]
    if len(nx) == 0:
        return [], []
    extent = round(span * 0.41)
    virtual = m.copy()
    for j in np.unique(ys):
        cols = np.flatnonzero(m[j])
        lo, hi = cols[0], cols[-1]
        if side == 0:
            virtual[j, lo : min(ww, hi + extent)] = True
        else:
            virtual[j, max(0, lo - extent) : hi + 1] = True
    virtual &= m | hidden
    weight = np.where(hidden, 0.001, 1.0).astype(float)
    # Never count a future occluder lying outside this cropped score window.
    # Restrict extrapolation to the bottom canvas edge and the measured neck.
    weight[~hidden & ~m] = 1.55
    ink = np.quantile(rgb[box][m], 0.44, axis=0)

    def seed(cm, kind):
        ys, xs = np.nonzero(cm)
        q = moments(cm, ink)
        if kind == "triangle":
            tri = wedge(ys, xs, dims, ink)
            if tri:
                q = tri
        px, py = q["pos"]
        a, c = np.array(q["size"]) * np.array(dims) / 2
        return [px * ww, (1 - py) * hh, a, c, q["rot"]]

    yy, xx = np.mgrid[:hh, :ww] + 0.5

    def score(rows):
        combined = np.ones(m.shape)
        for k, p in rows:
            combined *= 1 - coverage(p, k, xx, yy)
        return np.sum(weight * (m - 1 + combined) ** 2)

    best = None
    for k in ("ellipse", "triangle", "rectangle"):
        pars = optimize([k], [seed(virtual, k)], m, (0, 0, ww, hh), steps=45, weights=weight)
        rows = list(zip([k], pars))
        loss = score(rows)
        if best is None or loss < best[0]:
            best = (loss, rows)
    if best[0] > 0.029 * m.sum():
        for order in (xx, yy):
            sep = np.quantile(order[virtual], 0.52)
            pad = max(2.0, np.ptp(order[virtual]) * 0.17)
            low = virtual & (order <= sep + pad)
            high = virtual & (order >= sep - pad)
            if min(low.sum(), high.sum()) < 6:
                continue
            for k1, k2 in (
                ("ellipse", "ellipse"),
                ("ellipse", "triangle"),
                ("ellipse", "rectangle"),
                ("triangle", "ellipse"),
                ("rectangle", "ellipse"),
            ):
                kinds = [k1, k2]
                pars = optimize(
                    kinds,
                    [seed(low, k1), seed(high, k2)],
                    m,
                    (0, 0, ww, hh),
                    steps=43,
                    weights=weight,
                )
                rows = list(zip(kinds, pars))
                loss = score(rows) + 0.016 * m.sum()
                if loss < best[0]:
                    best = loss, rows
    base = []
    cov = np.ones(m.shape)
    for k, p in best[1]:
        cx, cy, a, c, ang = p
        base.append(painted(k, (cx + l, cy + t), a, c, ang, (w, h), ink))
        cov *= 1 - coverage(p, k, xx, yy)
    cov = 1 - cov
    lum = rgb[box].mean(2)
    # Add the light shirt and the dark inner fold behind the neck, respecting
    # the visible outer edge instead of fitting the remaining sliver in isolation.
    extra = []
    for bright in (True, False):
        cut = np.quantile(lum[m], 0.76 if bright else 0.12)
        zone = m & (lum > cut if bright else lum < cut)
        if bright:
            zone &= rgb[box].min(2) > 0.69
        else:
            zone &= (lum < np.median(lum[m]) - 0.095) & (rgb[box][..., 2] > rgb[box][..., 0] + 0.01)
        if zone.sum() < max(6, m.sum() * (0.04 if bright else 0.02)):
            continue
        tone = np.quantile(rgb[box][zone], 0.72 if bright else 0.30, axis=0)
        if abs(tone - ink).mean() < 0.075:
            continue
        cy, cx = np.nonzero(zone)
        seeded = zone.copy()
        for j in np.unique(cy):
            col = np.flatnonzero(zone[j])
            if side == 0:
                seeded[j, col[0] : min(ww, col[-1] + extent)] = True
            else:
                seeded[j, max(0, col[0] - extent) : col[-1] + 1] = True
        seeded &= zone | hidden
        target = (
            np.clip(
                ((rgb[box] - ink) * (tone - ink)).sum(2)
                / np.maximum(0.001, np.sum((tone - ink) ** 2)),
                0,
                1,
            )
            * m
        )
        candidate = None
        for geo in ("ellipse", "rectangle"):
            p = optimize(
                [geo], [seed(seeded, geo)], target, (0, 0, ww, hh), steps=30, weights=weight
            )[0]
            cx, cy, ex, ey, angle = p
            options = []
            if bright:
                options.append(painted(geo, (cx + l, cy + t), ex, ey, angle, (w, h), tone))
            for softness, mag in ((0.28, 1.12), (0.60, 1.26), (0.96, 1.50)):
                brush = shape_row((cx + l, cy + t, ex * mag, ey * mag, angle, softness), (w, h))
                options.append({**brush, "color": [*tone, 1.0]})
            for row in options:
                patch = precise_patch(row, (w, h))
                if not patch:
                    continue
                reg, k = patch
                alpha = np.zeros((h, w), np.float32)
                alpha[reg] = k
                a = alpha[box]
                penalty = np.sum((alpha[~neck & ~mask]) ** 2) * 1.40
                loss = np.sum((a - target) ** 2 * weight) + penalty
                if candidate is None or loss < candidate[0]:
                    candidate = loss, row
        if candidate and candidate[0] < 0.84 * np.sum(target**2 * weight):
            extra.append(candidate[1])
    return base, extra


def garment_regions(target, found):
    scope, neck, face, dark, collar, peak, span = found
    h, w = neck.shape
    rgb = target[..., :3]
    r, g, b = rgb.transpose(2, 0, 1)
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    y, x = np.mgrid[:h, :w]
    gy, gx = np.nonzero(neck)
    xm = np.median(gx)
    pale = (r > 0.72) & (g > 0.65) & (b > 0.65) & (r - g < 0.079) & (r - b < 0.081)
    fabric = (
        (collar | pale | ((b - r > 0.025) & (lum > 0.215)))
        & scope
        & (y > peak + 0.16 * span)
        & ~neck
    )
    parts = []
    for side in (x < xm, x >= xm):
        options = []
        for yy, xx in components(fabric & side, max(10, round(0.008 * span**2))):
            overlap = np.count_nonzero(collar[yy, xx])
            if overlap < 6:
                continue
            options.append((overlap, yy, xx))
        if not options:
            return []
        _, yy, xx = max(options, key=lambda q: q[0])
        mat = np.zeros_like(neck)
        mat[yy, xx] = True
        # Restrict the virtual extension to the side of the neck next to this
        # garment; a silhouette on the other shoulder may never use it as cover.
        parts.append(mat)
    return parts


def fill_gaps(mask, rows, limit):
    if not rows:
        return rows
    h, w = mask.shape
    yy, xx = np.nonzero(mask)
    l = max(0, xx.min() - 7)
    r = min(w, xx.max() + 8)
    t = max(0, yy.min() - 7)
    b = min(h, yy.max() + 8)
    dims = (r - l, b - t)
    want = mask[t:b, l:r]

    def coverage(rr):
        m = np.zeros(mask.shape, np.float32)
        for row in rr:
            patch = precise_patch(row, (w, h))
            if patch:
                a, k = patch
                m[a] += k * (1 - m[a])
        return m[t:b, l:r]

    rgb = rows[0]["color"][:3]
    while len(rows) < limit:
        covered = coverage(rows)
        remain = 1.0 - covered
        loss = np.where(want, 1.33 * (1 - covered) ** 2, covered**2).sum()
        if loss < 0.022 * want.sum():
            break
        missing = want & (covered < 0.50)
        pieces = sorted(components(missing, 5), key=lambda a: -len(a[0]))
        if not pieces:
            break
        best = None
        for y, x in pieces[:2]:
            piece = np.zeros(want.shape, bool)
            piece[y, x] = True
            dot = moments(piece, rgb)
            tris = wedge(y, x, dims, rgb)
            for seed in (dot, {**dot, "kind": "rectangle"}, tris):
                if seed is None:
                    continue
                sx, sy = seed["pos"]
                ex, ey = np.array(seed["size"]) * np.array(dims) / 2
                pars = [sx * dims[0], (1 - sy) * dims[1], ex, ey, seed["rot"]]
                wt = remain**2 * np.where(want, 1.33, 1.0)
                geo = optimize([seed["kind"]], [pars], want, (0, 0, *dims), steps=31, weights=wt)[0]
                ax, ay, ex, ey, ang = geo
                q = painted(seed["kind"], (ax + l, ay + t), ex, ey, ang, (w, h), rgb)
                v = coverage([*rows, q])
                val = np.where(want, 1.33 * (1 - v) ** 2, v**2).sum()
                if best is None or val < best[0]:
                    best = val, q
        if best is None or best[0] > loss - 0.0038 * want.sum():
            break
        rows = rows + [best[1]]
    return rows


def structured(m, src, pair, work):
    t = reference(src, 350)
    h, w = t.shape[:2]
    dims = (w, h)
    rgb = t[..., :3]
    found = materials(t, pair)
    if found is None:
        return m, {}
    scope, neck, face, dark, collar, peak, span = found
    base, neighbors = measured_regions(t, found)
    if len(neighbors) != 4 or not base:
        return m, {}
    base = fill_gaps(neck, base, 5)
    neighbors = [(mask, fill_gaps(mask, parts, 3)) for mask, parts in neighbors]
    # Seed candidate silhouettes into the complete stack; prune after evaluating
    # actual occlusion, allowing earlier coats to take on the role of an overpaint.
    garments = garment_regions(t, found)
    ears = ear_layers(reference(src, 680), pair)
    if len(garments) != 2 or len({q.get("ink_group") for q in ears if q.get("ink_group")}) != 2:
        return m, {}
    initial = [q for q in m["splats"] if not str(q.get("region_fit", "")).startswith("junction-")]
    for j, (mask, parts) in enumerate(neighbors[:2]):
        initial.extend(
            {**q, "ink_group": f"surface-{j}", "region_fit": "material surface"} for q in parts
        )
    for side, mat in enumerate(garments):
        layers, folds = drape(mat, neck, rgb, side, span)
        if not layers:
            return m, {}
        initial.extend(
            {**q, "ink_group": f"cloth-{side}", "region_fit": "cloth base"} for q in layers
        )
        initial.extend({**q, "region_fit": "cloth fold"} for q in folds)
    for mask, rows in [(neck, base)]:
        initial.extend(
            {**q, "ink_group": "surface-2", "region_fit": "material surface"} for q in rows
        )
        if mask is neck:
            lum = rgb.mean(2)
            for cutoff in (0.26, 0.78):
                sub = (
                    neck & (lum < np.quantile(lum[neck], cutoff))
                    if cutoff < 0.5
                    else neck & (lum > np.quantile(lum[neck], cutoff))
                )
                if sub.sum() < 8:
                    continue
                col = np.quantile(rgb[sub], 0.28 if cutoff < 0.5 else 0.68, axis=0)
                row = moments(sub, col)
                x, y = row["pos"]
                ex, ey = np.array(row["size"]) * np.array(dims) / 2
                brush = shape_row((x * w, (1 - y) * h, ex * 1.47, ey * 1.6, row["rot"], 0.96), dims)
                initial.append({**brush, "color": [*col, 1.0], "region_fit": "material shade"})
    initial.extend(ears)
    current = {**m, "splats": initial}
    cap = len(m["splats"])

    def locked(row):
        return row.get("region_fit") in (
            "measured eye",
            "eye aperture",
            "strand highlight",
            "connected stroke",
            "ear surface",
            "ear tint",
            "skin wash",
            "cloth base",
            "cloth fold",
        ) or bool(row.get("feature"))

    def fit(model, side, iters):
        t = reference(src, side)
        hh, ww = t.shape[:2]
        scale = Image.fromarray(scope.astype("uint8") * 255).resize((ww, hh))
        importance = (0.84 + 2.35 * np.asarray(scale) / 255) * np.sqrt(weights(t))
        for _, (l, top, r, b), mask in ear_regions(t, pair):
            importance[top:b, l:r] += 2.4
        fixed = [i for i, row in enumerate(model["splats"]) if locked(row)]
        opaque = [
            i
            for i, row in enumerate(model["splats"])
            if row.get("region_fit") in ("material surface", "ear surface")
        ]
        bounds = np.array([5, 5, 0.23, 0.23, 0.16, 2.2, 2.2, 0.21, 0.21, 0.21, 0.33])
        return refine(
            model,
            src,
            side,
            iters,
            work,
            rate=0.78,
            aa=1.55,
            edge=0.90,
            clean_weight=17.0,
            frozen_rows=fixed,
            fixed_shapes=[
                i
                for i, q in enumerate(model["splats"])
                if q.get("region_fit") in ("ear surface", "ear tint")
                or q.get("ink_group") == "surface-2"
            ],
            movement=bounds,
            priority=importance,
            opaque_rows=opaque,
        )

    def prune(model, n):
        ref = reference(src, 236)
        hh, ww = ref.shape[:2]
        wt = weights(ref)
        small = np.asarray(Image.fromarray(scope).resize((ww, hh)))
        wt *= 0.82 + 2.0 * small
        while len(model["splats"]) > n:
            rows = model["splats"]
            fr, changes = visible(model, (ww, hh))
            costs = remove_costs(ref, wt, fr, changes)
            available = []
            for i, row in enumerate(rows):
                if (
                    locked(row)
                    or row.get("ink_group") == "surface-2"
                    or (
                        row.get("ink_group")
                        and row.get("region_fit") not in ("material surface", "ear surface")
                    )
                ):
                    continue
                if row.get("region_fit") == "hair fringe":
                    continue
                if changes[i]:
                    reg, d = changes[i]
                    effect = abs(d[..., :3]).sum(2)
                    costs[i] += 0.10 * effect.sum() + 0.14 * np.sum(effect * ~small[reg])
                available.append((costs[i], i))
            if not available:
                return m
            _, j = min(available)
            model = {**model, "splats": rows[:j] + rows[j + 1 :]}
        return model

    for n in [cap + 8, cap + 3, cap]:
        current = fit(current, 252, 170)
        current = prune(current, n)
    current = fit(current, 338, 280)
    return quantize(current), {
        "candidate_controls": len(initial),
        "final_controls": len(current["splats"]),
    }


def finish_visible_surface(model, source, pair, work):
    if (
        len(pair) != 2
        or len(model["splats"]) < 95
        or source.getchannel("A").getextrema() != (255, 255)
    ):
        return model, {}
    linked, ink = join_marks(model, source, pair)
    candidate, report = structured(linked, source, pair, work)
    if not report:
        return linked, ink
    target = reference(source, 420)
    h, w = target.shape[:2]
    original = compose(linked, w, h)
    final = compose(candidate, w, h)
    mae0 = np.mean(abs(target[..., :3] - original[..., :3]))
    mae1 = np.mean(abs(target[..., :3] - final[..., :3]))
    before = seam_stats(target, original)
    after = seam_stats(target, final)
    if (
        len(candidate["splats"]) != len(model["splats"])
        or mae1 > mae0
        or after["new_jumps"] > before["new_jumps"]
        or after["supported_edges"] < 0.95 * before["supported_edges"]
    ):
        return linked, ink
    report.update(ink, quiet_jumps_before=before["new_jumps"], quiet_jumps_after=after["new_jumps"])
    return candidate, report
