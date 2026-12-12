# SPDX-License-Identifier: MPL-2.0
"""Reconnect a fragmented native mark where the original contains a continuous ink ridge."""

import math
import numpy as np
from illustration_fit import reference, visible, remove_costs, weights
from illustration_detail import painted
from illustration_seams import edge_context, paint_cost
from low_count import unpack_row
from native_layers import compose, quantize


def at(field, point):
    a = np.asarray(point, float) - 0.5
    x, y = np.moveaxis(a, -1, 0)
    x = np.clip(x, 0, field.shape[1] - 1.001)
    y = np.clip(y, 0, field.shape[0] - 1.001)
    i = x.astype(int)
    j = y.astype(int)
    dx = x - i
    dy = y - j
    return (
        (1 - dx) * (1 - dy) * field[j, i]
        + dx * (1 - dy) * field[j, i + 1]
        + (1 - dx) * dy * field[j + 1, i]
        + dx * dy * field[j + 1, i + 1]
    )


def follow(field, center, tangent, length, width):
    step = 1.35
    reach = max(2.5, min(7.0, width * 1.6 + 1.65))

    def peak(point, direction, offsets):
        normal = np.array([-direction[1], direction[0]])
        sites = point + offsets[:, None] * normal
        mid = at(field, sites)
        l = at(field, sites - reach * normal)
        r = at(field, sites + reach * normal)
        strength = np.minimum(l, r) - mid
        best = np.argmax(strength - 0.022 * np.abs(offsets))
        return sites[best], strength[best]

    c, good = peak(center, tangent, np.linspace(-max(3, width), max(3, width), 17))
    if good < 0.051:
        return None
    paths = []
    for sign in (-1, 1):
        pt = c
        vec = sign * tangent
        points = []
        miss = 0
        for _ in range(round(min(175, max(length * 5.0, field.shape[1] * 0.11)) / step)):
            loc, val = peak(pt + step * vec, vec, np.linspace(-1.05, 1.05, 9))
            if np.any(loc < 2) or np.any(loc > np.array(field.shape[::-1]) - 2):
                break
            if val < 0.023:
                miss += 1
            else:
                miss = 0
            if miss >= 3:
                break
            v = loc - pt
            unit = v / np.linalg.norm(v)
            vec = 0.65 * vec + 0.35 * unit
            vec /= np.linalg.norm(vec)
            pt = loc
            points.append((loc, val))
        while points and points[-1][1] < 0.028:
            points.pop()
        paths.append(points)
    data = paths[0][::-1] + [(c, good)] + paths[1]
    if len(data) * step < max(length * 1.38, 11.0) or np.mean([q[1] for q in data]) < 0.073:
        return None
    return np.array([p for p, _ in data]), np.array([val for _, val in data])


def make_arc(points, field, rgb, dims, n):
    dist = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
    sections = np.linspace(0, dist[-1], n + 1)
    rows = []
    for u, v in zip(sections[:-1], sections[1:]):
        mask = (dist >= u - 1.1) & (dist <= v + 1.1)
        path = points[mask]
        if len(path) < 3:
            continue
        delta = path[-1] - path[0]
        size = np.linalg.norm(delta)
        if size < 3:
            continue
        axis = delta / size
        normal = np.array([-axis[1], axis[0]])
        mid = (path[0] + path[-1]) * 0.5
        mid += normal * np.median((path - mid) @ normal)
        offsets = np.arange(-6, 6.01, 0.40)
        pix = at(field, path[:, None, :] + offsets[None, :, None] * normal)
        avg = np.quantile(pix, 0.5, axis=0)
        ind = np.argmin(abs(offsets))
        high = (min(np.median(avg[:3]), np.median(avg[-3:])) - avg[ind]) * 0.56 + avg[ind]
        lo = hi = ind
        while lo > 0 and avg[lo - 1] < high:
            lo -= 1
        while hi < len(avg) - 1 and avg[hi + 1] < high:
            hi += 1
        rad = np.clip((offsets[hi] - offsets[lo] + 0.4) * 0.60, 0.53, 4.2)
        coords = np.clip(path.astype(int), [0, 0], np.array(dims) - 1)
        col = np.quantile(rgb[coords[:, 1], coords[:, 0]], 0.39, axis=0)
        rows.append(
            painted("ellipse", mid, size * 0.58, rad, -math.atan2(delta[1], delta[0]), dims, col)
        )
    return rows


