# SPDX-License-Identifier: MPL-2.0
"""Fit the visible eyelid, sclera and pigments jointly when their masks are measurable."""

import math

import numpy as np
from PIL import Image, ImageFilter

from flat_seed import components
from illustration_detail import painted
from illustration_eye_aperture import moments, warm_iris
from illustration_fit import reference
from illustration_regions import full_row
from illustration_union import coverage, optimize
from low_count import shape_row
from native_layers import compose, precise_patch, quantize, solid_row


def dilate(m, r):
    return (
        np.asarray(Image.fromarray(m.astype("uint8") * 255).filter(ImageFilter.MaxFilter(2 * r + 1))) > 0
    )


def get_layers(rgb, eye):
    h, w = rgb.shape[:2]
    rows, body, pupil = warm_iris(rgb, *eye)
    if body is None or pupil is None:
        return
    y, x = np.mgrid[:h, :w] + 0.5
    r, g, b = rgb.transpose(2, 0, 1)
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    ys, xs = np.nonzero(body)
    xl, xr = np.quantile(xs + 0.5, [0.008, 0.992])
    yt, yb = np.quantile(ys + 0.5, [0.006, 0.996])
    iw = xr - xl
    ih = yb - yt
    mid = (xl + xr) * 0.5
    # The white of the eye can be shadowed to mauve below the upper lid.
    area = (abs(x - mid) < 1.31 * iw) & (y > yt - 0.27 * ih) & (y < yb + 0.15 * ih)
    whites = (
        area & (g > 0.49) & (((r - g < 0.059) & (b > g - 0.014)) | ((b > g + 0.002) & (r - g < 0.132)))
    )
    near = dilate(body, 2)
    white = np.zeros_like(body)
    for yy, xx in components(whites, 6):
        if np.count_nonzero(near[yy, xx]) >= 4 and len(xx) < iw * ih * 1.25:
            white[yy, xx] = True
    # Fill individual scans of the bounded opening so glints, lashes and pupil
    # colour do not split the aperture into separate islands.
    aperture = white | body
    for j in range(h):
        rr = np.flatnonzero(aperture[j])
        if rr.size:
            aperture[j, rr[0] : rr[-1] + 1] = True
    apx = np.nonzero(aperture)[1]
    # Track the dark lid just outside the aperture. Its thickness and outer
    # corner are read from the source along the top contour.
    ink = (lum < 0.40) & (r > b * 0.94) & (y < yb - 0.11 * ih)
    limit = np.full(w, np.nan)
    floor = limit.copy()
    for j in range(w):
        rr = np.flatnonzero(aperture[:, j])
        if rr.size:
            limit[j] = rr.min()
            floor[j] = rr.max()
    x0, x1 = int(apx.min()), int(apx.max())
    full = aperture.copy()
    for j in range(max(0, x0 - int(iw * 0.42)), min(w, x1 + int(iw * 0.42) + 1)):
        k = int(np.clip(j, x0, x1))
        if not np.isfinite(limit[k]):
            continue
        lo, hi = limit[k], floor[k]
        if j == k:
            start = max(0, int(lo - 0.38 * ih))
            end = min(h, int(lo + 0.14 * ih) + 1)
        else:
            off = abs(j - k) / iw
            start = max(0, int(lo - (0.26 - off * 0.38) * ih))
            end = min(h, int(hi + (0.08 - off * 0.29) * ih) + 1)
        rr = np.flatnonzero(ink[start:end, j]) + start
        if rr.size and (j == k or np.min(np.abs(rr - (lo + hi) * 0.5)) < ih * 0.28):
            full[rr, j] = 1
    return body, pupil, white, aperture, full, rows


