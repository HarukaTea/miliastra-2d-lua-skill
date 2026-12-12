# SPDX-License-Identifier: MPL-2.0
"""Fit paired round protrusions with occlusion-aware, continuous native ellipses."""

import numpy as np
from native_layers import compose, solid_row, quantize


def dominant_colors(rgb, mask):
    pixels = rgb[mask]
    if len(pixels) < 16:
        return []
    codes = np.minimum((pixels * 31.99).astype(int), 31) @ np.array([1024, 32, 1])
    labels, counts = np.unique(codes, return_counts=True)
    colors = []
    for i in np.argsort(-counts):
        if counts[i] < max(3, 0.006 * len(pixels)):
            break
        color = np.median(pixels[codes == labels[i]], axis=0)
        if all(np.linalg.norm(color - c) > 0.17 for c in colors):
            colors.append(color)
        if len(colors) >= 6:
            break
    return colors


def paired_cap(alpha):
    h, w = alpha.shape
    inside = alpha > 0.48
    top = np.argmax(inside, axis=0).astype(float)
    top[~inside.any(axis=0)] = h
    top = np.convolve(
        np.pad(top, (2, 2), mode="edge"), np.array([1, 2, 3, 2, 1]) / 9, mode="valid"
    )
    minima = [
        i
        for i in range(2, w - 2)
        if top[i] <= top[i - 1] and top[i] < top[i + 1] and top[i] < 0.28 * h
    ]
    pairs = []
    for a, b in zip(minima, minima[1:]):
        sep = b - a
        if sep < max(8, 0.105 * w) or sep > 0.58 * w:
            continue
        v = a + int(np.argmax(top[a : b + 1]))
        valley = top[v]
        depth = valley - max(top[a], top[b])
        if (
            depth < max(3, 0.13 * sep)
            or depth > 0.95 * sep
            or abs(top[a] - top[b]) > 0.36 * sep
        ):
            continue
        cut = round(valley + depth * 0.75)
        if cut > h * 0.49:
            continue
        left = a
        while left > 0 and top[left - 1] < cut:
            left -= 1
        right = b
        while right + 1 < w and top[right + 1] < cut:
            right += 1
        if (
            min(v - left, right - v) < 0.55 * sep
            or max(v - left, right - v) > 1.7 * sep
        ):
            continue
        if np.any(inside[:cut, : max(0, left - 2)]) or np.any(
            inside[:cut, min(w, right + 3) :]
        ):
            continue
        pairs.append((depth * sep, (left, a, v, b, right, cut)))
    return max(pairs, key=lambda pair: pair[0])[1] if pairs else None


def ellipse_geometry(points):
    x, y = points[:, 0], points[:, 1]
    cx, cy = x.mean(), y.mean()
    cov = np.cov(np.stack([x - cx, cy - y]), bias=True)
    values, axes = np.linalg.eigh(cov)
    return np.array(
        [
            cx,
            cy,
            max(1.0, 2 * np.sqrt(max(0.2, values[1]))),
            max(1.0, 2 * np.sqrt(max(0.2, values[0]))),
            np.arctan2(axes[1, 1], axes[0, 1]),
        ]
    )


def ellipse_k(row, xx, yy):
    x, y, hx, hy, a = row
    u = np.cos(a) * (xx - x) + np.sin(a) * (y - yy)
    v = -np.sin(a) * (xx - x) + np.cos(a) * (y - yy)
    q = (u / hx) ** 2 + (v / hy) ** 2
    length = 2 * np.sqrt((u / hx**2) ** 2 + (v / hy**2) ** 2) + 1e-6
    return np.clip(0.5 + (1 - q) / length, 0, 1)


