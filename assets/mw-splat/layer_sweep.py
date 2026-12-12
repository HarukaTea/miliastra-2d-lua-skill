# SPDX-License-Identifier: MPL-2.0
"""Accept isolated paint changes through the exact transmission of all later layers."""

import numpy as np
from compact_native import frame_row
from fit_edges import interior_focus
from multiscale_fit import fit_display_views
from native_layers import byte_color, precise_patch, solid_row
from settle_tips import Boundary


def variants(old, new):
    options = [old]
    for factor, change_color in ((0.30, True), (0.68, True), (1.0, True), (1.0, False)):
        row = dict(old)
        for key in ("pos", "size", "scale", "rot", "color"):
            if key == "color" and not change_color:
                continue
            value = np.asarray(old[key])
            delta = np.asarray(new[key]) - value
            if key == "rot":
                delta = (delta + np.pi) % (2 * np.pi) - np.pi
            row[key] = (value + factor * delta).tolist()
        rgba = byte_color(row["color"]) / 255.0
        if rgba[3] == 0:
            options.append(old)
            continue
        row["color"] = [*(rgba[:3] * rgba[3]), rgba[3]]
        options.append(row)
    return options


def layer_tape(view, options):
    w, h = view.dims
    through = np.ones((h, w), np.float32)
    result = []
    cached = 0
    for rows in reversed(options):
        patches = [precise_patch(frame_row(row, view.factor), (w, h)) for row in rows]
        visible = [p[0] for p in patches if p is not None]
        if not visible:
            result.append(None)
            continue
        t = max(0, min(p[0].start for p in visible) - 2)
        b = min(h, max(p[0].stop for p in visible) + 2)
        l = max(0, min(p[1].start for p in visible) - 2)
        r = min(w, max(p[1].stop for p in visible) + 2)
        roi = np.s_[t:b, l:r]
        cached += (len(rows) + 1) * (r - l) * (b - t) * 4
        if cached > 40 * 1024**2:
            return None
        kernels = np.zeros((len(rows), b - t, r - l), np.float32)
        for i, p in enumerate(patches):
            if p is None:
                continue
            (dy, dx), kernel = p
            kernels[i, dy.start - t : dy.stop - t, dx.start - l : dx.stop - l] = kernel
        result.append((roi, kernels, through[roi].copy()))
        through[roi] *= 1 - kernels[0] * float(rows[0]["color"][3])
    return list(reversed(result))


def source_pairs(reference, pixel_weight):
    for axis in (0, 1):
        for stride in (1, 2):
            lo = [slice(None)] * 2
            hi = lo.copy()
            lo[axis] = slice(None, -stride)
            hi[axis] = slice(stride, None)
            lo, hi = tuple(lo), tuple(hi)
            source_jump = np.max(
                abs(reference[hi][..., :3] - reference[lo][..., :3]), axis=2
            )
            inside = np.minimum(reference[hi][..., 3], reference[lo][..., 3]) > 0.93
            wt = np.minimum(pixel_weight[hi], pixel_weight[lo]) * (
                0.14 + inside * (0.45 + 2.8 * np.minimum(1, 3.5 * source_jump))
            )
            if stride == 2:
                wt *= 0.64
            yield (slice(None), *lo), (slice(None), *hi), wt


def local_scores(images, reference, pixel_weight):
    # The two-pixel margin includes every changed edge across the patch boundary.
    delta = images - reference
    delta[..., :3] -= 0.5 * delta[..., 3:]
    delta[..., 3] *= 1.15
    scores = np.einsum("nhwc,nhwc,hw->n", delta, delta, pixel_weight, optimize=False)
    for lo, hi, wt in source_pairs(reference, pixel_weight):
        jump = delta[hi] - delta[lo]
        scores += np.einsum("nhwc,nhwc,hw->n", jump, jump, wt, optimize=False)
    return scores


def matched_tints(paints, frames, prefix, tapes, index, checker):
    numerator = np.zeros((len(paints), 3), np.float64)
    denominator = np.zeros(len(paints), np.float64)
    for w, v in checker.views.items():
        layer = tapes[w][index]
        if layer is None:
            continue
        roi, ks, through = layer
        a = paints[:, None, None, 3:]
        ink = ks[..., None] * (paints[:, None, None, :] - a * prefix[w][roi])
        current = frames[w][roi] + through[..., None] * (ink - ink[:1])
        residual = v.target[roi] - current
        rgb = residual[..., :3] - 0.5 * residual[..., 3:]
        coeff = ks * through * paints[:, None, None, 3]
        wt = v.weight[roi]
        numerator += np.einsum("nhw,nhwc,hw->nc", coeff, rgb, wt, optimize=False)
        denominator += np.einsum("nhw,nhw,hw->n", coeff, coeff, wt, optimize=False)
        for lo, hi, weight in source_pairs(v.target[roi], wt):
            change = coeff[hi] - coeff[lo]
            numerator += np.einsum(
                "nhw,nhwc,hw->nc", change, rgb[hi] - rgb[lo], weight, optimize=False
            )
            denominator += np.einsum(
                "nhw,nhw,hw->n", change, change, weight, optimize=False
            )
    # Preserve the untouched layer at index zero for an exact comparison.
    straight = paints[1:, :3] / np.maximum(1e-8, paints[1:, 3:])
    delta = numerator[1:] / np.maximum(1e-8, 1.012 * denominator[1:, None])
    paints[1:, :3] = (
        np.rint(255 * np.clip(straight + delta, 0, 1)) / 255 * paints[1:, 3:]
    )


