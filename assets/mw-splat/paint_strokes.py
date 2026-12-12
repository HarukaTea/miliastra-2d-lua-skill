# SPDX-License-Identifier: MPL-2.0
"""Fit short oriented strokes to source-supported colour residuals inside a sprite."""

from functools import lru_cache
import numpy as np

from compact_native import View, frame_row
from fit_edges import interior_focus
from multiscale_fit import fit_display_views
from native_layers import precise_patch, solid_row, quantize
from settle_tips import Boundary


@lru_cache(maxsize=1)
def brush_bank():
    radius = 12
    side = 2 * radius + 1
    dims = (side, side)
    stamps = []
    geometries = []
    for length, thickness in (
        (1.25, 0.75),
        (2.6, 0.72),
        (4.8, 0.82),
        (7.6, 0.86),
        (11.4, 0.96),
        (3.5, 1.4),
        (6.4, 1.7),
        (3.0, 2.1),
    ):
        for angle in np.arange(8) * np.pi / 8:
            for kind in ("rectangle", "ellipse"):
                geom = (kind, length, thickness, float(angle))
                row = solid_row(
                    kind, radius + 0.5, radius + 0.5, length, thickness, angle, dims
                )
                region, k = precise_patch(row, dims)
                stamp = np.zeros((side, side), np.float32)
                stamp[region] = k
                stamps.append(stamp.ravel())
                geometries.append(geom)
    kernels = np.ascontiguousarray(stamps, dtype=np.float32)
    return radius, geometries, kernels, kernels**2