def join_marks(model, src, pair):
    if len(pair) != 2 or src.getchannel("A").getextrema() != (255, 255):
        return model, {}
    target = reference(src, 700)
    rgb = target[..., :3]
    h, w = rgb.shape[:2]
    dims = (w, h)
    field = rgb @ np.array([0.27, 0.54, 0.19])
    seeds = []
    for i, row in enumerate(model["splats"]):
        if (
            row.get("feature")
            or row.get("ink_group")
            or row.get("region_fit")
            in ("measured eye", "eye aperture", "hair fringe", "strand highlight")
        ):
            continue
        p = np.array(unpack_row(row, w, h))
        rx, ry = np.exp(p[2:4])
        long, short = max(rx, ry), min(rx, ry)
        if (
            not 5.0 < long / short
            or not 0.30 <= short <= 3.6
            or not 0.006 * min(w, h) <= 2 * long <= min(w, h) * 0.135
        ):
            continue
        axis = (
            np.array([math.cos(p[4]), -math.sin(p[4])])
            if rx >= ry
            else np.array([math.sin(p[4]), math.cos(p[4])])
        )
        path = follow(field, p[:2], axis, long * 2, short * 2)
        if path is not None:
            seeds.append((i, path[0], path[1]))
    if not seeds:
        return model, {}
    current = model
    done = []
    # Find the same source mark again after each budget exchange.
    seeds = [(model["splats"][i], p, lg) for i, p, lg in seeds]
    for old, path, sg in sorted(seeds, key=lambda q: -q[2].sum())[:5]:
        rows = current["splats"]
        idx = next((j for j, row in enumerate(rows) if row == old), None)
        if idx is None:
            continue
        l, t = np.maximum(0, np.floor(path.min(0) - 8).astype(int))
        r, b = np.minimum(dims, np.ceil(path.max(0) + 9).astype(int))
        reg = np.s_[t:b, l:r]
        canvas = compose(current, w, h)
        support = edge_context(rgb[reg])
        priority = np.ones((b - t, r - l))
        start = paint_cost(rgb[reg], canvas[reg][..., :3], support, priority)
        base = {**current, "splats": rows[:idx] + rows[idx + 1 :]}
        low = reference(src, 242)
        hh, ww = low.shape[:2]
        fr, change = visible(base, (ww, hh))
        costs = remove_costs(low, weights(low), fr, change)
        y, x = np.mgrid[:hh, :ww] + 0.5
        protect = np.zeros((hh, ww), bool)
        for cx, cy, dx, dy, _ in pair:
            protect |= ((x / ww - cx) / (dx * 1.03)) ** 2 + ((y / hh - cy) / (dy * 0.85)) ** 2 < 1
        donors = []
        for j, row in enumerate(base["splats"]):
            if (
                row.get("feature")
                or row.get("ink_group")
                or row.get("region_fit")
                in (
                    "measured eye",
                    "eye aperture",
                    "strand highlight",
                    "hair fringe",
                    "skin wash",
                    "connected stroke",
                )
            ):
                continue
            if change[j]:
                area, d = change[j]
                strength = abs(d[..., :3]).sum(2)
                if np.sum(strength * protect[area]) > 0.19:
                    continue
            mass = float(strength.sum()) if change[j] else 0.0
            donors.append((costs[j] + 0.71 * mass, j))
        best = None
        for n in (2, 3, 4):
            arcs = make_arc(path, field, rgb, dims, n)
            needs = len(arcs) - 1
            if needs < 0 or needs > len(donors):
                continue
            retire = {j for _, j in sorted(donors)[:needs]}
            stay = [q for j, q in enumerate(base["splats"]) if j not in retire]
            trial = quantize(
                {
                    **model,
                    "splats": stay + [{**row, "region_fit": "connected stroke"} for row in arcs],
                }
            )
            frame = compose(trial, w, h)
            loss = paint_cost(rgb[reg], frame[reg][..., :3], support, priority)
            before = np.mean(abs(canvas[reg][..., :3] - rgb[reg]))
            after = np.mean(abs(frame[reg][..., :3] - rgb[reg]))
            drift = np.mean(abs(frame[..., :3] - canvas[..., :3]))
            if loss < start * 0.979 and after < before and drift < 0.00145:
                merit = loss / start + 45 * drift
                if best is None or merit < best[0]:
                    best = merit, trial, len(arcs), float(loss / start)
        if best:
            current = best[1]
            done.append(
                {
                    "segments": best[2],
                    "relative_cost": best[3],
                    "extent": float(np.linalg.norm(path[-1] - path[0]) / w),
                }
            )
    return current, {"paths": done} if done else {}
