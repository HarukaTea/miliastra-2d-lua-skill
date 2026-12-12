# SPDX-License-Identifier: MPL-2.0
"""Reduce an existing native paint stack using the visible cost of removal and fusion."""

import numpy as np
from curve_caps import ellipse_geometry
from display_polish import at_display_size
from material_fidelity import MaterialCheck
from micro_detail import edge_strength, scaled_view
from native_layers import precise_patch, quantize, solid_row


def frame_row(row, factor):
    if abs(factor - 1) < 1.0e-8:
        return row
    x, y = row["pos"]
    sx, sy = row["size"]
    adjusted = {**row, "pos": [x, 1 - (1 - y) * factor]}
    if row.get("kind", "splat") == "splat":
        adjusted.update(
            size=[sx / factor, sy], scale=[v * factor for v in row["scale"]]
        )
    else:
        adjusted["size"] = [sx, sy * factor]
    return adjusted


def centred(values):
    v = values.copy()
    v[..., :3] -= 0.5 * v[..., 3:]
    v[..., 3] *= 1.18
    return v


class View:
    def __init__(self, target, focus, width, aspect):
        h, w = target.shape[:2]
        hh = max(1, round(width * h / w))
        self.dims = width, hh
        self.factor = width / (aspect * hh)
        self.target = target if width == w else scaled_view(target, width)
        priority = focus if width == w else scaled_view(focus[..., None], width)[..., 0]
        alpha = self.target[..., 3]
        contour = np.minimum(1.0, 4 * edge_strength(self.target))
        self.weight = (
            (0.7 + 1.25 * alpha + 1.45 * contour) * (1 + 2.4 * priority) / (width * hh)
        ).astype(np.float32)
        self.solid = MaterialCheck(self.target).solid

    def image(self, model):
        return at_display_size(model, *self.dims)

    def score(self, image):
        residual = centred(image - self.target)
        loss = np.sum(self.weight * np.sum(residual**2, axis=2))
        loss += 1.9 * np.sum(
            self.weight * self.solid * np.minimum(0, image[..., 3] - 0.965) ** 2
        )
        return float(loss)

    def removals(self, model, *, effects=False):
        w, h = self.dims
        screen = self.image({**model, "splats": []})
        tape = []
        for row in model["splats"]:
            patch = precise_patch(frame_row(row, self.factor), self.dims)
            if patch is None:
                tape.append(None)
                continue
            roi, k = patch
            c = np.asarray(row["color"], np.float32)
            delta = k[..., None] * (c - c[3] * screen[roi])
            screen[roi] += delta
            tape.append((roi, k * c[3], delta))
        through = np.ones((h, w), np.float32)
        visible = [None] * len(tape) if effects else None
        residual = centred(screen - self.target)
        costs = np.zeros(len(tape))
        for i in reversed(range(len(tape))):
            if tape[i] is None:
                continue
            roi, a, contribution = tape[i]
            effect = contribution * through[roi][..., None]
            d = centred(effect)
            if effects:
                visible[i] = (roi, effect)
            loss = np.sum(d * (d - 2 * residual[roi]), axis=2)
            alpha = screen[roi][..., 3]
            loss += (
                1.9
                * self.solid[roi]
                * (
                    np.minimum(0, alpha - effect[..., 3] - 0.965) ** 2
                    - np.minimum(0, alpha - 0.965) ** 2
                )
            )
            costs[i] = np.sum(self.weight[roi] * loss)
            through[roi] *= 1 - a
        return (costs, screen, visible) if effects else (costs, screen)


def merged_options(first, second, dims):
    w, h = dims
    if np.linalg.norm(np.array(first["color"]) - second["color"]) > 0.27:
        return []
    p, q = precise_patch(first, dims), precise_patch(second, dims)
    if p is None or q is None:
        return []
    (a, b), ka = p
    (c, d), kb = q
    if (
        a.stop + 2 < c.start
        or c.stop + 2 < a.start
        or b.stop + 2 < d.start
        or d.stop + 2 < b.start
    ):
        return []
    l, t = min(b.start, d.start), min(a.start, c.start)
    r, v = max(b.stop, d.stop), max(a.stop, c.stop)
    mask = np.zeros((v - t, r - l), np.float32)
    for (sy, sx), k in (p, q):
        part = mask[sy.start - t : sy.stop - t, sx.start - l : sx.stop - l]
        part += k * (1 - part)
    ys, xs = np.nonzero(mask > 0.43)
    if len(xs) < 4:
        return []
    geom = ellipse_geometry(np.column_stack((xs + l + 0.5, ys + t + 0.5)))
    cx, cy, hx, hy, theta = geom
    weights = np.array([ka.sum(), kb.sum()])
    color = np.average(
        np.array([first["color"], second["color"]]), axis=0, weights=weights
    )
    rows = []
    for kind, fx, fy in (("ellipse", 1, 1), ("rectangle", 0.91, 0.90)):
        rows.append(
            {
                **second,
                **solid_row(kind, cx, cy, hx * fx, hy * fy, theta, dims),
                "color": color.tolist(),
            }
        )
    return rows


def compact_steps(model, target, focus, display_width, limits):
    h, w = target.shape[:2]
    dims = (w, h)
    views = [
        View(target, focus, width, model["aspect_ratio"])
        for width in dict.fromkeys((w, display_width, 2 * display_width))
    ]
    bg = int(model["background"][3] >= 0.5 / 255)
    checkpoints = set(n - bg for n in limits)
    erased = fused = 0
    initial = [v.score(v.image(model)) for v in views]
    origin = len(model["splats"]) + bg
    while len(model["splats"]) > min(checkpoints):
        rows = model["splats"]
        idx = len(rows)
        all_costs = [v.removals(model)[0] for v in views]
        penalty = np.sum(all_costs, axis=0)
        i = int(np.argmin(penalty))
        simple = {**model, "splats": rows[:i] + rows[i + 1 :]}
        winner = simple
        merge = False
        # A same-colour pair can be replaced by one fitted footprint even
        # when the cheaper member has a visible tip. Test the real draw order.
        if idx % 3 == 0:
            center = np.array(rows[i]["pos"])
            neighbors = sorted(
                (j for j in range(idx) if j != i),
                key=lambda j: np.linalg.norm(
                    (np.array(rows[j]["pos"]) - center) * dims
                ),
            )
            best = sum(v.score(v.image(simple)) for v in views)
            for j in neighbors[:4]:
                for shape in merged_options(rows[i], rows[j], dims):
                    a, b = sorted((i, j))
                    paint = rows.copy()
                    paint[b] = shape
                    del paint[a]
                    trial = quantize({**model, "splats": paint})
                    if len(trial["splats"]) != idx - 1:
                        continue
                    quality = sum(v.score(v.image(trial)) for v in views)
                    if quality < best - 1.0e-8:
                        winner = trial
                        best = quality
                        merge = True
        model = winner
        fused += int(merge)
        erased += int(not merge)
        if len(model["splats"]) in checkpoints:
            yield (
                model,
                {
                    "seed": origin,
                    "controls": len(model["splats"]) + bg,
                    "eliminated": erased,
                    "fused_pairs": fused,
                    "display_widths": [v.dims[0] for v in views],
                    "seed_loss": initial,
                    "loss": [v.score(v.image(model)) for v in views],
                },
            )
