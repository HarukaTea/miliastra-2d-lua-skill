# SPDX-License-Identifier: MPL-2.0
"""Reconnect a source highlight that got reduced to an isolated bright box."""

import numpy as np
from PIL import Image, ImageFilter
from flat_seed import components
from illustration_detail import painted
from illustration_eye_aperture import moments
from illustration_fit import reference, remove_costs, visible, weights
from illustration_union import optimize
from low_count import shape_row, unpack_row
from native_layers import compose, precise_patch, quantize


def scan_bands(model, src, pair):
    target = reference(src, 400)
    h, w = target.shape[:2]
    dims = (w, h)
    rgb = target[..., :3]
    frame, changes = visible(model, dims)
    yy, xx = np.mgrid[:h, :w] + 0.5
    rows = model["splats"]
    yc = min(e[1] for e in pair)
    xc = np.mean([e[0] for e in pair])
    span = abs(pair[1][0] - pair[0][0])
    zone = (yy < h * (yc - 0.9 * min(q[3] for q in pair))) & (abs(xx / w - xc) < span * 1.31)
    picks = []
    for i, row in enumerate(rows):
        if (
            row.get("kind", "splat") not in ("rectangle", "splat")
            or row.get("region_fit") is not None
            or not changes[i]
        ):
            continue
        x, y = row["pos"]
        cy = (1 - y) * h
        cx = x * w
        if not 0 <= int(cy) < h or not 0 <= int(cx) < w or not zone[int(cy), int(cx)]:
            continue
        pp = np.array(unpack_row(row, *dims))
        rx, ry = np.exp(pp[2:4])
        if (
            min(rx, ry) < min(w, h) * 0.010
            or max(rx, ry) > span * w * 0.42
            or max(rx, ry) > 3.6 * min(rx, ry)
        ):
            continue
        (sy, sx), delta = changes[i]
        strength = delta[..., :3].mean(2)
        if strength.max() < 0.12 or np.count_nonzero(strength > 0.09) < 25:
            continue
        seed = np.zeros((h, w), bool)
        seed[sy, sx] = strength > max(0.08, strength.max() * 0.45)
        if not seed.any():
            continue
        ink = np.median(rgb[seed], axis=0)
        if ink.mean() > 0.89 or ink.mean() < 0.30:
            continue
        near = (abs(xx - cx) < span * w * 0.92) & (abs(yy - cy) < span * h * 0.28) & zone
        diff = np.max(abs(rgb - ink), axis=2)
        # Thin darker fibres split a continuous highlight into adjacent islands.
        mask = (diff < 0.090) & near
        near_seed = (
            np.asarray(Image.fromarray(np.uint8(seed) * 255).filter(ImageFilter.MaxFilter(5))) > 0
        )
        groups = []
        for gy, gx in components(mask, 8):
            if len(gx) < 18:
                continue
            groups.append((gy, gx))
        related = [(a, b) for a, b in groups if near_seed[a, b].any()]
        if not related:
            continue
        closest = max(related, key=lambda z: len(z[0]))
        sy0, sx0 = closest
        scale = max(4, np.ptp(sy0))
        xs0 = np.median(sx0)
        ys0 = np.median(sy0)
        clusters = []
        for gy, gx in groups:
            if abs(np.median(gy) - ys0) > min(scale * 0.86, span * h * 0.23):
                continue
            if abs(np.median(gx) - xs0) > span * w * 0.80:
                continue
            if np.ptp(gx) > span * w * 1.42 or np.ptp(gy) > span * h * 0.54:
                continue
            clusters.append((gy, gx))
        active = np.zeros_like(mask)
        for gy, gx in clusters:
            active[gy, gx] = True
        if not active.any() or not np.any(active & seed):
            continue
        if np.ptp(np.nonzero(active)[1]) < 2.4 * max(rx, ry):
            continue
        strength = np.mean((rgb - frame[..., :3])[active], axis=1)
        if strength.mean() < 0.044:
            continue
        picks.append((strength.sum(), i, clusters))
    return picks, target, frame


