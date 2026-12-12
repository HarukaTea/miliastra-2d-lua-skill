# SPDX-License-Identifier: MPL-2.0
"""Subpixel correction of unsupported tips in the actual exported drawing order."""

import numpy as np
from compact_native import View, centred, frame_row
from display_polish import NativeDisplayCheck
from native_layers import precise_patch, quantize
from outline_refine import fields
from micro_detail import scaled_view
from strict_native import rounded


def opening(field):
    src = np.rint(np.clip(field, 0, 1) * 255).astype(np.uint8)

    def filt(a, fn):
        p = np.pad(a, ((0, 0), (1, 1)), mode="edge")
        x = fn(fn(p[:, :-2], p[:, 1:-1]), p[:, 2:])
        p = np.pad(x, ((1, 1), (0, 0)), mode="edge")
        return fn(fn(p[:-2], p[1:-1]), p[2:])

    return filt(filt(src, np.minimum), np.maximum).astype(np.float32) / 255


def heat(refs, img):
    hot = np.zeros(img.shape[:2], np.float32)
    channels = fields(img)
    for j, (ref, tip, near, _, importance) in enumerate(refs):
        field = channels[j // 2] if j % 2 == 0 else 1 - channels[j // 2]
        ridge = np.maximum(0, field - opening(field))
        excess = np.minimum(
            np.maximum(0, ridge - 0.57 * near - 0.43 * tip - 0.035),
            np.maximum(0, field - ref - 0.045),
        )
        np.maximum(hot, importance * excess, out=hot)
    return hot


class Boundary:
    def __init__(self, reference, display, model, focus):
        h, w = reference.shape[:2]
        self.width = w
        self.reference = reference
        self.check = NativeDisplayCheck(reference, display).check
        self.views = {
            width: View(reference, focus, width, model["aspect_ratio"])
            for width in dict.fromkeys((w, display, 2 * display))
        }

    def frames(self, model):
        return {w: v.image(model) for w, v in self.views.items()}

    def maps(self, frames):
        raw = rounded(frames[self.width])
        result = []
        for w, refs in self.check.views:
            result.extend(
                [(w, heat(refs, scaled_view(raw, w))), (w, heat(refs, frames[w]))]
            )
        return result

    def badness(self, maps):
        high = sum(float(np.maximum(0, a - 0.140).sum()) for _, a in maps)
        maximum = max(float(a.max()) for _, a in maps)
        return high + 0.40 * max(0, maximum - 0.140), maximum

    def full_score(self, frames):
        return sum(self.views[w].score(v) for w, v in frames.items())


class Replacement:
    def __init__(self, model, index, boundary):
        self.boundary = boundary
        self.layers = {}
        prior = {**model, "splats": model["splats"][:index]}
        upper = {
            **model,
            "splats": model["splats"][index + 1 :],
            "background": [0.0, 0.0, 0.0, 0.0],
        }
        for width, v in boundary.views.items():
            below, above = v.image(prior), v.image(upper)
            transmission = 1 - above[..., 3:]
            self.layers[width] = (below, transmission, above + transmission * below)

    def draw(self, row):
        frames = {}
        for width, (below, trans, fixed) in self.layers.items():
            view = self.boundary.views[width]
            screen = fixed.copy()
            if row is not None:
                patch = precise_patch(frame_row(row, view.factor), view.dims)
                if patch is not None:
                    roi, k = patch
                    c = np.asarray(row["color"])
                    screen[roi] += trans[roi] * k[..., None] * (c - c[3] * below[roi])
            frames[width] = screen
        return frames


def alterations(row, w, h, sw):
    sx, sy = row["size"]
    px, py = row["pos"]
    unit = w / sw
    for d in (0.045, 0.12, 0.32, 0.64):
        for dx, dy in (
            (1, 0),
            (-1, 0),
            (0, 1),
            (0, -1),
            (0.71, 0.71),
            (-0.71, -0.71),
            (0.71, -0.71),
            (-0.71, 0.71),
        ):
            yield {**row, "pos": [px + dx * d / sw, py + dy * d * unit / h]}
    for k in (0.83, 0.93, 1.07, 1.18):
        for x, y in ((k, 1), (1, k), (k, k)):
            yield {**row, "size": [sx * x, sy * y]}
    for turn in (-0.1, -0.036, 0.036, 0.1):
        yield {**row, "rot": row["rot"] + turn}
    c = np.asarray(row["color"])
    a = c[3]
    rgb = c[:3] / max(0.001, a)
    for factor in (0.74, 0.89, 1.12, 1.3):
        opacity = min(1.0, a * factor)
        if abs(opacity - a) > 0.01:
            yield {**row, "color": [*(rgb * opacity), opacity]}
    for tone in (0.10, 0.22):
        for paint in (np.ones(3), np.zeros(3)):
            yield {**row, "color": [*((rgb + tone * (paint - rgb)) * a), a]}


def settle_tips(model, reference, focus, display, steps=28):
    boundary = Boundary(reference, display, model, focus)
    h, w = reference.shape[:2]
    frames = boundary.frames(model)
    maps = boundary.maps(frames)
    origin = boundary.full_score(frames)
    history = []
    stalled = set()
    for _ in range(steps):
        previous, peak = boundary.badness(maps)
        if peak <= 0.1449:
            break
        areas = []
        for which, (width, hot) in enumerate(maps):
            ys, xs = np.nonzero(hot > 0.14)
            for y, x in zip(ys, xs):
                physical = (
                    round((x + 0.5) * w / width),
                    round((y + 0.5) * h / hot.shape[0]),
                )
                if physical not in stalled:
                    areas.append(
                        (float(hot[y, x]), physical, width, which, int(x), int(y))
                    )
        if not areas:
            break
        _, (cx, cy), sw, which, hx, hy = max(areas)
        hot = np.zeros((h, w), np.float32)
        ry, rx = np.indices((h, w))
        hot = np.exp(
            -((rx + 0.5 - cx) ** 2 + (ry + 0.5 - cy) ** 2) / (2 * (1.35 * w / sw) ** 2)
        )
        rank = []
        tape = []
        screen = np.empty_like(reference)
        screen[:] = model["background"]
        for i, row in enumerate(model["splats"]):
            p = precise_patch(row, (w, h))
            if p is None:
                tape.append(None)
                continue
            roi, k = p
            c = np.asarray(row["color"], np.float32)
            change = k[..., None] * (c - c[3] * screen[roi])
            screen[roi] += change
            tape.append((roi, k * c[3], np.max(abs(change), axis=2)))
        through = np.ones((h, w), np.float32)
        for i in reversed(range(len(tape))):
            if tape[i] is None:
                continue
            roi, alpha, change = tape[i]
            value = float(np.sum((change + 0.008 * alpha) * through[roi] * hot[roi]))
            through[roi] *= 1 - alpha
            if value > 0.005:
                rank.append((value, i))
        best = None
        local = {
            width: np.exp(
                -(
                    (np.arange(v.dims[0])[None, :] + 0.5 - cx * width / w) ** 2
                    + (np.arange(v.dims[1])[:, None] + 0.5 - cy * v.dims[1] / h) ** 2
                )
                / (2 * 1.35**2)
            )
            for width, v in boundary.views.items()
        }
        sh = maps[which][1].shape
        sl = np.s_[
            max(0, hy - 5) : min(sh[0], hy + 6), max(0, hx - 5) : min(sh[1], hx + 6)
        ]
        oy, ox = hy - sl[0].start, hx - sl[1].start
        refs = [
            (f[sl], tip[sl], near[sl], per, importance)
            for f, tip, near, per, importance in boundary.check.views[which // 2][1]
        ]
        for _, idx in sorted(rank, reverse=True)[:6]:
            rendered = Replacement(model, idx, boundary)
            candidates = []
            for alt in alterations(model["splats"][idx], w, h, sw):
                alt = quantize({"background": [0, 0, 0, 0], "splats": [alt]})["splats"][
                    0
                ]
                new = rendered.draw(alt)
                local_loss = sum(
                    float(
                        np.sum(
                            loc
                            * np.sum(
                                centred(new[width] - boundary.views[width].target) ** 2,
                                axis=2,
                            )
                        )
                    )
                    for width, loc in local.items()
                )
                on_screen = new[sw] if which % 2 else scaled_view(rounded(new[w]), sw)
                patch_heat = heat(refs, on_screen[sl])
                excess = float(
                    patch_heat[max(0, oy - 1) : oy + 2, max(0, ox - 1) : ox + 2].max()
                )
                candidates.append((6 * excess + 0.075 * local_loss, alt))
            for _, alt in sorted(candidates, key=lambda item: item[0])[:7]:
                new = rendered.draw(alt)
                newmaps = boundary.maps(new)
                score, top = boundary.badness(newmaps)
                if score >= previous - 0.00015:
                    continue
                total = boundary.full_score(new)
                if total > origin + 0.0028:
                    continue
                merit = score + 2 * max(0, total - origin)
                if best is None or merit < best[0]:
                    best = (merit, idx, alt, new, newmaps)
        if best:
            _, idx, alt, frames, maps = best
            rows = list(model["splats"])
            rows[idx] = alt
            model = {**model, "splats": rows}
            history.append((idx, cx, cy, round(peak, 4)))
            stalled.clear()
        else:
            stalled.add((cx, cy))
    return model, history