def optimise(rows, colors, under, fixed, target, region, passes=35):
    xs, ys = region
    xx, yy = np.meshgrid(
        np.arange(xs.start, xs.stop) + 0.5, np.arange(ys.start, ys.stop) + 0.5
    )
    xx = xx.ravel()
    yy = yy.ravel()
    fixed = fixed[ys, xs].reshape(-1, 4).astype(np.float64)
    target = target[ys, xs].reshape(-1, 4).astype(np.float64)
    # RGB on grey + the independent alpha channel measures contour spill on
    # either backdrop. A sharp detail and a transparent pixel both count.
    under = under[ys, xs].reshape(-1, 4).astype(np.float64)
    for image in (under, fixed, target):
        image[:, :3] -= 0.5 * image[:, 3:]
        image[:, 3] *= 1.12
    after = 1 - fixed[:, 3] / 1.12
    colors = np.array([[*(np.array(c) - 0.5), 1.12] for c in colors])

    def draw(params, derivatives):
        base = under.copy()
        tape = []
        for row, color in zip(params, colors):
            k = ellipse_k(row, xx, yy)
            if derivatives:
                tape.append((k, color - base))
            base += k[:, None] * (color - base)
        return fixed + after[:, None] * base, tape

    def cost(error):
        return (error * error).sum()

    # Damped Gauss-Newton. Each ellipse's derivative is evaluated at its
    # own rim and multiplied by the transmission of the paint in front.
    damping = 0.002
    for _ in range(passes):
        image, tape = draw(rows, True)
        res = target - image
        old = cost(res)
        columns = []
        through = after.copy()
        for i in reversed(range(len(rows))):
            row = rows[i]
            k, delta = tape[i]
            factor = delta * through[:, None]
            steps = (0.16, 0.16, 0.16, 0.16, 0.16 / max(row[2:4]))
            local = []
            for j, step in enumerate(steps):
                minus = row.copy()
                plus = row.copy()
                minus[j] -= step
                plus[j] += step
                dk = (ellipse_k(plus, xx, yy) - ellipse_k(minus, xx, yy)) / (2 * step)
                local.append((factor * dk[:, None]).ravel())
            columns.append(local)
            through *= 1 - k
        J = np.stack([c for group in reversed(columns) for c in group], axis=0)
        lhs = J @ J.T
        rhs = J @ res.ravel()
        diag = np.maximum(np.diag(lhs), 0.02)
        move = np.linalg.solve(lhs + np.diag(diag * damping + 0.0001), rhs).reshape(
            -1, 5
        )
        move[:, :4] = np.clip(move[:, :4], -3.0, 3.0)
        move[:, 4] = np.clip(move[:, 4], -0.18, 0.18)
        accepted = False
        for factor in (1.0, 0.5, 0.25, 0.08):
            next_rows = rows + factor * move
            next_rows[:, 2:4] = np.maximum(0.5, next_rows[:, 2:4])
            if cost(target - draw(next_rows, False)[0]) < old - 1.0e-6:
                rows = next_rows
                accepted = True
                break
        damping = max(0.0001, damping * 0.75) if accepted else min(100.0, damping * 4.0)
        if not accepted and damping >= 1.0:
            break
    return rows


