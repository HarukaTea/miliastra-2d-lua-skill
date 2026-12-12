# SPDX-License-Identifier: MPL-2.0
"""Approximate two flat paints as overlapping native ellipses with source-derived stroke seeds."""

import numpy as np
from curve_caps import dominant_colors, ellipse_geometry, ellipse_k
from flat_seed import components
from ink_curve import seeds_for, component_options
from ink_marks import grow
from native_layers import solid_row, quantize


def planes(target):
    a = target[..., 3]
    solid = a > 0.94
    rgb = target[..., :3] / np.maximum(a[..., None], 1e-6)
    colors = dominant_colors(rgb, solid)
    if len(colors) < 2:
        return
    field, ink = colors[:2]
    delta = field - ink
    sq = delta @ delta
    if sq < 0.18:
        return
    frac = np.clip(np.sum((field - rgb) * delta, axis=2) / sq, 0, 1)
    err = np.max(abs(rgb - (field - frac[..., None] * delta)), axis=2)
    if (err[solid] < 0.075).mean() < 0.92:
        return
    upper = a * frac
    # In the painter's model upper paint occludes the underpaint. There is no
    # constraint on the first layer at a fully opaque upper-colour pixel.
    lower = np.clip((a - upper) / np.maximum(0.001, 1 - upper), 0, 1)
    lower = np.where(upper > 0.925, np.maximum(lower, a), lower)
    return field, ink, lower, upper


def bounds(row, w, h, pad=2.0):
    x, y, hx, hy, theta = row[:5]
    c = abs(np.cos(theta))
    s = abs(np.sin(theta))
    ex = c * hx + s * hy + pad
    ey = s * hx + c * hy + pad
    return (
        max(0, int(np.floor(x - ex))),
        max(0, int(np.floor(y - ey))),
        min(w, int(np.ceil(x + ex))),
        min(h, int(np.ceil(y + ey))),
    )


def ramp_sizes(row):
    hx, hy = row[2:4]
    return min(hx, max(0.85, 1.25 * hy + 0.32)), min(
        hy, max(0.85, min(2.1, 0.40 * hy + 0.58))
    )


def kernel(row, xx, yy):
    if len(row) < 6 or row[5] == 0:
        return ellipse_k(row[:5], xx, yy)
    x, y, hx, hy, theta = row[:5]
    c = np.cos(theta)
    s = np.sin(theta)
    u = c * (xx - x) + s * (y - yy)
    v = -s * (xx - x) + c * (y - yy)
    rx, ry = ramp_sizes(row)
    a = np.sign(u) * np.maximum(0, np.abs(u) - hx + rx) / rx - 0.0078125
    b = np.sign(v) * np.maximum(0, np.abs(v) - hy + ry) / ry + 0.0078125
    t = np.clip(1 - np.hypot(a, b), 0, 1)
    return (t * (0.5 + t * (1.5 - t))) * ((abs(u) <= hx) & (abs(v) <= hy))


def native_row(p, dims):
    w, h = dims
    if len(p) < 6 or p[5] == 0:
        return solid_row("ellipse", *map(float, p[:5]), dims)
    x, y, hx, hy, rot = map(float, p[:5])
    rx, ry = ramp_sizes(p)
    cap = 64 * h / 900
    raw_x, raw_y = cap * hx / rx, cap * hy / ry
    return {
        "kind": "splat",
        "pos": [x / w, 1 - y / h],
        "size": [2 * raw_x / w, 2 * raw_y / h],
        "scale": [hx / raw_x, hy / raw_y],
        "rot": rot,
    }


def patch(row, dims):
    w, h = dims
    l, t, r, b = bounds(row, w, h)
    if l >= r or t >= b:
        return np.array([], int), np.array([], np.float32)
    y, x = np.indices((b - t, r - l))
    y += t
    x += l
    k = kernel(row, x + 0.5, y + 0.5)
    on = k > 0.001
    return y[on] * w + x[on], k[on].astype(np.float32)


