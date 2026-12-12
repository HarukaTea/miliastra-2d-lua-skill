# SPDX-License-Identifier: MPL-2.0
"""Track small interior paint layers by their visible, source-supported contribution."""

import numpy as np

from compact_native import View
from display_polish import at_display_size
from ink_marks import grow


def on_grey(values):
    return values[..., :3] - 0.5 * values[..., 3:]


class InteriorMarks:
    def __init__(self, source, seed, display):
        h, w = source.shape[:2]
        self.dims = w, h
        self.source = source
        self.marks = []
        view = View(source, np.zeros((h, w), np.float32), w, seed["aspect_ratio"])
        _, self.base, effects = view.removals(seed, effects=True)
        min_area = max(4, round(4 * (w / display) ** 2))
        for i, patch in enumerate(effects):
            if patch is None or seed["splats"][i]["color"][3] < 0.85:
                continue
            region, delta = patch
            pigment = on_grey(delta)
            strength = np.sqrt(np.mean(pigment**2, axis=2))
            error = self.base[region][..., :3] - source[region][..., :3]
            mask = (
                (strength > 0.069)
                & (abs(delta[..., 3]) < 0.07)
                & (source[region][..., 3] > 0.96)
            )
            mask &= np.sqrt(np.mean(error**2, axis=2)) < 0.58 * strength
            y, x = np.nonzero(mask)
            if not min_area <= len(x) <= 0.013 * w * h:
                continue
            if max(np.ptp(x), np.ptp(y)) > 0.29 * max(w, h):
                continue
            vertical, horizontal = region
            ink = pigment[mask]
            self.marks.append(
                (
                    i,
                    y + vertical.start,
                    x + horizontal.start,
                    ink,
                    float(np.sum(ink**2)),
                )
            )

    def losses(self, model):
        return self.losses_frame(at_display_size(model, *self.dims))

    def losses_frame(self, current):
        lost = []
        for i, y, x, ink, energy in self.marks:
            before = on_grey(self.base[y, x])
            after = on_grey(current[y, x])
            original = on_grey(self.source[y, x])
            loss = float(np.sum((before - after) * ink) / max(1e-8, energy))
            error_increase = float(
                abs(after - original).mean() - abs(before - original).mean()
            )
            if loss > 0.53 and error_increase > 0.038:
                lost.append((i, y, x, loss))
        return lost

    def weights(self, lost):
        h, w = self.source.shape[:2]
        field = np.zeros((h, w), np.float32)
        for _, y, x, loss in lost:
            mark = np.zeros((h, w), bool)
            mark[y, x] = True
            mask = grow(mark, 2)
            field[mask] = np.maximum(field[mask], min(10.0, 5.0 + 3.0 * loss))
        return field
