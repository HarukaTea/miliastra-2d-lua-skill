# SPDX-License-Identifier: MPL-2.0
"""Spend a spare drawing slot on a small source-supported repair when motion alone stalls."""

import numpy as np
from compact_native import frame_row
from native_layers import precise_patch, solid_row, quantize
from settle_tips import Boundary
from micro_detail import scaled_view
from strict_native import rounded


def patch_tips(model, target, focus, display, headroom):
    bounds = Boundary(target, display, model, focus)
    h, w = target.shape[:2]
    frames = bounds.frames(model)
    maps = bounds.maps(frames)
    start = bounds.full_score(frames)
    edits = []
    for _ in range(headroom):
        score, peak = bounds.badness(maps)
        if peak <= 0.1449:
            break
        hot_regions = sorted(
            (
                (float(a.max()), i, width, np.unravel_index(a.argmax(), a.shape))
                for i, (width, a) in enumerate(maps)
            ),
            reverse=True,
        )
        best = None
        for top, which, sw, (y, x) in hot_regions:
            if top < 0.145:
                continue
            ref = bounds.views[sw].target
            current = frames[sw] if which % 2 else scaled_view(rounded(frames[w]), sw)
            error = ref[y, x] - current[y, x]
            if abs(error).max() < 0.001:
                continue
            center = ((x + 0.5) * w / sw, (y + 0.5) * w / sw)
            unit = w / sw
            # Solving for the paint at the actual pixel accounts for the
            # existing underpaint. Several opacities permit either matte.
            colors = []
            for strength in (0.15, 0.35, 0.60, 0.90):
                rgb = np.clip(
                    (ref[y, x, :3] - (1 - strength) * current[y, x, :3]) / strength,
                    0,
                    1,
                )
                colors.append([*(rgb * strength), strength])
            local = target[
                max(0, round(center[1]) - 2) : round(center[1]) + 3,
                max(0, round(center[0]) - 2) : round(center[0]) + 3,
            ]
            local = local.reshape(-1, 4)
            distance = (local[:, :3] - current[y, x, :3]) @ error[:3]
            candidate = local[int(distance.argmax())]
            if candidate[3] > 0.05:
                rgb = candidate[:3] / candidate[3]
                colors.extend([[*(rgb * a), a] for a in (0.24, 0.50, 0.84)])
            potential = []
            for dx, dy in ((0, 0), (0.28, 0), (-0.28, 0), (0, 0.28), (0, -0.28)):
                for ex, ey, theta in (
                    (0.55, 0.55, 0),
                    (1.0, 0.6, 0),
                    (0.6, 1.0, 0),
                    (1.2, 0.55, 0.75),
                    (1.2, 0.55, -0.75),
                    (1.1, 1.1, 0),
                ):
                    geometry = solid_row(
                        "ellipse",
                        center[0] + dx * unit,
                        center[1] + dy * unit,
                        ex * unit,
                        ey * unit,
                        theta,
                        (w, h),
                    )
                    p = precise_patch(
                        frame_row(geometry, bounds.views[sw].factor),
                        bounds.views[sw].dims,
                    )
                    if not p:
                        continue
                    (sy, sx), k = p
                    if not (sy.start <= y < sy.stop and sx.start <= x < sx.stop):
                        continue
                    for col in colors:
                        c = np.array(col)
                        alpha = k[y - sy.start, x - sx.start]
                        residue = error - alpha * (c - c[3] * current[y, x])
                        merit = float(residue @ residue) + 0.001 * ex * ey
                        potential.append((merit, {**geometry, "color": col}))
            for _, row in sorted(potential, key=lambda z: z[0])[:36]:
                row = quantize({"background": [0, 0, 0, 0], "splats": [row]})["splats"][
                    0
                ]
                new = {}
                for width, v in bounds.views.items():
                    pic = frames[width].copy()
                    patch = precise_patch(frame_row(row, v.factor), v.dims)
                    if patch is not None:
                        sl, k = patch
                        c = np.asarray(row["color"])
                        pic[sl] += k[..., None] * (c - c[3] * pic[sl])
                    new[width] = pic
                heat = bounds.maps(new)
                new_score, _ = bounds.badness(heat)
                global_score = bounds.full_score(new)
                if new_score >= score - 0.0001 or global_score > start + 0.0005:
                    continue
                merit = new_score + 0.5 * max(0, global_score - start)
                if best is None or merit < best[0]:
                    best = (merit, row, new, heat, tuple(map(float, center)))
        if best is None:
            break
        _, row, frames, maps, center = best
        model = {**model, "splats": model["splats"] + [row]}
        edits.append(center)
    return model, edits