def cap_model(model, target):
    h, w = target.shape[:2]
    alpha = target[..., 3]
    section = paired_cap(alpha)
    if section is None or model["background"][3] > 0.01:
        return
    left, a, valley, b, right, cut = section
    y, x = np.indices((h, w))
    rgb = target[..., :3] / np.maximum(0.001, alpha[..., None])
    visible = (alpha > 0.90) & (y < cut) & (x >= left - 2) & (x <= right + 2)
    colors = dominant_colors(rgb, visible)
    if len(colors) < 2:
        return
    rim = visible & (
        (np.roll(alpha, 2, axis=1) < 0.55)
        | (np.roll(alpha, -2, axis=1) < 0.55)
        | (np.roll(alpha, 2, axis=0) < 0.55)
    )
    if rim.sum() < 8:
        return
    edge = min(
        colors, key=lambda c: float(np.mean(np.linalg.norm(rgb[rim] - c, axis=1)))
    )
    options = [c for c in colors if np.linalg.norm(c - edge) > 0.25]
    if not options:
        return
    centre = max(
        options,
        key=lambda c: int((visible & (np.linalg.norm(rgb - c, axis=2) < 0.12)).sum()),
    )
    light = visible & (np.linalg.norm(rgb - centre, axis=2) < 0.17)
    if light.sum() < 0.12 * visible.sum():
        return
    # Determine the join from the last row containing a broad patch of the
    # interior paint. It must occur near the two protrusions.
    width_by_row = (
        (np.linalg.norm(rgb - centre, axis=2) < 0.15)
        & (alpha > 0.85)
        & (x >= left)
        & (x <= right)
    ).sum(1)
    good = np.flatnonzero(
        (np.arange(h) < min(h, cut + round(0.23 * (b - a))))
        & (width_by_row > max(4, 0.16 * (right - left)))
    )
    if not len(good):
        return
    join = int(good[-1]) + 1
    if abs(join - cut) > 0.32 * (b - a):
        return
    keep = []
    removed = []
    for row in model["splats"]:
        px, py = row["pos"][0] * w, (1 - row["pos"][1]) * h
        if left - 4 < px < right + 4 and py < join - 1:
            removed.append(row)
        else:
            keep.append(row)
    if len(removed) < 6:
        return
    geometry = []
    inks = []
    dx = b - a
    for side, tip, sign in ((x <= valley, a, -1), (x > valley, b, 1)):
        body = visible & side
        if body.sum() < 10:
            return
        yy, xx = np.nonzero(body)
        p = ellipse_geometry(np.column_stack((xx + 0.5, yy + 0.5)))
        p[0] = 0.55 * p[0] + 0.45 * tip
        p[1] = 0.55 * p[1] + 0.45 * (np.min(yy) + join) * 0.5
        geometry.append(p)
        inks.append(edge)
    geometry.append(
        np.array([valley, join - 5, max(3.0, 0.40 * dx), max(3.0, 0.29 * dx), 0.0])
    )
    inks.append(edge)
    for p in geometry[:2]:
        q = p.copy()
        q[2:4] *= 0.76
        geometry.append(q)
        inks.append(centre)
    geometry.append(
        np.array([valley, join - 5, max(3.0, 0.40 * dx), max(3.0, 0.17 * dx), 0.0])
    )
    inks.append(centre)
    for accent in colors:
        if (
            np.linalg.norm(accent - edge) < 0.30
            or np.linalg.norm(accent - centre) < 0.16
        ):
            continue
        for side in (x <= valley, x > valley):
            m = visible & side & (np.linalg.norm(rgb - accent, axis=2) < 0.055)
            yy, xx = np.nonzero(m)
            if (
                len(xx) < max(6, 0.012 * visible.sum())
                or len(xx) > 0.23 * visible.sum()
            ):
                continue
            p = ellipse_geometry(np.column_stack((xx + 0.5, yy + 0.5)))
            if p[2] / p[3] > 7 or p[2] < 1.6:
                continue
            geometry.append(p)
            inks.append(accent)
    if len(geometry) > len(removed):
        return
    region = (
        slice(max(0, left - 7), min(w, right + 8)),
        slice(0, min(h, join + round(0.48 * dx))),
    )
    best = None
    for place in sorted({0, len(keep) // 3, 2 * len(keep) // 3, len(keep)}):
        under = compose({**model, "splats": keep[:place]}, w, h)
        over = compose({**model, "splats": keep[place:]}, w, h)
        rows = optimise(np.array(geometry), inks, under, over, target, region)
        cap = [
            {
                **solid_row("ellipse", *r, (w, h)),
                "curve_layer": True,
                "color": [*(float(c) for c in color), 1.0],
            }
            for r, color in zip(rows, inks)
        ]
        candidate = quantize({**model, "splats": keep[:place] + cap + keep[place:]})
        err = compose(candidate, w, h) - target
        cost = float(
            np.sum((err[..., :3] - 0.5 * err[..., 3:]) ** 2)
            + 1.25 * np.sum(err[..., 3] ** 2)
        )
        if best is None or cost < best[0]:
            best = (
                cost,
                candidate,
                dict(
                    removed=len(removed),
                    drawn=len(cap),
                    join=join,
                    box=[left, 0, right + 1, join],
                    fit_colors=len(set(tuple(c) for c in inks)),
                    insertion=place,
                ),
            )
    return best[1:]
