# SPDX-License-Identifier: MPL-2.0
"""Continue thinning a clean program without creating a new ridge at either display width."""

import numpy as np
from settle_tips import Boundary


def clean_ladder(model, reference, focus, display, minimum):
    bounds = Boundary(reference, display, model, focus)
    initial = bounds.frames(model)
    _, peak = bounds.badness(bounds.maps(initial))
    if peak > 0.145:
        return
    bg = int(model["background"][3] > 0.001)
    while len(model["splats"]) + bg > minimum:
        layers = {w: v.removals(model, effects=True) for w, v in bounds.views.items()}
        costs = sum(entry[0] for entry in layers.values())
        best = None
        for index in np.argsort(costs)[:32]:
            frames = {}
            for width, (_, screen, effects) in layers.items():
                changed = screen.copy()
                if effects[index] is not None:
                    roi, delta = effects[index]
                    changed[roi] -= delta
                frames[width] = changed
            _, peak = bounds.badness(bounds.maps(frames))
            if peak <= 0.14495:
                best = int(index)
                break
        if best is None:
            break
        rows = model["splats"]
        model = {**model, "splats": rows[:best] + rows[best + 1 :]}
        yield model
