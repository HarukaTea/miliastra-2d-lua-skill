# SPDX-License-Identifier: MPL-2.0
"""Measure continuous silhouette displacement and lost internal contrast at display size."""

import numpy as np
from display_polish import at_display_size
from micro_detail import scaled_view


def crossings(alpha, level=0.5):
    # Locate the level crossing between pixel centres, including edges that
    # touch the canvas. Raster stair steps do not quantize the coordinates.
    field = np.pad(alpha, 1)
    points = []
    for axis in (0, 1):
        data = field.T if axis == 1 else field
        a, b = data[:-1], data[1:]
        y, x = np.nonzero((a >= level) != (b >= level))
        if not len(y):
            continue
        frac = (level - a[y, x]) / (b[y, x] - a[y, x])
        pairs = np.column_stack((x - 0.5, y - 0.5 + frac))
        points.append(pairs[:, ::-1] if axis == 1 else pairs)
    return (
        np.vstack(points).astype(np.float32) if points else np.empty((0, 2), np.float32)
    )


def nearest(source, other):
    # Adjacent grid buckets contain the true nearest point whenever its
    # distance is below a cell width. Fall back to the complete set otherwise.
    size = 6.0
    cells = np.floor(other / size).astype(int)
    groups = {}
    for i, c in enumerate(cells):
        groups.setdefault(tuple(c), []).append(i)
    local = {}
    for i, c in enumerate(np.floor(source / size).astype(int)):
        local.setdefault(tuple(c), []).append(i)
    values = np.empty(len(source), np.float32)
    for (x, y), idx in local.items():
        near = [
            i
            for xx in (x - 1, x, x + 1)
            for yy in (y - 1, y, y + 1)
            for i in groups.get((xx, yy), ())
        ]
        pts = source[idx]

        def measure(a, b):
            return np.sqrt(
                np.min(np.sum((a[:, None, :] - b[None, :, :]) ** 2, axis=2), axis=1)
            )

        distance = measure(pts, other[near]) if near else np.full(len(idx), np.inf)
        far = np.flatnonzero(distance >= size)
        for j in range(0, len(far), 32):
            batch = far[j : j + 32]
            distance[batch] = measure(pts[batch], other)
        values[idx] = distance
    return values


def compare(reference, drawn):
    a, b = crossings(reference[..., 3]), crossings(drawn[..., 3])
    contour = {
        "source_crossings": len(a),
        "drawn_crossings": len(b),
        "p95_pixels": None,
        "mean_pixels": None,
    }
    if len(a) and len(b):
        distance = np.r_[nearest(a, b), nearest(b, a)]
        contour.update(
            p95_pixels=float(np.percentile(distance, 95)),
            mean_pixels=float(distance.mean()),
        )
    target = reference[..., :3] + 0.5 * (1 - reference[..., 3:])
    result = drawn[..., :3] + 0.5 * (1 - drawn[..., 3:])
    retained = []
    signals = []
    for axis in (0, 1):
        for stride in (1, 2):
            lo, hi = [slice(None)] * 2, [slice(None)] * 2
            lo[axis], hi[axis] = slice(stride, None), slice(None, -stride)
            lo, hi = tuple(lo), tuple(hi)
            delta = target[lo] - target[hi]
            ink = result[lo] - result[hi]
            strong = (
                np.minimum(reference[lo][..., 3], reference[hi][..., 3]) > 0.94
            ) & (np.max(abs(delta), axis=2) > 0.10)
            if not strong.any():
                continue
            d = delta[strong]
            energy = np.sum(d * d, axis=1)
            retained.append(np.clip(np.sum(d * ink[strong], axis=1) / energy, 0, 1))
            signals.append(np.sqrt(energy))
    pairs = sum(map(len, retained))
    detail = {
        "source_pairs": pairs,
        "retained_contrast": None,
        "below_half_fraction": None,
    }
    if pairs:
        r = np.concatenate(retained)
        weights = np.concatenate(signals)
        detail.update(
            retained_contrast=float(np.average(r, weights=weights)),
            below_half_fraction=float(np.mean(r < 0.5)),
        )
    return {"silhouette": contour, "inner_contrast": detail}


def display_detail(target, model, width):
    h, w = target.shape[:2]
    result = {}
    for sw in sorted({width, width * 2}):
        hh = max(1, round(h * sw / w))
        if model.get("pixel_grid") == [w, h] and sw % w == 0:
            source = np.repeat(np.repeat(target, sw // w, axis=0), sw // w, axis=1)
        else:
            source = scaled_view(target, sw)
        result[str(sw)] = compare(source, at_display_size(model, sw, hh))
    return result
