# SPDX-License-Identifier: MPL-2.0
"""Simplify a detailed native layer stack while retaining visible contour gradients."""
import numpy as np

from illustration_fit import quantize, reference, refine, remove_costs, visible, weights
from illustration_focus import focal_weight


def reduce_paint(drawing, source, pair, cap, work):
    target = reference(source, 202)
    dims = target.shape[1::-1]
    priority = weights(target) * np.sqrt(focal_weight(target, pair))
    rows = list(drawing["splats"])
    work.mkdir(parents=True, exist_ok=True)
    for milestone in (round(cap * 1.55), cap):
        while len(rows) > milestone:
            frame, changes = visible({**drawing, "splats": rows}, dims)
            costs = remove_costs(target, priority, frame, changes)
            residual = target[..., :3] - frame[..., :3]
            for index, change in enumerate(changes):
                if change is None:
                    continue
                region, delta = change
                # Price the change in contour contrast as well as the painted area.
                for axis in (0, 1):
                    if delta.shape[axis] < 2:
                        continue
                    shift = np.diff(delta[..., :3], axis=axis)
                    background = np.diff(residual[region], axis=axis)
                    costs[index] += .80 * np.sum(shift * (2 * background + shift))
            step = min(len(rows) - milestone, max(1, min(11, (len(rows) - milestone) // 7)))
            selected = []
            occupied = np.zeros(target.shape[:2], np.float32)
            for index in np.argsort(costs):
                change = changes[index]
                if change is not None:
                    region, delta = change
                    strength = np.max(abs(delta[..., :3]), axis=2)
                    if selected and np.sum(np.minimum(strength, occupied[region])) > .22 * strength.sum():
                        continue
                    occupied[region] = np.maximum(occupied[region], strength)
                selected.append(index)
                if len(selected) >= step:
                    break
            dropped = set(selected)
            rows = [row for j, row in enumerate(rows) if j not in dropped]
        resized = refine({**drawing, "splats": rows}, source, 257 if milestone > cap else 380,
                         200 if milestone > cap else 285, work, edge=.51, rate=1.04, pair=pair)
        rows = resized["splats"]
        drawing = resized
    return quantize(drawing)
