# SPDX-License-Identifier: MPL-2.0
"""Remove low-value paint while protecting native-scale marks, opacity, and colour gradients."""

import numpy as np
from glaze_fit import without_layer
from material_fidelity import erode
from settle_tips import Boundary


def thin_paint(model, source, focus, display, cap, marks):
    h, w = source.shape[:2]
    bg = int(model["background"][3] > 0.001)
    n = len(model["splats"])
    if not 16 <= n <= 384 or max(h, w) > 256 or cap < bg or n + bg <= cap:
        return
    checker = Boundary(source, display, model, focus)
    initial = checker.frames(model)
    if checker.badness(checker.maps(initial))[1] > 0.145:
        return
    solids = {sw: erode(v.target[..., 3] > 0.98) for sw, v in checker.views.items()}
    holes = {
        sw: np.count_nonzero(mask & (np.rint(initial[sw][..., 3] * 255) < 230))
        for sw, mask in solids.items()
    }
    while len(model["splats"]) + bg > cap:
        tapes = {sw: v.removals(model, effects=True) for sw, v in checker.views.items()}
        cost = sum(item[0] for item in tapes.values())
        # Thin strokes can matter little to global RGB while carrying a complete
        # ink transition. Reprice the inexpensive candidates at all three views.
        best = None
        ordered = np.argsort(cost)
        for block in (ordered[:18], ordered[18:54]):
            estimates = []
            for i in block:
                val, cut = without_layer(int(i), tapes, checker)
                estimates.append((val, int(i)))
            for val, i in sorted(estimates):
                _, cut = without_layer(i, tapes, checker)
                if any(
                    np.count_nonzero(mask & (np.rint(cut[sw][..., 3] * 255) < 230))
                    > holes[sw]
                    for sw, mask in solids.items()
                ):
                    continue
                if marks.losses_frame(cut[w]):
                    continue
                if checker.badness(checker.maps(cut))[1] > 0.14495:
                    continue
                best = i
                break
            if best is not None:
                break
        if best is None:
            return
        rows = model["splats"]
        model = {**model, "splats": rows[:best] + rows[best + 1 :]}
        yield model