def fit_sweep(model, proposal, checker):
    rows = model["splats"].copy()
    if len(proposal["splats"]) != len(rows):
        return model, 0
    options = [variants(a, b) for a, b in zip(rows, proposal["splats"])]
    return select_options(model, options, checker)


def select_options(model, options, checker, *, fit_colors=False):
    rows = model["splats"].copy()
    tapes = {w: layer_tape(v, options) for w, v in checker.views.items()}
    if any(tape is None for tape in tapes.values()):
        return model, 0
    frames = checker.frames(model)
    prefix = {w: v.image({**model, "splats": []}) for w, v in checker.views.items()}
    edits = 0
    for i, choices in enumerate(options):
        paints = np.asarray([r["color"] for r in choices], np.float32)
        if fit_colors:
            matched_tints(paints, frames, prefix, tapes, i, checker)
        rankings = np.zeros(len(choices), np.float64)
        pending = {}
        for w, v in checker.views.items():
            layer = tapes[w][i]
            if layer is None:
                continue
            roi, ks, through = layer
            below = prefix[w][roi]
            inks = ks[..., None] * (
                paints[:, None, None, :] - paints[:, None, None, 3:] * below
            )
            next_pixels = frames[w][roi] + through[..., None] * (inks - inks[:1])
            ss = local_scores(next_pixels, v.target[roi], v.weight[roi])
            holes = np.sum(
                (np.rint(next_pixels[..., 3] * 255) < 230) & v.solid[roi], axis=(1, 2)
            )
            rankings += ss - ss[0]
            rankings[holes > holes[0]] = np.inf
            pending[w] = (roi, inks, next_pixels)
        selected = 0
        for j in np.argsort(rankings):
            if rankings[j] >= -1.0e-8:
                break
            changed = dict(frames)
            for w, (roi, _, pixels) in pending.items():
                changed[w] = frames[w].copy()
                changed[w][roi] = pixels[j]
            if checker.badness(checker.maps(changed))[1] <= 0.14495:
                frames = changed
                selected = int(j)
                edits += 1
                break
        for w, (roi, inks, _) in pending.items():
            prefix[w][roi] += inks[selected]
        rows[i] = (
            {**choices[selected], "color": paints[selected].astype(float).tolist()}
            if fit_colors and selected
            else choices[selected]
        )
    return {**model, "splats": rows}, edits


def fit_visible_layers(model, target, focus, display, steps=105):
    if not model["splats"] or len(model["splats"]) > 384 or max(target.shape[:2]) > 256:
        return
    checker = Boundary(target, display, model, focus)
    if checker.badness(checker.maps(checker.frames(model)))[1] > 0.145:
        return
    priority = np.maximum(focus, interior_focus(target))
    current = model
    for idx, proposal in enumerate(
        fit_display_views(model, target, priority, display, True, steps=steps)
    ):
        current, edits = fit_sweep(current, proposal, checker)
        if edits:
            yield current, {"display_optimizer_snapshot": idx, "changed_layers": edits}


def refit_footprints(model, target, focus, display):
    """Try hard facets and soft falloffs of equal ink area with a newly fitted tint."""
    h, w = target.shape[:2]
    if not model["splats"] or len(model["splats"]) > 384 or max(h, w) > 256:
        return
    checker = Boundary(target, display, model, focus)
    if checker.badness(checker.maps(checker.frames(model)))[1] > 0.145:
        return
    options = []
    for row in model["splats"]:
        # The second copy is eligible for tint changes while the first is the reference.
        group = [row, row]
        size, scale = np.asarray(row["size"]), np.asarray(row["scale"])
        if row.get("kind", "splat") == "splat":
            for factor in ((1.7, 1.7), (1.55, 1.0), (1.0, 1.55), (0.69, 0.69)):
                group.append(
                    {
                        **row,
                        "size": (size * factor).tolist(),
                        "scale": (scale / factor).tolist(),
                    }
                )
        patch = precise_patch(row, (w, h))
        if patch is not None:
            area = float(patch[1].sum())
            hx, hy = 0.5 * size * scale * (w, h)
            x, y = row["pos"][0] * w, (1 - row["pos"][1]) * h
            for kind, coefficient in (
                ("ellipse", np.pi),
                ("rectangle", 4.0),
                ("triangle", 2.0),
            ):
                ratio = np.clip(
                    np.sqrt(area / max(0.01, coefficient * hx * hy)), 0.25, 1.3
                )
                a, b = max(0.34, hx * ratio), max(0.34, hy * ratio)
                angles = ((a, b, row["rot"]),)
                if kind == "triangle":
                    angles += (
                        (a, b, row["rot"] + np.pi),
                        (b, a, row["rot"] + np.pi / 2),
                        (b, a, row["rot"] - np.pi / 2),
                    )
                for ex, ey, angle in angles:
                    group.append(
                        {**row, **solid_row(kind, x, y, ex, ey, angle, (w, h))}
                    )
        options.append(group)
    candidate, edits = select_options(model, options, checker, fit_colors=True)
    if edits:
        yield candidate, {"changed_layers": edits}