def connected_ribbons(groups, rgb, dims):
    w, h = dims
    result = []
    gaps = []
    ordered = sorted(groups, key=lambda part: np.median(part[1]))
    for n in (2, 3, 5, 7):
        for j in range(len(ordered) - n + 1):
            parts = ordered[j : j + n]
            ys = np.concatenate([p[0] for p in parts])
            xs = np.concatenate([p[1] for p in parts])
            lo, hi = xs.min(), xs.max()
            if hi - lo < 1.12 * np.ptp(ys) or np.ptp(ys) < 3:
                continue
            cols = np.unique(xs)
            if np.max(np.diff(cols)) > max(14, (hi - lo) * 0.28):
                continue
            up = np.array([ys[xs == x].min() for x in cols])
            down = np.array([ys[xs == x].max() for x in cols])
            x = np.arange(lo, hi + 1)
            top = np.interp(x, cols, up)
            foot = np.interp(x, cols, down)
            yy, xx = np.mgrid[:h, lo : hi + 1]
            mask = (yy >= top) & (yy <= foot)
            a, b = np.nonzero(mask)
            b += lo
            if len(a) > 2.10 * len(xs):
                continue
            result.append((a, b))
    # Trace dark strand interruptions across the ribbon and along the same
    # local dark ridge above and below it.
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    for left, right in zip(ordered[:-1], ordered[1:]):
        a, b = left
        c, d = right
        top = max(a.min(), c.min())
        bottom = min(a.max(), c.max())
        span = bottom - top
        if span < 5:
            continue
        mids = []
        for y in range(top, bottom + 1):
            lx = b[a == y]
            rx = d[c == y]
            if not lx.size or not rx.size:
                continue
            lo, hi = int(lx.max() + 1), int(rx.min() - 1)
            if hi < lo or hi - lo > max(8, 0.52 * span):
                continue
            mid = lo + int(np.argmin(lum[y, lo : hi + 1]))
            mids.append((mid, y))
        if len(mids) < span * 0.48:
            continue
        points = np.array(mids)
        slope, offset = np.polyfit(points[:, 1], points[:, 0], 1)
        if abs(slope) > 1.4:
            continue
        strokes = list(mids)
        window = max(2, round(span * 0.17))
        for step, start in [(-1, mids[0]), (1, mids[-1])]:
            last, y0 = start
            miss = 0
            for delta in range(1, min(4 * span, round(h * 0.23))):
                yy = y0 + step * delta
                cx = round(last + step * slope)
                if not 0 <= yy < h:
                    break
                lo = max(window + 2, cx - window)
                hi = min(w - window - 2, cx + window + 1)
                if hi <= lo:
                    break
                lx = np.arange(lo, hi)
                response = np.minimum(lum[yy, lx - window], lum[yy, lx + window]) - lum[yy, lx]
                xp = int(np.argmax(response - 0.006 * abs(lx - cx)))
                strength = response[xp]
                if strength < 0.017:
                    miss += 1
                    if miss > 2:
                        break
                else:
                    miss = 0
                last = int(lx[xp])
                strokes.append((last, yy))
        if len(strokes) < span * 1.5:
            continue
        points = np.array(strokes)
        t0, t1 = points[:, 1].min(), points[:, 1].max()
        degree, base = np.polyfit(points[:, 1], points[:, 0], 1)
        if np.mean(abs(points[:, 0] - (degree * points[:, 1] + base))) > max(1.4, span * 0.10):
            continue
        thickness = max(0.65, min(2.2, span * 0.077))
        # A tapered mark narrows toward the lower end of the observed strand.
        yy, xx = np.mgrid[t0 : t1 + 1, :w]
        line = yy * degree + base
        mask = abs(xx - line) < thickness * (1.3 - 0.6 * (yy - t0) / max(1, t1 - t0))
        ys, xs = np.nonzero(mask)
        gaps.append((ys + t0, xs))
    return result, gaps