def occlusion_shapes(rgb, body, white, aperture, full):
    h, w = body.shape
    dims = (w, h)
    ys, xs = np.nonzero(body)
    cy = ys.mean()
    y, x = np.mgrid[:h, :w] + 0.5
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    shade = white & (lum < 0.866) & ~body
    clear = white & ~shade & ~body
    if min(shade.sum(), clear.sum()) < 10:
        return None
    rim = full & ~aperture
    # Remove narrow vertical hairs rising from the lid before estimating its silhouette.
    smoothed = np.zeros_like(rim)
    for col in np.flatnonzero(rim.any(axis=0)):
        ix = np.flatnonzero(rim[:, col])
        groups = np.split(ix, np.flatnonzero(np.diff(ix) > 2) + 1)
        seq = max(groups, key=len)
        smoothed[seq[0] : seq[-1] + 1, col] = True
    rim = smoothed
    yr, xr = np.nonzero(rim)
    if len(xr) < 8:
        return None
    xmin, xmax = xr.min(), xr.max()
    # Solid base under the aperture, ink colour exposed at both canthi.
    ink = np.quantile(rgb[rim], 0.33, axis=0)
    rows = [moments(full, ink)]
    for sign in (-1, 1):
        mix = (x < xmin + (xmax - xmin) * 0.33) if sign < 0 else (x > xmax - (xmax - xmin) * 0.33)
        q = rim & mix
        if q.sum() < 3:
            return
        sy, sx = np.nonzero(q)
        # Point one end at the observed extremum of the lash.
        extreme = np.quantile(sx, 0.07 if sign < 0 else 0.93)
        tip = q & ((x < extreme + 1) if sign < 0 else (x > extreme - 1))
        base = q & ((x > np.quantile(sx, 0.79)) if sign < 0 else (x < np.quantile(sx, 0.21)))
        ty, tx = np.nonzero(tip)
        by, bx = np.nonzero(base)
        if not len(tx) or not len(bx):
            return None
        a = np.array([tx.mean() + 0.5, ty.mean() + 0.5])
        b = np.array([bx.mean() + 0.5, by.mean() + 0.5])
        v = a - b
        length = np.linalg.norm(v)
        rot = math.atan2(-v[0], -v[1])
        rows.append(
            painted("triangle", (a + b) / 2, max(2, np.ptp(by) * 0.65), length * 0.65, rot, dims, ink)
        )
    rows.append(moments(aperture, np.quantile(rgb[shade], 0.50, axis=0)))
    # The iris occludes most of the eye white, so a shared curved wash can
    # connect the lit crescents without introducing a seam in either flank.
    rows.append(moments((aperture & body & (y > cy)) | clear, np.quantile(rgb[clear], 0.65, axis=0)))
    darkblue = body & (rgb[:, :, 2] > rgb[:, :, 0] * 1.03) & (lum < 0.31)
    if darkblue.sum() < 6:
        return
    rows.append(moments(body, np.quantile(rgb[darkblue], 0.31, axis=0)))
    kinds = [rw["kind"] for rw in rows]
    channels = [1, 1, 1, 2, 3, 4]
    nclass = 5
    truth = np.zeros((h, w), np.uint8)
    truth[rim] = 1
    truth[aperture] = 3
    truth[shade] = 2
    truth[body] = 4
    # The training target consists of visible material identities at each pixel.
    # Only exposed contributions affect the geometry derivative of a layer.
    weight = np.ones((h, w), float)
    weight[rim] = 1.26
    weight[body] = 1.18
    minx, maxx = max(0, xmin - 7), min(w, xmax + 8)
    miny, maxy = max(0, min(yr.min(), ys.min()) - 7), min(h, max(yr.max(), ys.max()) + 12)
    box = np.s_[miny:maxy, minx:maxx]
    xx = x[box].ravel()
    yy = y[box].ravel()
    want = np.eye(nclass)[truth[box].ravel()]
    wt = weight[box].ravel()
    p = []
    for row in rows:
        mx, my = row["pos"]
        ex, ey = row["size"]
        p.append([mx * w, (1 - my) * h, ex * w / 2, ey * h / 2, row["rot"]])
    p = np.asarray(p)

    def render(v):
        ks = [coverage(z, k, xx, yy) for z, k in zip(v, kinds)]
        canv = np.zeros_like(want)
        canv[:, 0] = 1
        deltas = []
        for k, ch in zip(ks, channels):
            delta = np.eye(nclass)[ch] - canv
            deltas.append(delta)
            canv = canv + k[:, None] * delta
        return canv, ks, deltas

    damp = 0.018
    for _ in range(68):
        frame, ks, deltas = render(p)
        residual = want - frame
        err = np.sum(wt[:, None] * residual**2)
        trans = np.ones_like(xx)
        jac = []
        for i in reversed(range(len(p))):
            z = p[i]
            delta = trans[:, None] * deltas[i]
            block = []
            for j, step in enumerate((0.24, 0.24, 0.22, 0.22, 0.28 / max(1, z[2], z[3]))):
                a = z.copy()
                b = z.copy()
                a[j] -= step
                b[j] += step
                a[2:4] = np.maximum(0.4, a[2:4])
                deriv = (coverage(b, kinds[i], xx, yy) - coverage(a, kinds[i], xx, yy)) / (b[j] - a[j])
                block.append((deriv[:, None] * delta).ravel())
            jac.append(block)
            trans *= 1 - ks[i]
        jac = np.asarray(jac[::-1]).reshape((len(p) * 5, -1))
        weighted = jac * np.repeat(wt, nclass)
        gram = weighted @ jac.T
        dp = np.linalg.solve(
            gram + np.diag(np.maximum(0.08, gram.diagonal()) * damp + 0.002), weighted @ residual.ravel()
        ).reshape(-1, 5)
        dp[:, :4] = np.clip(dp[:, :4], -4, 4)
        dp[:, 4] = np.clip(dp[:, 4], -0.16, 0.16)
        for s in (1.0, 0.45, 0.19):
            trial = p + s * dp
            trial[:, 2:4] = np.maximum(1.0, trial[:, 2:4])
            if np.sum(wt[:, None] * (want - render(trial)[0]) ** 2) < err - 0.003:
                p = trial
                damp = max(0.001, damp * 0.66)
                break
        else:
            damp *= 3
            if damp > 15:
                break
    return [{**rw, **solid_row(k, *vs, dims)} for rw, k, vs in zip(rows, kinds, p)]