def bank(target):
    h, w = target.shape
    mask = target > 0.42
    geom = {}

    def remember(p):
        if not np.isfinite(p).all() or np.min(p[2:4]) < 0.48:
            return
        if p[2] < p[3]:
            p = p.copy()
            p[2:4] = p[[3, 2]]
            p[4] += np.pi / 2
        key = (
            round(p[0] * 0.78),
            round(p[1] * 0.78),
            round(p[2] * 0.72),
            round(p[3] * 1.2),
            round((p[4] % np.pi) * 8),
        )
        geom.setdefault(key, p)

    for yy, xx in components(mask, 3):
        coords = np.column_stack((xx + 0.5, yy + 0.5))
        x0, y0 = xx.min(), yy.min()
        local = np.zeros((yy.max() - y0 + 3, xx.max() - x0 + 3), bool)
        local[yy - y0 + 1, xx - x0 + 1] = True
        # Keep source skeleton seeds in a consistent local coordinate frame.
        for p in seeds_for(local, coords - [x0 - 1, y0 - 1]):
            q = p.copy()
            q[:2] += [x0 - 1, y0 - 1]
            remember(q)
    for side in (10, 18, 30, 48, 76):
        for oy, ox in ((0, 0), (-side // 2, -side // 2)):
            for top in range(oy, h, side):
                for left in range(ox, w, side):
                    t, l = max(0, top), max(0, left)
                    b, r = min(h, top + side), min(w, left + side)
                    if t >= b or l >= r:
                        continue
                    for yy, xx in components(mask[t:b, l:r], 4):
                        coords = np.column_stack((xx + l + 0.5, yy + t + 0.5))
                        p = ellipse_geometry(coords)
                        remember(p)
                        if p[3] > 3:
                            for scale in (0.76, 1.18):
                                q = p.copy()
                                q[2:4] *= scale
                                remember(q)
    result = []
    for p in geom.values():
        result.append(np.r_[p, 0.0])
        if p[2] > p[3] * 1.3:
            q = np.r_[p, 1.0]
            q[2] *= 0.88
            q[3] += 0.22
            result.append(q)
    return result


def refine(row, target, base, weight, dims, iterations):
    w, h = dims
    l, t, r, b = bounds(row, w, h, max(4.0, 0.35 * max(row[2:4])))
    y, x = np.indices((b - t, r - l))
    ids = ((y + t) * w + x + l).ravel()
    xx = x.ravel() + l + 0.5
    yy = y.ravel() + t + 0.5
    trans = 1 - base[ids]
    res = target[ids] - base[ids]
    wt = weight[ids]
    p = np.array(row, float)
    damp = 0.004
    for _ in range(iterations):
        k = kernel(p, xx, yy)
        err = res - trans * k
        old = float(wt @ (err * err))
        J = []
        for j, step in enumerate((0.18, 0.18, 0.18, 0.18, 0.18 / max(p[2:4]))):
            q0 = p.copy()
            q1 = p.copy()
            q0[j] -= step
            q1[j] += step
            J.append(trans * (kernel(q1, xx, yy) - kernel(q0, xx, yy)) / (2 * step))
        J = np.stack(J)
        lhs = (J * wt) @ J.T
        rhs = J @ (wt * err)
        dp = np.linalg.solve(
            lhs + np.diag(np.maximum(0.05, np.diag(lhs)) * damp + 0.0001), rhs
        )
        dp[:4] = np.clip(dp[:4], -2.3, 2.3)
        dp[4] = np.clip(dp[4], -0.19, 0.19)
        accepted = False
        for f in (1.0, 0.42, 0.14):
            q = p.copy()
            q[:5] += f * dp
            q[2:4] = np.maximum(0.44, q[2:4])
            e = res - trans * kernel(q, xx, yy)
            if float(wt @ (e * e)) < old - 1.0e-6:
                p = q
                accepted = True
                break
        damp = max(0.0002, damp * 0.73) if accepted else min(8.0, damp * 5)
        if not accepted and damp >= 1.0:
            break
    return p


def fit_plane(target, weight, limit):
    h, w = target.shape
    dims = (w, h)
    proposals = bank(target)
    if not proposals:
        return [], np.zeros_like(target)
    packed = [patch(s, dims) for s in proposals]
    nonempty = [i for i, row in enumerate(packed) if len(row[0])]
    proposals = [proposals[i] for i in nonempty]
    packed = [packed[i] for i in nonempty]
    starts = np.r_[0, np.cumsum([len(p) for p, k in packed])[:-1]]
    idx = np.concatenate([p for p, k in packed])
    coverage = np.concatenate([k for p, k in packed])
    coverage2 = coverage**2
    target = target.astype(np.float32).ravel()
    weight = weight.astype(np.float32).ravel()
    base = np.zeros_like(target)
    rows = []

    def sweep(rounds):
        nonlocal rows, base
        for _ in range(rounds):
            accum = np.zeros_like(target)
            tape = []
            for row in rows:
                ind, k = patch(row, dims)
                log = np.log(np.maximum(1.0e-6, 1 - k))
                accum[ind] += log
                tape.append((ind, log))
            for i in reversed(range(len(rows))):
                ind, log = tape[i]
                accum[ind] -= log
                under = 1 - np.exp(np.minimum(0, accum))
                revised = refine(rows[i], target, under, weight, dims, 7)
                old_i, old_k = patch(rows[i], dims)
                new_i, new_k = patch(revised, dims)

                def gain(ind, k):
                    d = (1 - under[ind]) * k
                    return float(
                        np.sum(weight[ind] * d * (2 * (target[ind] - under[ind]) - d))
                    )

                if gain(new_i, new_k) >= gain(old_i, old_k):
                    rows[i] = revised
                    accum[new_i] += np.log(np.maximum(1e-6, 1 - new_k))
                else:
                    accum[ind] += log
            base = 1 - np.exp(np.minimum(0, accum))

    for n in range(limit):
        trans = 1 - base
        first = 2 * weight * trans * (target - base)
        second = weight * trans**2
        gains = np.add.reduceat(first[idx] * coverage - second[idx] * coverage2, starts)
        ids = np.argsort(-gains)[:4]
        # Also propose a native ellipse for each still-uncovered cluster. This
        # recovers ends and gaps missed by an earlier broad approximation.
        extra = []
        if n >= 5:
            missing = ((target - base) * np.sqrt(weight) > 0.29).reshape(h, w)
            for yy, xx in components(missing, 3):
                if len(yy) >= 3:
                    extra.append(
                        (
                            float(np.sum(first[yy * w + xx])),
                            ellipse_geometry(np.column_stack((xx + 0.5, yy + 0.5))),
                        )
                    )
        choices = [proposals[i] for i in ids] + [
            np.r_[p, kind]
            for _, p in sorted(extra, key=lambda it: -it[0])[:4]
            for kind in (0.0, 1.0)
        ]
        best = None
        for seed in choices:
            p = refine(seed, target, base, weight, dims, 7)
            j, k = patch(p, dims)
            d = trans[j] * k
            g = float(np.sum(weight[j] * d * (2 * (target[j] - base[j]) - d)))
            if best is None or g > best[0]:
                best = (g, p, j, d)
        if best is None or best[0] < 0.009:
            break
        g, p, j, d = best
        rows.append(p)
        base[j] += d
        if n in (9, 23, 47, 80):
            sweep(1)
    sweep(2)
    return rows, base.reshape(h, w)


def separate_marks(upper, limit):
    work = upper.copy()
    locked = []
    for yy, xx in components(upper > 0.42, 3):
        if len(xx) > min(235, upper.size * 0.015) or len(locked) >= limit:
            continue
        h, w = upper.shape
        t, b = max(0, yy.min() - 3), min(h, yy.max() + 4)
        l, r = max(0, xx.min() - 3), min(w, xx.max() + 4)
        mask = np.zeros((b - t, r - l), bool)
        mask[yy - t, xx - l] = True
        support = grow(mask, 2)
        fit = component_options(
            upper[t:b, l:r] * support, mask, min(6, limit - len(locked))
        )
        if len(fit) < 2:
            continue
        cost, curves = min(fit[1:], key=lambda item: item[0] + 0.18 * len(item[1]))
        for p in curves:
            row = np.r_[p, 0.0]
            row[:2] += [l, t]
            locked.append(row)
        work[t:b, l:r][support] = 0
    return work, locked


def dual_fit(template, target, budget, lower_budget, spill=7.0):
    data = planes(target)
    if data is None:
        return
    field, ink, lower, upper = data
    h, w = lower.shape
    alpha = target[..., 3]
    base_weight = (0.06 + (1 - upper) ** 2) * (1 + 4.5 * (1 - alpha))
    lower_rows, coat = fit_plane(lower, base_weight, lower_budget)
    # Correct alpha gaps and protect transparent spaces using the actual
    # undercoat at this budget.
    under = np.dstack((coat[..., None] * field, coat))
    canvas = under.copy()
    canvas[..., :3] -= 0.5 * under[..., 3:]
    canvas[..., 3] *= 1.10
    ref = target.copy()
    ref[..., :3] -= 0.5 * target[..., 3:]
    ref[..., 3] *= 1.10
    brush = np.array([*(ink - 0.5), 1.10]) - canvas
    strength = np.sum(brush * brush, axis=2)
    desired = np.clip(
        np.sum((ref - canvas) * brush, axis=2) / np.maximum(1.0e-7, strength), 0, 1
    )
    desired = np.minimum(desired, np.clip(upper + 0.08, 0, 1))
    available = budget - len(lower_rows)
    detail, locked = separate_marks(upper, min(available, max(3, round(0.16 * budget))))
    desired = np.where(detail > 0, desired, 0)
    rows, paint = fit_plane(
        desired,
        (strength + 0.06) * (1 + spill * (1 - desired) ** 3) * (1 + 0.65 * (1 - alpha)),
        budget - len(lower_rows) - len(locked),
    )
    rows += locked
    real = []
    for layer, color in ((lower_rows, field), (rows, ink)):
        real.extend(
            [
                {**native_row(p, (w, h)), "color": [*(float(c) for c in color), 1.0]}
                for p in layer
            ]
        )
    return quantize(
        {**template, "background": [0.0, 0.0, 0.0, 0.0], "splats": real}
    ), dict(underpaint=len(lower_rows), ink=len(rows))