def band_shapes(gy, gx, dims, rgb):
    w, h = dims
    l, t = max(0, gx.min() - 4), max(0, gy.min() - 4)
    r, b = min(w, gx.max() + 5), min(h, gy.max() + 5)
    mask = np.zeros((b - t, r - l), bool)
    mask[gy - t, gx - l] = 1
    ink = np.median(rgb[gy, gx], axis=0)
    row = moments(mask, ink)
    px, py = row["pos"]
    sx, sy = row["size"]
    p = [px * (r - l), (1 - py) * (b - t), sx * (r - l) / 2, sy * (b - t) / 2, row["rot"]]
    out = []
    for kind, seed in [
        ("ellipse", p),
        ("rectangle", p),
        *[
            ("triangle", [p[0], p[1], p[3] * 1.8, p[2] * 1.3, p[4] + angle])
            for angle in (-np.pi / 2, np.pi / 2)
        ],
    ]:
        a = optimize([kind], [seed], mask, (0, 0, r - l, b - t), steps=25)[0]
        candidate = painted(kind, (a[0] + l, a[1] + t), a[2], a[3], a[4], dims, ink)
        out.append(candidate)
        if kind == "rectangle":
            for softness, grow in ((0.78, 1.22), (0.97, 1.42)):
                soft = shape_row((a[0] + l, a[1] + t, a[2] * grow, a[3] * grow, a[4], softness), dims)
                out.append({**soft, "color": candidate["color"], "ribbon_wash": True})
    return out