def fit_mask(m, color, weights=None, kind="ellipse", seed=None):
    h, w = m.shape
    if seed is None:
        seed = moments(m, color)
    xy = np.array(seed["pos"]) * [w, h]
    xy[1] = h - xy[1]
    hh = np.array(seed["size"]) * [w / 2, h / 2]
    y, x = np.nonzero(m)
    pad = 5
    rect = (
        max(0, x.min() - pad),
        max(0, y.min() - pad),
        min(w, x.max() + pad + 1),
        min(h, y.max() + pad + 1),
    )
    if weights is None:
        weights = np.ones_like(m, dtype=float)
    p = optimize([kind], [[*xy, *hh, seed["rot"]]], m, rect, steps=38, weights=weights)[0]
    return painted(kind, p[:2], *p[2:4], p[4], (w, h), color)


def row_rgb(rgb, m, q=0.5):
    return np.quantile(rgb[m], q, axis=0)


def soften(row, w, h, scale=1.0, soft=1.0):
    (x, y), (ex, ey) = row["pos"], row["size"]
    grad = shape_row(
        (x * w, (1 - y) * h, scale * ex * w / 2, scale * ey * h / 2, row["rot"], soft), (w, h)
    )
    return {**grad, "color": row["color"]}


def orbital_finish(rows, rgb, under, body, lens, slots):
    h, w = body.shape
    y, x = np.mgrid[:h, :w] + 0.5
    r, g, b = rgb.transpose(2, 0, 1)
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    ys, xs = np.nonzero(body)
    xl, xr = np.quantile(xs, [0.008, 0.99])
    iw = xr - xl
    xm = (xl + xr) * 0.5
    top, bottom = np.quantile(ys, [0.012, 0.993])
    ih = bottom - top
    # Where gold turns to a dark warm midtone, extend the pigment cap
    # underneath the lit portion. The two paints remain nested.
    dark_warm = body & (r - b > 0.072) & (r - g > 0.045) & (lum > 0.13) & (lum < 0.60)
    if dark_warm.sum() > 7 and len(rows) < slots:
        m = np.zeros_like(body)
        for j in range(h):
            ix = np.flatnonzero(dark_warm[j])
            if len(ix) > 1:
                m[j, ix[0] : ix[-1] + 1] = True
        low = body & (r - b > 0.15) & (g - b > 0.12) & (lum > 0.57)
        seed = moments(m | low, np.quantile(rgb[dark_warm], 0.51, axis=0))
        rows.insert(lens, seed)
    # Lower lid crosses the circular iris. Estimate the chord from its visible
    # coloured foot and borrow the actual skin colour below that chord.
    line = []
    for j in range(int(xl + iw * 0.15), int(xr - iw * 0.13) + 1):
        ix = np.flatnonzero(body[:, j])
        if len(ix) > 2:
            line.append((j + 0.5, ix[-1] + 0.83))
    if len(line) > 6 and len(rows) < slots:
        xx, yy = np.array(line).T
        slope, mid = np.polyfit(xx - xm, yy, 1)
        for _ in range(3):
            residual = yy - ((xx - xm) * slope + mid)
            ok = residual >= np.quantile(residual, 0.22)
            slope, mid = np.polyfit(xx[ok] - xm, yy[ok], 1)
        if abs(slope) < 0.50 and np.mean(abs(yy - ((xx - xm) * slope + mid))) < max(2.0, 0.07 * ih):
            norm = np.hypot(1, slope)
            perp = np.array([-slope, 1]) / norm
            pos = np.array([xm, mid]) + perp * (ih * 0.060)
            delta = y - ((x - xm) * slope + mid)
            skin = (delta > ih * 0.07) & (delta < ih * 0.17) & (abs(x - xm) < 0.47 * iw)
            if skin.sum() > 4 and lum[skin].mean() > 0.65:
                colour = np.median(under[skin], axis=0)
                rows.append(
                    {
                        **painted(
                            "ellipse", pos, iw * 0.55, ih * 0.074, -math.atan(slope), (w, h), colour
                        ),
                        "chord": True,
                        "skin_cut": True,
                    }
                )
                # A few illustrated eyes have a genuinely visible dark lower
                # lip. Keep only the measured part of that line.
                q = (
                    (abs(delta) < ih * 0.054)
                    & (abs(x - xm) < iw * 0.54)
                    & (r > g + 0.03)
                    & (lum < 0.67)
                    & (y > mid - ih * 0.13)
                )
                if q.sum() > iw * 0.13 and len(rows) < slots:
                    proj = (x - xm + slope * (y - mid)) / norm
                    t0, t1 = np.quantile(proj[q], [0.07, 0.94])
                    center = np.array([xm, mid]) + np.array([1, slope]) * (t0 + t1) / (2 * norm)
                    rows.append(
                        painted(
                            "ellipse",
                            center,
                            (t1 - t0) * 0.55,
                            max(0.44, ih * 0.014),
                            -math.atan(slope),
                            (w, h),
                            np.quantile(rgb[q], 0.53, axis=0),
                        )
                    )
                    rows[-1]["chord"] = True
    # Preserve the thin specular stroke drawn on the upper lash, when visible.
    if len(rows) < slots:
        xx = (abs(x - xm) < iw * 0.45) & (y < top + ih * 0.095) & (y > top - ih * 0.37)
        diff = lum - (np.roll(lum, 2, 0) + np.roll(lum, -2, 0)) * 0.5
        shine = xx & (diff > 0.052) & (lum < 0.76) & (lum > 0.22)
        for sy, sx in sorted(components(shine, 3), key=lambda k: -len(k[0])):
            if np.ptp(sx) < max(3, 0.16 * iw) or np.ptp(sx) < np.ptp(sy) * 1.8:
                continue
            mask = np.zeros_like(body)
            mask[sy, sx] = True
            rows.append(moments(mask, np.quantile(rgb[mask], 0.59, axis=0)))
            break
    return rows


