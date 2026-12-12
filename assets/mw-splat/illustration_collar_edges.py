# SPDX-License-Identifier: MPL-2.0
"""Align the exposed fold with its source edge, freezing the surrounding skin."""

import numpy as np
from PIL import Image
from illustration_fit import reference, refine, weights
from illustration_surface_finish import materials
from illustration_parts import local_row
from illustration_regions import full_row
from illustration_seams import edge_context, paint_cost
from native_layers import compose, quantize


def align_folds(model, src, pair, work):
    original = model["splats"]
    cloth = [i for i, q in enumerate(original) if q.get("region_fit") in ("cloth base", "cloth fold")]
    neck = [
        i
        for i, q in enumerate(original)
        if q.get("region_fit") == "material shade" or q.get("ink_group") == "surface-2"
    ]
    if not cloth or not neck or list(range(cloth[0], neck[-1] + 1)) != cloth + neck:
        return model, {}
    t = reference(src, 540)
    h, w = t.shape[:2]
    dims = w, h
    mat = materials(t, pair)
    if mat is None:
        return model, {}
    scope, skin, _, _, _, peak, span = mat
    ys, xs = np.nonzero(scope)
    l, r = max(0, xs.min() - 3), min(w, xs.max() + 4)
    u, b = max(0, ys.min() - 3), min(h, ys.max() + 4)
    box = (l, u, r, b)
    area = np.s_[u:b, l:r]
    image = Image.fromarray(np.rint(255 * t[area]).astype("uint8"))
    target = t[area][..., :3]
    weight = weights(t)[area]
    # Measure the real transitions including the skin-facing and outer side of
    # each fold. Skin shading already in the model stays locked in this pass.
    context = edge_context(target)
    weight *= 1 + 3 * np.minimum(1, context * 3)
    under = compose({**model, "splats": original[: cloth[0]]}, w, h)[area].copy()
    current = compose(model, w, h)
    best = model
    loss0 = paint_cost(target, current[area][..., :3], context, weight)
    loss = loss0
    ordered = [original[i] for i in cloth + neck]
    for mode in (0, 1, 2):

        def depth(q):
            if q.get("region_fit") == "cloth fold" and (
                mode == 1 or mode == 2 and q.get("kind", "splat") == "splat"
            ):
                return 2
            return 0 if q.get("region_fit") in ("cloth base", "cloth fold") else 1

        rr = sorted(ordered, key=depth)
        locks = [i for i, q in enumerate(rr) if q.get("region_fit") not in ("cloth base", "cloth fold")]
        group = {"splats": [local_row(q, box, dims) for q in rr], "background": [0.0, 0.0, 0.0, 0.0]}
        group = refine(
            group,
            image,
            max(image.size),
            520,
            work,
            underpaint=under,
            priority=weight,
            edge=0.85,
            aa=1.7,
            clean_weight=11.0,
            frozen_rows=locks,
            opaque_rows=[i for i, q in enumerate(rr) if q.get("region_fit") == "cloth base"],
        )
        layers = [
            rr[i] if i in locks else full_row(q, box, dims) for i, q in enumerate(group["splats"])
        ]
        candidate = quantize(
            {**model, "splats": original[: cloth[0]] + layers + original[neck[-1] + 1 :]}
        )
        frame = compose(candidate, w, h)
        value = paint_cost(target, frame[area][..., :3], context, weight)
        if (
            value < loss
            and abs(frame - t).mean() <= abs(current - t).mean()
            and (abs(frame - t).mean(2) * skin).sum() <= (abs(current - t).mean(2) * skin).sum() * 1.01
        ):
            best, loss = candidate, value
    return (best, {"fold_cost_ratio": round(loss / loss0, 4)}) if best is not model else (model, {})
