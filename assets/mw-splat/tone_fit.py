# SPDX-License-Identifier: MPL-2.0
"""Fit bounded native paint colours to visible pixels and original contrast at three scales."""

import numpy as np
from compact_native import frame_row
from display_polish import at_display_size
from micro_detail import edge_strength, scaled_view
from native_layers import precise_patch, quantize


def visible_basis(model, width, height):
    rows = model["splats"]
    basis = np.zeros((height, width, len(rows)), np.float32)
    transmission = np.ones((height, width), np.float32)
    factor = width / (model["aspect_ratio"] * height)
    for i in reversed(range(len(rows))):
        row = rows[i]
        patch = precise_patch(frame_row(row, factor), (width, height))
        if patch is None:
            continue
        roi, k = patch
        alpha = k * row["color"][3]
        basis[roi + (i,)] = transmission[roi] * alpha
        transmission[roi] *= 1 - alpha
    bg = at_display_size({**model, "splats": []}, width, height)
    background = bg[..., :3] * transmission[..., None]
    alpha = 1.0 - transmission * (1.0 - bg[..., 3])
    return basis, background, alpha


def equations(matrix, desired, weights):
    n = matrix.shape[-1]
    a = np.ascontiguousarray(matrix.reshape(-1, n))
    weighted = np.ascontiguousarray(a * weights.reshape(-1, 1))
    return weighted.T @ a, weighted.T @ np.ascontiguousarray(desired.reshape(-1, 3))


def solve_inks(gram, right, original):
    diag = np.diag(gram).copy()
    anchor = np.maximum(0.04, 0.008 * diag)
    g = gram.astype(np.float64)
    g.flat[:: len(diag) + 1] += anchor
    rhs = right.astype(np.float64) + anchor[:, None] * original
    color = np.clip(np.linalg.solve(g, rhs), 0, 1)
    for _ in range(14):
        previous = color.copy()
        for i in range(len(color)):
            color[i] = np.clip(color[i] + (rhs[i] - g[i] @ color) / g[i, i], 0, 1)
        if np.max(abs(color - previous)) < 1.0e-5:
            break
    return color


def tune_paint(model, target, focus, display):
    h, w = target.shape[:2]
    n = len(model["splats"])
    if not n or n > 384:
        return
    widths = {}
    for sw, importance in ((w, 0.8), (display, 1.15), (2 * display, 1.3)):
        sw = min(sw, max(2, round(w * 192 / max(h, w))))
        widths[sw] = widths.get(sw, 0.0) + importance
    gram = [np.zeros((n, n), np.float64) for _ in range(2)]
    rhs = [np.zeros((n, 3), np.float64) for _ in range(2)]
    for sw, importance in widths.items():
        ref = target if sw == w else scaled_view(target, sw)
        priority = focus if sw == w else scaled_view(focus[..., None], sw)[..., 0]
        basis, bg, alpha = visible_basis(model, sw, ref.shape[0])
        desired = ref[..., :3] + 0.5 * (alpha - ref[..., 3])[..., None] - bg
        factor = importance * (w * h / ref[..., 3].size)
        weight = (
            factor
            * (
                0.58
                + 0.9 * ref[..., 3]
                + 0.65 * np.minimum(1.0, 4 * edge_strength(ref))
            )
            * (1 + 2 * priority)
        )
        g, b = equations(basis, desired, weight)
        gram[0] += g
        rhs[0] += b
        for axis in (0, 1):
            for stride in (1, 2):
                lo = [slice(None)] * 2
                hi = lo.copy()
                lo[axis] = slice(None, -stride)
                hi[axis] = slice(stride, None)
                lo, hi = tuple(lo), tuple(hi)
                contrast = np.max(abs(ref[lo][..., :3] - ref[hi][..., :3]), axis=2)
                inside = np.minimum(ref[lo][..., 3], ref[hi][..., 3]) > 0.93
                weights = (
                    0.14 + inside * (0.6 + 4.0 * np.minimum(1.0, 3.5 * contrast))
                ) * (0.75 if stride == 2 else 1.0)
                g, b = equations(
                    basis[hi] - basis[lo],
                    desired[hi] - desired[lo],
                    weights * np.minimum(weight[hi], weight[lo]),
                )
                gram[1] += g
                rhs[1] += b
    old = np.asarray(
        [np.asarray(row["color"][:3]) / row["color"][3] for row in model["splats"]],
        np.float64,
    )
    for gradient in (0.25, 1.0, 3.0):
        color = solve_inks(
            gram[0] + gradient * gram[1], rhs[0] + gradient * rhs[1], old
        )
        for fraction in (0.35, 0.7, 1.0):
            rgb = old + fraction * (color - old)
            rows = [
                {**r, "color": [*map(float, t * r["color"][3]), r["color"][3]]}
                for r, t in zip(model["splats"], rgb)
            ]
            yield (
                quantize({**model, "splats": rows}),
                {"gradient_weight": gradient, "fraction": fraction},
            )