def polish(rows, rgb, under, body):
    h, w = body.shape
    dims = (w, h)
    ys, xs = np.nonzero(body)
    unit = max(1.0, np.ptp(xs) / 48)
    fields = np.ones((h, w), float)
    fields[body] = 2.4
    before = [
        {**r, "pos": list(r["pos"]), "size": list(r["size"]), "color": list(r["color"])} for r in rows
    ]

    def mask(row):
        out = np.zeros((h, w), np.float32)
        patch = precise_patch(row, dims)
        if patch:
            area, alpha = patch
            out[area] = alpha
        return out

    kernels = [mask(r) for r in rows]

    def composite(stop):
        fr = under.copy()
        for i in range(stop):
            col = np.asarray(rows[i]["color"])
            fr += kernels[i][..., None] * (col[:3] - col[3] * fr)
        return fr

    for step in (1.7, 0.9, 0.48):
        for i in reversed(range(len(rows))):
            row = rows[i]
            orig = before[i]
            k = kernels[i]
            if row.get("chord"):
                continue
            layer = composite(i)
            trans = np.ones((h, w), np.float32)
            fg = np.zeros_like(layer)
            for j in reversed(range(i + 1, len(rows))):
                q = np.array(rows[j]["color"])
                fg += (trans * kernels[j])[..., None] * q[:3]
                trans *= 1 - q[3] * kernels[j]
            stale = rgb - fg - trans[..., None] * layer
            # A changed row only affects the tight union of the two footprints.
            ys, xs = np.nonzero(k > 0.001)
            if not len(xs):
                continue
            box = np.s_[
                max(0, ys.min() - 9) : min(h, ys.max() + 10),
                max(0, xs.min() - 9) : min(w, xs.max() + 10),
            ]
            tr, base, target, wt = trans[box], layer[box], stale[box], fields[box]
            palette = np.asarray(orig["color"][:3]) / orig["color"][3]
            delta = 0.145 if i > 4 else 0.095
            lower = np.maximum(0, palette - delta)
            upper = np.minimum(1, palette + delta)

            def score(candidate, ker):
                a = candidate["color"][3]
                b = ker[box] * tr * a
                bb = b[..., None]
                mass = np.sum(wt * b * b)
                prior = max(1, mass * 0.09)
                color = np.clip(
                    (np.sum((wt * b)[..., None] * (target + bb * base), axis=(0, 1)) + prior * palette)
                    / (mass + prior),
                    lower,
                    upper,
                )
                res = target - bb * (color - base)
                error = np.sum(wt[..., None] * res**2) + prior * np.sum((color - palette) ** 2)
                d = (np.asarray(candidate["pos"]) - orig["pos"]) * dims / unit
                scale = np.log(np.asarray(candidate["size"]) / orig["size"])
                return error + (0.095 * np.sum(d * d) + 6 * np.sum(scale * scale)) * (
                    1 + mass * 0.0003
                ), [*color * a, a]

            best, col = score(row, k)
            row = {**row, "color": col}
            selected = k
            for dim in range(6):
                winner = row
                for sign in (-1, 1):
                    t = {
                        **row,
                        "pos": list(row["pos"]),
                        "size": list(row["size"]),
                        "color": list(row["color"]),
                    }
                    if dim < 2:
                        t["pos"][dim] += sign * step * unit / dims[dim]
                    elif dim < 4:
                        t["size"][dim - 2] *= np.exp(sign * 0.061 * step)
                    elif dim == 4:
                        t["rot"] += sign * 0.042 * step
                    else:
                        t["color"][3] = np.clip(t["color"][3] + sign * 0.09 * step, 0.79, 1.0)
                    if np.linalg.norm((np.array(t["pos"]) - orig["pos"]) * dims) > 3.9 * unit:
                        continue
                    ker = selected if dim == 5 else mask(t)
                    cost, col = score(t, ker)
                    if cost < best:
                        best = cost
                        winner = {**t, "color": col}
                        chosen = ker
                if winner is not row:
                    row = winner
                    selected = chosen
            rows[i] = row
            kernels[i] = selected
    return rows