def centres(error):
    h, w = error.shape
    # Peaks from separate small tiles keep the search from clustering around a
    # single high-contrast edge. Each chosen centre has at least one interior pixel.
    block = max(3, round(min(h, w) / 16))
    padded = np.pad(error, ((0, (-h) % block), (0, (-w) % block)))
    blocks = padded.reshape(
        padded.shape[0] // block, block, padded.shape[1] // block, block
    )
    blocks = blocks.transpose(0, 2, 1, 3).reshape(-1, block**2)
    at = np.argmax(blocks, axis=1)
    strength = blocks[np.arange(len(at)), at]
    ncols = padded.shape[1] // block
    selected = np.argsort(-strength)[:36]
    selected = selected[strength[selected] > 0.012]
    return (
        (selected // ncols) * block + at[selected] // block,
        (selected % ncols) * block + at[selected] % block,
    )


def proposals(reference, screen, weight, priority, *, bank=None, per_center=None):
    h, w = weight.shape
    radius, geometries, kernels, square = brush_bank() if bank is None else bank
    rgb = screen[..., :3] - 0.5 * screen[..., 3:]
    residual = reference[..., :3] - 0.5 * reference[..., 3:] - rgb
    solid = reference[..., 3] > 0.96
    y, x = centres(np.max(abs(residual), axis=2) * priority * solid)
    if not len(x):
        return []
    side = 2 * radius + 1
    strength = (residual * rgb).sum(2)
    opacity = 1 - screen[..., 3]
    desired_alpha = reference[..., 3] - screen[..., 3]
    linear = np.dstack(
        (
            weight[..., None] * residual,
            weight * strength,
            2 * weight * desired_alpha * opacity,
            ~solid,
        )
    )
    quadratic = np.dstack(
        (weight, weight[..., None] * rgb, weight * (rgb**2).sum(2), weight * opacity**2)
    )

    def patches(array):
        padded = np.pad(
            array.astype(np.float32), ((radius, radius), (radius, radius), (0, 0))
        )
        samples = np.stack(
            [padded[cy : cy + side, cx : cx + side] for cy, cx in zip(y, x)], axis=2
        )
        return np.ascontiguousarray(samples.reshape(side**2, -1))

    a = (kernels @ patches(linear)).reshape(len(geometries), len(x), -1)
    b = (square @ patches(quadratic)).reshape(len(geometries), len(x), -1)
    denom = np.maximum(b[..., 0:1], 1.0e-6)
    drive = a[..., :3] + b[..., 1:4]
    color = np.rint(np.clip(drive / denom + 0.5, 0, 1) * 255) / 255
    tone = color - 0.5
    gain = (
        (2 * drive * tone - denom * tone**2).sum(2)
        - 2 * a[..., 3]
        - b[..., 4]
        + 2.5 * (a[..., 4] - b[..., 5])
    )
    gain[a[..., 5] > 0.045 * kernels.sum(1)[:, None]] = -np.inf
    if per_center:
        top = np.argsort(-gain, axis=0)[:per_center]
        ix = (top * len(x) + np.arange(len(x))).ravel()
        picks = ix[np.argsort(-gain.ravel()[ix])]
    else:
        picks = np.argsort(-gain.ravel())
    rows = []
    for j in picks[:72]:
        ic, ip = divmod(int(j), len(x))
        if gain[ic, ip] < 0.004:
            break
        kind, length, thickness, ang = geometries[ic]
        row = solid_row(kind, x[ip] + 0.5, y[ip] + 0.5, length, thickness, ang, (w, h))
        rows.append({**row, "color": [*map(float, color[ic, ip]), 1.0]})
    return rows


def best_stroke(
    reference, frames, weight, priority, checker, ceiling_score, hole_limits
):
    width = reference.shape[1]
    for row in proposals(reference, frames[width], weight, priority, per_center=2):
        next_frames = {}
        for w, view in checker.views.items():
            canvas = frames[w].copy()
            patch = precise_patch(frame_row(row, view.factor), view.dims)
            if patch is not None:
                region, k = patch
                color = np.asarray(row["color"], np.float32)
                canvas[region] += k[..., None] * (color - canvas[region])
            next_frames[w] = canvas
        if checker.full_score(next_frames) >= ceiling_score - 1.0e-7:
            continue
        if any(
            np.count_nonzero(v.solid & (np.rint(next_frames[w][..., 3] * 255) < 230))
            > hole_limits[w]
            for w, v in checker.views.items()
        ):
            continue
        if checker.badness(checker.maps(next_frames))[1] <= 0.14495:
            return row, next_frames
    return None


def refine_strokes(model, reference, focus, display, ceiling, *, exchange=False):
    remaining = ceiling - len(model["splats"]) - int(model["background"][3] > 0.001)
    if remaining < 0 or (not remaining and not exchange):
        return
    checker = Boundary(reference, display, model, focus)
    frames = checker.frames(model)
    if checker.badness(checker.maps(frames))[1] > 0.145:
        return
    priority = 1 + 1.4 * interior_focus(reference) + 1.4 * focus
    weight = (0.8 + 1.2 * reference[..., 3]) * priority
    hole_limits = {
        w: int(np.count_nonzero(v.solid & (np.rint(frames[w][..., 3] * 255) < 230)))
        for w, v in checker.views.items()
    }
    original = len(model["splats"])
    for _ in range(remaining):
        accepted = best_stroke(
            reference,
            frames,
            weight,
            priority,
            checker,
            checker.full_score(frames),
            hole_limits,
        )
        if accepted is None:
            break
        row, frames = accepted
        model = {**model, "splats": [*model["splats"], row]}
        yield model
    if not exchange:
        return
    for _ in range(min(60, max(1, round(original * 0.3)))):
        if not original:
            break
        score = checker.full_score(frames)
        tape = {w: v.removals(model, effects=True) for w, v in checker.views.items()}
        costs = sum(item[0] for item in tape.values())
        accepted = None
        for i in np.argsort(costs[:original])[:5]:
            cut = {}
            for w, (_, screen, effects) in tape.items():
                canvas = screen.copy()
                if effects[i] is not None:
                    region, effect = effects[i]
                    canvas[region] -= effect
                cut[w] = canvas
            accepted = best_stroke(
                reference, cut, weight, priority, checker, score, hole_limits
            )
            if accepted is not None:
                break
        if accepted is None:
            break
        row, frames = accepted
        rows = model["splats"]
        model = {**model, "splats": [*rows[:i], *rows[i + 1 :], row]}
        original -= 1
        yield model


def refit_inner_geometry(model, reference, focus, display):
    """Let hidden/interior ink move farther than layers responsible for the silhouette."""
    h, w = reference.shape[:2]
    v = View(reference, focus, w, model["aspect_ratio"])
    _, _, effects = v.removals(model, effects=True)
    freedom = []
    for item in effects:
        move = 0.0
        if item is not None:
            region, delta = item
            magnitude = np.linalg.norm(delta[..., :3] - 0.5 * delta[..., 3:], axis=2)
            mass = magnitude.sum()
            if mass > 0.001:
                exposed = magnitude[~v.solid[region]].sum() / mass
                move = float(np.clip(1 - 2.8 * exposed, 0, 1))
        freedom.append(move)
    priority = np.maximum(focus, interior_focus(reference))
    for snapshot, solution in enumerate(
        fit_display_views(model, reference, priority, display, True, steps=95)
    ):
        for fraction in (0.45, 1.0):
            rows = []
            for old, new, move in zip(model["splats"], solution["splats"], freedom):
                row = dict(old)
                for key in ("pos", "size", "scale", "color", "rot"):
                    before = np.asarray(old[key])
                    delta = np.asarray(new[key]) - before
                    if key == "rot":
                        delta = (delta + np.pi) % (2 * np.pi) - np.pi
                    row[key] = (before + fraction * move * delta).tolist()
                rows.append(row)
            yield (
                quantize({**model, "splats": rows}),
                {"snapshot": snapshot, "fraction": fraction},
            )
