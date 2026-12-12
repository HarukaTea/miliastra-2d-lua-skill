# SPDX-License-Identifier: MPL-2.0
"""Restore small closed marks in their measured surrounding paint."""

import math
import numpy as np
from PIL import Image, ImageFilter
from curve_caps import dominant_colors, ellipse_geometry, optimise
from flat_seed import components
from native_layers import compose, precise_patch, quantize, solid_row


def grow(mask, r):
    return (
        np.asarray(
            Image.fromarray(np.uint8(mask) * 255).filter(
                ImageFilter.MaxFilter(2 * r + 1)
            )
        )
        > 0
    )


def isolated(target):
    h, w = target.shape[:2]
    a = target[..., 3]
    rgb = target[..., :3] / np.maximum(a[..., None], 1e-7)
    palette = dominant_colors(rgb, a > 0.96)
    marks = []
    for col in palette:
        near = (a > 0.78) & (np.linalg.norm(rgb - col, axis=2) < 0.18)
        for py, px in components(near, max(4, round(w * h * 0.00016))):
            if len(px) > 0.028 * w * h or max(np.ptp(px), np.ptp(py)) > max(
                12, 0.26 * max(w, h)
            ):
                continue
            x0, x1 = int(px.min()), int(px.max()) + 1
            y0, y1 = int(py.min()), int(py.max()) + 1
            pad = max(3, round(0.023 * max(w, h)))
            if not (x0 > pad and y0 > pad and x1 + pad < w and y1 + pad < h):
                continue
            local = np.zeros((y1 - y0 + 2 * pad, x1 - x0 + 2 * pad), bool)
            local[py - y0 + pad, px - x0 + pad] = True
            ring = grow(local, pad) & ~grow(local, max(1, pad // 3))
            sl = np.s_[y0 - pad : y1 + pad, x0 - pad : x1 + pad]
            surround = rgb[sl][ring]
            if len(surround) < 7 or np.mean(a[sl][ring] > 0.94) < 0.96:
                continue
            under = np.median(surround, axis=0)
            if (
                np.linalg.norm(under - col) < 0.32
                or np.mean(np.linalg.norm(surround - under, axis=1) < 0.16) < 0.79
            ):
                continue
            diff = under - col
            strength = np.clip(
                np.sum((under - rgb[sl]) * diff, axis=2) / np.dot(diff, diff), 0, 1
            )
            core = grow(local, 2) & (strength > 0.43)
            yy, xx = np.nonzero(core)
            if len(xx) < 4:
                continue
            coords = np.column_stack((xx + x0 - pad + 0.5, yy + y0 - pad + 0.5))
            bounds = (x0 - pad, y0 - pad, x1 + pad, y1 + pad)
            marks.append((coords, under, col, bounds))
    return marks


def section_seeds(points, n):
    base = ellipse_geometry(points)
    if n == 1:
        return [base]
    # Segment along the principal axis. Curved strokes retain independent
    # tangents for their head, bend and tail.
    x, y = points.T
    u = (x - base[0]) * np.cos(base[4]) - (y - base[1]) * np.sin(base[4])
    order = np.argsort(u)
    out = []
    for j in range(n):
        lo = max(0, int(len(points) * (j - 0.10) / n))
        hi = min(len(points), math.ceil(len(points) * (j + 1.10) / n))
        p = points[order[lo:hi]]
        if len(p) < 3:
            return []
        geom = ellipse_geometry(p)
        geom[2:4] = np.maximum(0.65, geom[2:4])
        out.append(geom)
    return out


def repair(model, target, budget, marks=None):
    h, w = target.shape[:2]
    marks = isolated(target) if marks is None else marks
    if not marks:
        return None
    frame = compose(model, w, h)

    def error(a, b):
        d = a - b
        return float(
            np.sum((d[..., :3] - 0.5 * d[..., 3:]) ** 2) + np.sum(d[..., 3] ** 2)
        )

    def weight(mark):
        _, _, _, (x0, y0, x1, y1) = mark
        return error(target[y0:y1, x0:x1], frame[y0:y1, x0:x1])

    order = sorted(marks, key=weight, reverse=True)
    edits = []
    current = model
    for points, under, ink, (x0, y0, x1, y1) in order[:12]:
        ref = target[y0:y1, x0:x1]
        old = error(ref, frame[y0:y1, x0:x1])
        if old < 0.18:
            continue
        region = (slice(x0, x1), slice(y0, y1))
        keep = []
        for row in current["splats"]:
            p = precise_patch(row, (w, h))
            if p is None:
                continue
            (sy, sx), k = p
            # Confine replacement to controls wholly enclosed by this mark.
            yy, xx = np.nonzero(k > 0.05)
            internal = (
                len(xx)
                and sx.start + xx.min() >= x0
                and sx.start + xx.max() < x1
                and sy.start + yy.min() >= y0
                and sy.start + yy.max() < y1
            )
            if not internal:
                keep.append(row)
        base = compose({**current, "splats": keep}, w, h)
        fixed = np.zeros_like(target)
        best = None
        clear = ellipse_geometry(points)
        clear[2:4] = clear[2:4] * 1.38 + 1.4
        allowance = budget - len(keep) - int(current["background"][3] > 0.001)
        for n in (1, 2, 3, 4):
            for cover in (False, True):
                if n + int(cover) > allowance:
                    continue
                geom = section_seeds(points, n)
                if not geom:
                    continue
                paints = ([under] if cover else []) + [ink] * n
                guesses = ([clear] if cover else []) + geom
                rows = optimise(
                    np.array(guesses), paints, base, fixed, target, region, passes=14
                )
                # A fitted ellipse must stay inside the window whose other
                # strokes were measured. The full-frame test covers its rim.
                add = [
                    {
                        **solid_row("ellipse", *r, (w, h)),
                        "color": [*(float(c) for c in col), 1.0],
                    }
                    for r, col in zip(rows, paints)
                ]
                cand = quantize({**current, "splats": keep + add})
                p = compose(cand, w, h)
                gain = old - error(ref, p[y0:y1, x0:x1])
                global_gain = error(target, frame) - error(target, p)
                if global_gain < 0.82 * gain or gain < max(0.09, 0.25 * old):
                    continue
                value = gain - min(0.50, 0.055 * old) * max(
                    0, len(cand["splats"]) - len(current["splats"])
                )
                if best is None or value > best[0]:
                    best = (
                        value,
                        cand,
                        p,
                        (
                            round(float(points[:, 0].mean()), 1),
                            round(float(points[:, 1].mean()), 1),
                            round(gain / old, 3),
                        ),
                    )
        if best is not None:
            _, current, frame, edit = best
            edits.append(edit)
    return (current, edits) if edits else None