def blend_corners(program, old, under, rgb, body):
    # Reuse source-fitted corner and underpaint fragments that can remain
    # behind the jointly reconstructed aperture. Each exchange is one for one.
    h, w = rgb.shape[:2]
    dims = (w, h)

    def kernel(row):
        alpha = np.zeros((h, w), np.float32)
        patch = precise_patch(row, dims)
        if patch is not None:
            area, k = patch
            alpha[area] = k
        return alpha

    def lay(frame, row, k):
        col = np.asarray(row["color"], np.float32)
        return frame + k[..., None] * (col[:3] - frame * col[3])

    def score(frame):
        delta = rgb - frame
        val = np.sum((abs(delta) + 2.5 * delta**2) * priority[..., None])
        for axis in (0, 1):
            diff = np.diff(delta, axis=axis)
            val += 0.45 * np.sum(abs(diff))
        return val

    priority = 1 + 0.68 * body
    ks = [kernel(row) for row in program]
    reserve = [(q, kernel(q)) for q in old]
    # The central pigment and all pupils are left intact.
    for idx in (1, 2, 0):
        before = under.copy()
        tail = np.zeros_like(before)
        trans = np.ones((h, w), np.float32)
        for row, k in zip(program[:idx], ks[:idx]):
            before = lay(before, row, k)
        for row, k in zip(reversed(program[idx + 1 :]), reversed(ks[idx + 1 :])):
            col = row["color"]
            tail += (trans * k)[..., None] * np.asarray(col[:3])
            trans *= 1 - k * col[3]
        best = score(tail + trans[..., None] * lay(before, program[idx], ks[idx]))
        select = None
        for j, (q, k) in enumerate(reserve):
            if k.sum() < 3:
                continue
            cost = score(tail + trans[..., None] * lay(before, q, k))
            if cost < best - 1.0:
                best = cost
                select = j
        if select is not None:
            program[idx], ks[idx] = reserve.pop(select)
    # Measure the colour and opacity of the lower cut against the actual
    # underpaint. Pixels just outside the iris must blend with their neighbours.
    for idx, row in enumerate(program):
        if not row.get("skin_cut"):
            continue
        frame = under.copy()
        for q, k in zip(program[:idx], ks[:idx]):
            frame = lay(frame, q, k)
        k = ks[idx]
        ideal = np.where(body[..., None], rgb, under)
        bottom = np.mean(np.abs(under - rgb), axis=2)
        reliable = (~body) & (bottom < 0.16)
        ideal[reliable] = under[reliable] * 0.88 + rgb[reliable] * 0.12
        inside = body | (np.max(abs(frame - under), axis=2) > 0.075)
        wt = np.where(inside, 1.0, 3.7)
        # Retain the measured chord but avoid painting an oval shadow below it.
        best = None
        for a in (0.35, 0.5, 0.65, 0.8, 0.95):
            basis = k * a
            mass = (wt * basis**2).sum()
            if mass < 1.0e-7:
                continue
            tint = np.clip(
                np.sum((wt * basis)[..., None] * (ideal - frame + basis[..., None] * frame), axis=(0, 1))
                / mass,
                0,
                1,
            )
            c = np.r_[tint * a, a]
            changed = frame + k[..., None] * (c[:3] - a * frame)
            cost = np.sum(wt[..., None] * (changed - ideal) ** 2)
            if best is None or cost < best[0]:
                best = cost, c
        if best is not None:
            program[idx] = {**row, "color": best[1].tolist()}
    return program


