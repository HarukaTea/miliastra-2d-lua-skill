# SPDX-License-Identifier: MPL-2.0
"""Refit visible paint where a real source edge has lost directional contrast."""
import numpy as np
from micro_detail import scaled_view
from tone_fit import equations, visible_basis, solve_inks
from native_layers import quantize

def recover_contrast(model, target, focus, display):
    layers = model["splats"]
    count = len(layers)
    if not 2 <= count <= 384:
        return
    source_height, source_width = target.shape[:2]
    scales = dict.fromkeys((source_width, display, 2 * display))
    if max(source_height, source_width, *scales) > 320:
        return
    colors = np.array([np.array(row["color"][:3]) / row["color"][3] for row in layers])
    pixel_gram = np.zeros((count, count), dtype=np.float64)
    edge_gram = np.zeros_like(pixel_gram)
    pixel_rhs = np.zeros((count, 3), dtype=np.float64)
    edge_rhs = np.zeros_like(pixel_rhs)
    for width in scales:
        reference = target if width == source_width else scaled_view(target, width)
        priority = focus if width == source_width else scaled_view(focus[..., None], width)[..., 0]
        height = reference.shape[0]
        if width * height * count > 7600000:
            return
        basis, background, alpha = visible_basis(model, width, height)
        paint = (basis @ colors.astype(np.float32)) + background
        # A mid-grey matte gives colour residuals the same sign on both light and dark backdrops.
        ref_rgb = reference[..., :3] + .5 * (1 - reference[..., 3:])
        rendered_rgb = paint + .5 * (1 - alpha[..., None])
        pixel_error = ref_rgb - rendered_rgb
        weight = (1 + 2 * priority) * (.6 + reference[..., 3]) / (width * height)
        robust = weight / np.sqrt(.07**2 + np.mean(pixel_error**2, axis=2))
        gram, rhs = equations(basis, pixel_error, robust)
        pixel_gram += gram
        pixel_rhs += rhs
        for axis in (0, 1):
            for distance in (1, 2):
                low = [slice(None), slice(None)]
                high = low.copy()
                low[axis], high[axis] = slice(None, -distance), slice(distance, None)
                low, high = tuple(low), tuple(high)
                direction = ref_rgb[high] - ref_rgb[low]
                active = (np.max(np.abs(direction), axis=2) > .10) & (
                    np.minimum(reference[high][..., 3], reference[low][..., 3]) > .94
                )
                if not active.any():
                    continue
                direction = direction[active]
                edge_length = np.linalg.norm(direction, axis=1)
                current_edge = (rendered_rgb[high] - rendered_rgb[low])[active]
                fraction = np.sum(current_edge * direction, axis=1) / edge_length**2
                # Limit a local request to the contrast actually present in the reference.
                missing = np.clip(1 - fraction, 0, 1)
                pair_weight = (.18 + .82 * np.clip(1.3 - fraction, 0, 1)) / np.maximum(.09, edge_length)
                pair_weight *= np.minimum(weight[low], weight[high])[active]
                columns = basis[high][active] - basis[low][active]
                gram, rhs = equations(columns, direction * missing[:, None], pair_weight)
                edge_gram += gram
                edge_rhs += rhs
    if not np.any(edge_gram):
        return
    # Absolute-colour equations reuse the existing bounded solver. The step predictors are relative.
    for strength in (2.0, 8.0, 26.0):
        gram = pixel_gram + strength * edge_gram
        right = gram @ colors + .75 * pixel_rhs + strength * edge_rhs
        candidate = solve_inks(1500 * gram, 1500 * right, colors)
        for fraction in (.20, .50, .85):
            ink = colors + fraction * (candidate - colors)
            proposal = [{**row, "color": [*(rgb * row["color"][3]), row["color"][3]]}
                        for row, rgb in zip(layers, ink)]
            yield quantize({**model, "splats": proposal}), {
                "contrast_strength": strength, "color_fraction": fraction
            }

