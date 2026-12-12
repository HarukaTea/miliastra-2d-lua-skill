# SPDX-License-Identifier: MPL-2.0
"""Choose budget-neutral repairs of rounded contours and isolated flat ink."""

import numpy as np
from curve_caps import cap_model, dominant_colors
from ink_marks import isolated, repair
from low_count import removal_order, without
from native_layers import (
    assess_native,
    compose,
    native_report,
    precise_patch,
    required_fidelity,
)
from material_fidelity import EdgeCheck, MaterialCheck
from strict_native import matte_error, rounded


def likely_flat(target):
    alpha = target[..., 3]
    interior = alpha > 0.96
    if interior.sum() < 72 or np.mean((alpha > 0.08) & (alpha < 0.87)) > 0.13:
        return False
    rgb = target[..., :3] / np.maximum(alpha[..., None], 1.0e-6)
    colors = dominant_colors(rgb, interior)
    if len(colors) < 2:
        return False
    sampled = rgb[interior][:: max(1, int(interior.sum()) // 1900)]
    distances = np.linalg.norm(sampled[:, None, :] - np.array(colors), axis=2)
    return float((distances.min(axis=1) < 0.084).mean()) > 0.66


def align_curves(model, indices, target, display):
    """Test small displacements where antialiasing differs at the actual widths."""
    direct, maps = display.measure(model, maps=True)
    if direct["burr_regions"] + direct["burr_regions_2x"] == 0:
        return model
    if direct["burr_regions"] + direct["burr_regions_2x"] > 5:
        return None
    h, w = target.shape[:2]
    hot = []
    for hotmap in maps:
        y, x = np.unravel_index(int(hotmap.argmax()), hotmap.shape)
        hot.append(
            (
                (x + 0.5) / hotmap.shape[1],
                1 - (y + 0.5) / hotmap.shape[0],
                float(hotmap.max()),
            )
        )
    x, y, _ = max(hot, key=lambda item: item[2])
    nearest = sorted(
        indices,
        key=lambda i: np.hypot(
            model["splats"][i]["pos"][0] - x, model["splats"][i]["pos"][1] - y
        ),
    )[:3]
    from native_layers import compose

    for group in [[i] for i in nearest] + [indices]:
        for dx, dy, scale in (
            (0, -0.24, 1),
            (0, 0.24, 1),
            (0.24, 0, 1),
            (-0.24, 0, 1),
            (0, 0, 0.989),
            (0, 0, 1.011),
            (0, -0.49, 1),
            (0, 0.49, 1),
        ):
            rows = list(model["splats"])
            for i in group:
                row = rows[i]
                px, py = row["pos"]
                rows[i] = {
                    **row,
                    "pos": [px + dx / w, py - dy / h],
                    "size": [n * scale for n in row["size"]],
                }
            trial = {**model, "splats": rows}
            direct = display.measure(trial)
            if direct["burr_regions"] or direct["burr_regions_2x"]:
                continue
            saved = display.check.measure(rounded(compose(trial, w, h)))
            if not saved["burr_regions"] and not saved["burr_regions_2x"]:
                return trial
    return None


def safe_removals(model, target, focus, solid):
    h, w = solid.shape
    opacity = np.full((h, w), model["background"][3], np.float32)
    tape = []
    for row in model["splats"]:
        patch = precise_patch(row, (w, h))
        if patch is None:
            tape.append(None)
            continue
        roi, k = patch
        ink = k * row["color"][3]
        delta = ink * (1 - opacity[roi])
        opacity[roi] += delta
        tape.append((roi, ink, delta))
    through = np.ones_like(opacity)
    costs = {}
    for i in reversed(range(len(tape))):
        if tape[i] is None:
            costs[i] = None
            continue
        roi, ink, delta = tape[i]
        costs[i] = (roi, delta * through[roi])
        through[roi] *= 1 - ink
    # Estimate the cumulative exposure before trying each removal on the
    # fully composited program at both display widths.
    floor = np.where(solid, np.minimum(opacity, 0.985), 0.0)
    remaining = opacity.copy()
    order = []
    for i in removal_order(model, target, focus):
        if costs[i] is not None:
            roi, removed = costs[i]
            if np.any(remaining[roi] - removed + 0.002 < floor[roi]):
                continue
            remaining[roi] -= removed
        order.append(i)
    return order


def available_slots(model, target, focus, material, edges, display, prior, limit):
    order = safe_removals(model, target, focus, material.solid)
    retained = []
    h, w = target.shape[:2]
    for i in order[: max(24, limit * 7)]:
        trial = without(model, retained + [i])
        frame = rounded(compose(trial, w, h))
        measured = edges.measure(frame)
        if (
            measured["thin_coverage"] < prior["thin_coverage"] - 0.005
            or measured["gap_fill"] > prior["gap_fill"] + 0.002
        ):
            continue
        if (
            material.measure(frame)["holes_below_90pct"]
            > prior["holes_below_90pct"] + 0.0001
        ):
            continue
        saved = display.check.measure(frame)
        if saved["burr_regions"] or saved["burr_regions_2x"]:
            continue
        direct = display.measure(trial)
        if direct["burr_regions"] or direct["burr_regions_2x"]:
            continue
        retained.append(i)
        if len(retained) == limit:
            break
    return retained


def finish_flat_paint(
    model, pixels, prior, target, focus, width, budget, measure, display
):
    if model.get("pixel_grid") or not likely_flat(target):
        return model, pixels, prior
    h, w = target.shape[:2]
    material = MaterialCheck(target)
    edges = EdgeCheck(target, width)
    # Genuine alpha ramps and complex fragments have their own candidate
    # generators. Reconsider only paint marks enclosed by a uniform field.
    cap = cap_model(model, target)
    pockets = isolated(target)
    if not cap and not pockets:
        return model, pixels, prior
    old = prior["after"]
    old_matte = matte_error(target, pixels)
    record = None

    def consider(candidate, curves, edits):
        nonlocal record
        if curves:
            indices = [
                i for i, row in enumerate(candidate["splats"]) if row.get("curve_layer")
            ]
            candidate = align_curves(candidate, indices, target, display)
            if candidate is None:
                return
        candidate, frame, m = assess_native(candidate, w, h, material, edges, measure)
        info = native_report(
            candidate, m, prior["before"], prior["pixel_support"], "native_flat_paint"
        )
        if info["controls"] > budget or required_fidelity(info["review"], True):
            return
        saved = display.check.measure(rounded(frame))
        direct = display.measure(candidate)
        if any(
            a[k] for a in (saved, direct) for k in ("burr_regions", "burr_regions_2x")
        ):
            return
        if (
            m["flat_color_error"] > old["flat_color_error"] + 0.003
            or m["holes_below_90pct"] > old["holes_below_90pct"] + 0.0002
            or m["gap_fill"] > old["gap_fill"] + 0.003
            or m["inner_line_recall"] < old["inner_line_recall"] - 0.008
            or m["thin_coverage"] < old["thin_coverage"] - 0.007
        ):
            return
        matte = matte_error(target, frame)
        if matte > old_matte + 0.0016:
            return
        # The per-feature improvement buys drawing slots only if replacing
        # the least influential layers also preserves the rest of the sprite.
        gain = sum(edit[2] for edit in edits)
        value = (
            int(bool(curves)),
            gain - 100 * max(0, matte - old_matte),
            -info["controls"],
        )
        if record is None or value > record[0]:
            evidence = {
                "round_contour": curves,
                "marks": edits,
                "source_matte_before": old_matte,
                "source_matte_after": matte,
                "controls_before": prior["controls"],
            }
            updated = {
                **prior,
                **info,
                "outline": {**prior["outline"], "after": saved},
                "flat_paint": evidence,
            }
            record = (value, candidate, frame, updated)

    base, curves = cap if cap else (model, None)
    if curves:
        consider(base, curves, [])
    if pockets:
        free = budget - len(base["splats"]) - int(base["background"][3] > 0.001)
        reserves = (
            [0]
            if free >= 6
            else sorted({0, min(3, len(pockets)), min(6, 2 * len(pockets))})
        )
        order = (
            available_slots(
                base, target, focus, material, edges, display, old, max(reserves)
            )
            if max(reserves) > 0
            else []
        )
        reserves = sorted({min(len(order), n) for n in reserves})
        for count in reserves:
            if curves and count:
                continue
            start = without(base, order[:count])
            groups = [pockets]
            if free + count >= 2 and not curves and len(pockets) >= 3:
                # A long mark may absorb the remaining allowance. Compare a
                # separate allocation for the short marks at the same ceiling.
                small = sorted(pockets, key=lambda p: len(p[0]))[
                    : max(2, len(pockets) // 2)
                ]
                groups.append(small)
            for marks in groups:
                selection = repair(start, target, budget, marks)
                if selection:
                    consider(selection[0], curves, selection[1])
    return record[1:] if record else (model, pixels, prior)