def pigments(rgb, under, masks, slots):
    body, pupil, white, aperture, full, warm = masks
    h, w = body.shape
    y, x = np.mgrid[:h, :w] + 0.5
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    rr, gg, bb = rgb.transpose(2, 0, 1)
    rows = occlusion_shapes(rgb, body, white, aperture, full)
    if rows is None:
        return None
    lens_index = len(rows)
    gold = body & (rr - bb > 0.19) & (gg - bb > 0.093) & (lum > 0.38)
    for j in range(h):
        ix = np.flatnonzero(gold[j])
        if ix.size > 2:
            gold[j, ix[0] : ix[-1] + 1] = 1
    if gold.sum() < 9:
        return None
    goldink = row_rgb(rgb, gold, 0.55)
    rows.append(fit_mask(gold, goldink))
    gold_y = np.nonzero(gold)[0]
    for v, q, extend in ((0.41, 0.66, 1.43), (0.77, 0.81, 1.19)):
        highlight = gold & (lum > np.quantile(lum[gold], v)) & (y > np.quantile(gold_y, 0.23))
        if highlight.sum() > 8:
            rows.append(soften(moments(highlight, row_rgb(rgb, highlight, q)), w, h, extend, 0.91))
    ys, xs = np.nonzero(pupil)
    # The lateral contrast detector measures the sides and the rounded foot;
    # the dark central cap merges into the iris shadow above the two sides.
    pu_x = np.median(xs)
    pu_h = ys.max() - ys.min() + 1
    pu_w = xs.max() - xs.min() + 1
    top = ys.min() - 0.61 * pu_h
    bot = ys.max() + 0.9
    center = (pu_x + 0.5, (top + bot) / 2)
    darkrow = painted(
        "ellipse", center, pu_w * 0.50, (bot - top) * 0.50, 0, (w, h), row_rgb(rgb, pupil, 0.12)
    )
    rows.append(darkrow)
    core = (abs(x - center[0]) < pu_w * 0.24) & (y > center[1] + pu_h * 0.04) & (y < bot - pu_h * 0.15)
    if core.any():
        rows.append(
            soften(
                painted(
                    "ellipse",
                    (center[0], center[1] + pu_h * 0.19),
                    pu_w * 0.36,
                    pu_h * 0.37,
                    0,
                    (w, h),
                    row_rgb(rgb, core, 0.68),
                ),
                w,
                h,
                1.17,
                1.0,
            )
        )
    for row in warm:
        if row["color"][0] > 0.76 and min(row["color"][:3]) > 0.64 and row.get("kind") == "ellipse":
            rows.append(row)
    # Trace the blue reflection in the top half, where the border stays dark.
    ys, xs = np.nonzero(body)
    ir_top = np.quantile(ys, 0.025)
    ir_bottom = np.quantile(ys, 0.98)
    blue = (
        body
        & (y < ir_top + 0.49 * (ir_bottom - ir_top))
        & (bb > rr + 0.065)
        & (bb > 0.32)
        & (lum > 0.224)
    )
    glows = []
    for by, bx in sorted(components(blue, 5), key=lambda item: -len(item[0])):
        mask = np.zeros_like(body)
        mask[by, bx] = 1
        if len(bx) < 0.008 * body.sum():
            continue
        glows.append(soften(moments(mask, row_rgb(rgb, mask, 0.85)), w, h, 1.33, 0.70))
    insert = lens_index
    glows = glows[: max(0, min(2, slots - len(rows)))]
    rows[insert:insert] = glows
    rows = orbital_finish(rows, rgb, under, body, insert + len(glows), slots)
    return polish(rows, rgb, under, body)