def paint_bands(model, source, pair):
    if len(pair) != 2 or len(model["splats"]) < 95 or source.getchannel("A").getextrema() != (255, 255):
        return model, None
    found, target, original = scan_bands(model, source, pair)
    if not found:
        return model, None
    _, idx, groups = max(found, key=lambda k: k[0])
    h, w = target.shape[:2]
    dims = (w, h)
    rgbs = target[..., :3]
    rows = model["splats"]
    frame, impact = visible(model, dims)
    scores = remove_costs(target, weights(target), frame, impact)
    spread = np.zeros((h, w), bool)
    for gy, gx in groups:
        spread[gy, gx] = 1
    yy, xx = np.mgrid[:h, :w] + 0.5
    protect = np.zeros_like(spread)
    for x, y, dx, dy, _ in pair:
        protect |= ((xx / w - x) / (dx * 1.43)) ** 2 + ((yy / h - y) / (dy * 1.28)) ** 2 < 1
    protect |= (
        (yy / h > min(q[1] for q in pair))
        & (yy / h < max(q[1] for q in pair) + 0.34)
        & (xx / w > pair[0][0] - 0.19)
        & (xx / w < pair[1][0] + 0.19)
    )
    donors = []
    for j, (row, change) in enumerate(zip(rows, impact)):
        if (
            j == idx
            or row.get("feature")
            or row.get("ink_group")
            or row.get("region_fit") in ("skin wash", "hair fringe", "measured eye", "eye aperture")
        ):
            continue
        if change:
            reg, delta = change
            energy = abs(delta[..., :3]).sum(2)
            if np.sum(energy * (protect[reg] | spread[reg])) > 0.55:
                continue
        donors.append(j)
    limit = min(7, len(donors) + 1, len(groups))
    if limit < 3:
        return model, None
    donors = sorted(donors, key=scores.__getitem__)
    macros, strokes = connected_ribbons(groups, rgbs, dims)
    if not macros or not strokes:
        return model, None
    pool = [band_shapes(gy, gx, dims, rgbs) for gy, gx in groups + macros + strokes]

    def err(rgb):
        return np.mean(abs(rgb - rgbs))

    base_mae = err(original[..., :3])
    best = None
    # Each proposal has the same total budget as the input. Broad underpaint
    # and protected facial features participate in the measurement unchanged.
    for n, outer in [
        (n, outer) for n in sorted({min(4, limit), min(6, limit), limit}) for outer in (False, True)
    ]:
        skip = {idx, *donors[: n - 1]}
        before = [row for j, row in enumerate(rows[:idx]) if j not in skip]
        after = [row for j, row in enumerate(rows[idx + 1 :], idx + 1) if j not in skip]
        if outer:
            before, after = before + after, []
        base = {**model, "splats": before + after}
        lower = compose({**model, "splats": before}, w, h)
        current = compose(base, w, h)
        trans = np.ones((h, w), np.float32)
        for row in after:
            patch = precise_patch(row, dims)
            if patch:
                loc, k = patch
                trans[loc] *= 1 - k * row["color"][3]
        choices = list(enumerate(pool))
        picked = []
        span_width = np.ptp(np.concatenate([xx for yy, xx in groups]))
        for _ in range(n):
            win = None
            for gi, (origin, variants) in enumerate(choices):
                if not picked and not len(groups) <= origin < len(groups) + len(macros):
                    continue
                if not picked and np.ptp(macros[origin - len(groups)][1]) < span_width * 0.50:
                    continue
                if n - len(picked) <= min(1, len(strokes)) - sum(
                    q.get("strand_mark", False) for q in picked
                ) and origin < len(groups) + len(macros):
                    continue
                for row in variants:
                    if origin < len(groups) + len(macros) and not row.get("ribbon_wash"):
                        continue
                    patch = precise_patch(row, dims)
                    if patch is None:
                        continue
                    reg, k = patch
                    col = np.array(row["color"][:3])
                    direction = k[..., None] * trans[reg][..., None] * (col - lower[reg][..., :3])
                    residual = rgbs[reg] - current[reg][..., :3]
                    den = np.sum(direction**2)
                    if den < 1.0e-6:
                        continue
                    alpha = np.clip(np.sum(direction * residual) / den, 0.28, 1.0)
                    delta = alpha * direction
                    # Reward continuous paint in each measured component, and
                    # penalise spill into the source's dark separating fibres.
                    pix = np.sum(2 * residual * delta - delta**2, axis=2)
                    gain = float(np.sum(np.where(spread[reg], pix, 1.35 * pix)))
                    if win is None or gain > win[0]:
                        win = (gain, gi, row, alpha, reg, k, delta)
            if not win or win[0] < 1:
                break
            _, gi, row, alpha, reg, k, delta = win
            ink = np.array(row["color"][:3])
            current[reg][..., :3] += delta
            lower[reg][..., :3] += alpha * k[..., None] * (ink - lower[reg][..., :3])
            picked.append(
                {
                    **row,
                    "strand_mark": choices[gi][0] >= len(groups) + len(macros),
                    "color": [*ink * alpha, alpha],
                    "region_fit": "strand highlight",
                }
            )
            choices.pop(gi)
        if len(picked) != n:
            continue
        trial = quantize({**model, "splats": before + picked + after})
        frame = compose(trial, w, h)[..., :3]
        orig = original[..., :3]
        err0 = np.mean(abs(orig[spread] - rgbs[spread]))
        err1 = np.mean(abs(frame[spread] - rgbs[spread]))
        global_mae = err(frame)
        changed = np.max(abs(frame[protect] - orig[protect])) if protect.any() else 0.0
        if (
            err1 < err0 * 0.88
            and global_mae < base_mae
            and changed < 0.027
            and len(trial["splats"]) == len(rows)
        ):
            if best is None or global_mae < best[0]:
                best = (
                    global_mae,
                    trial,
                    {
                        "outer": outer,
                        "controls": n,
                        "components": len(groups),
                        "source_band_error_ratio": round(float(err1 / err0), 4),
                    },
                )
    return (best[1], best[2]) if best else (model, None)