def refit_measured_eyes(model, source, pair, notes):
    if len(pair) != 2 or not notes:
        return model, notes
    target = reference(source, 620)
    h, w = target.shape[:2]
    for note in notes:
        if not note.get("retained"):
            continue
        i = note["eye"]
        cx, cy, rx, ry, _ = pair[i]
        l = max(0, round((cx - rx * 1.39) * w))
        r = min(w, round((cx + rx * 1.39) * w))
        t = max(0, round((cy - ry * 1.39) * h))
        b = min(h, round((cy + ry * 0.94) * h))
        box = (l, t, r, b)
        if min(r - l, b - t) < 24:
            continue
        own = set()
        for j, row in enumerate(model["splats"]):
            if row.get("region_fit") != "eye aperture":
                continue
            mx, my = row["pos"]
            py = 1 - my
            nearest = min(
                range(2),
                key=lambda k: (
                    ((mx - pair[k][0]) / pair[k][2]) ** 2 + ((py - pair[k][1]) / pair[k][3]) ** 2
                ),
            )
            if i == nearest and abs(mx - cx) < 1.45 * rx and abs(py - cy) < 1.4 * ry:
                own.add(j)
        if not 15 <= len(own) <= 24:
            continue
        others = [row for j, row in enumerate(model["splats"]) if j not in own]
        under = compose({**model, "splats": others}, w, h)[t:b, l:r, :3]
        rgb = target[t:b, l:r, :3]
        masks = get_layers(rgb, (cx * w - l, cy * h - t, rx * w, ry * h))
        if masks is None:
            continue
        program = pigments(rgb, under, masks, len(own))
        if program is None or len(program) != len(own):
            continue
        from illustration_parts import local_row

        old_rows = [local_row(model["splats"][j], box, (w, h)) for j in sorted(own)]
        body = masks[0]
        program = blend_corners(program, old_rows, under, rgb, body)
        rows = [{**full_row(row, box, (w, h)), "region_fit": "measured eye"} for row in program]
        test = quantize({**model, "splats": others + rows})
        if len(test["splats"]) != len(model["splats"]):
            continue
        orig = compose(model, w, h)[..., :3]
        new = compose(test, w, h)[..., :3]
        before = np.mean(abs(rgb - orig[t:b, l:r]))
        after = np.mean(abs(rgb - new[t:b, l:r]))
        drift = abs(new - orig)
        outside = (drift.sum() - drift[t:b, l:r].sum()) / (3 * w * h)
        note["measured_eye_error_ratio"] = round(float(after / max(1.0e-7, before)), 4)
        if after <= before * 1.015 and outside < 0.00045:
            model = test
            note.update(measured_materials=True, material_controls=len(rows))
    return model, notes
