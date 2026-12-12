# SPDX-License-Identifier: MPL-2.0
"""Fit corrective paint shapes to coherent residuals in opaque illustrated material."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

import numpy as np
from compact_native import frame_row
from layer_sweep import source_pairs, local_scores
from material_fidelity import erode
from native_layers import precise_patch
from ramp_refine import encode
from settle_tips import Boundary


def residual_paint(target, frame):
    inside = erode((target[..., 3] > 0.965) & (frame[..., 3] > 0.94))
    base = frame[..., :3] / np.maximum(frame[..., 3:], 0.001)
    desired = target[..., :3] / np.maximum(target[..., 3:], 0.001)
    change = desired - base
    minimum = np.where(
        change >= 0,
        change / np.maximum(1 - base, 0.001),
        -change / np.maximum(base, 0.001),
    ).max(2)
    # A slightly more opaque solution keeps noise in almost-black paint from
    # determining the hue by itself. The real input is still used for all scoring.
    alpha = np.clip(1.35 * minimum, 0, 1) * inside
    alpha[np.max(abs(change), axis=2) < 0.014] = 0
    rgb = np.clip(change + base * alpha[..., None], 0, alpha[..., None])
    rgb[alpha == 0] = 0
    return np.dstack((rgb, alpha)).astype(np.float32)


def trained_shapes(target, frame, quantity, learn, scratch):
    residual = residual_paint(target, frame)
    if np.count_nonzero(residual[..., 3] > 0.06) < 16:
        return []
    with tempfile.TemporaryDirectory(prefix="paint-residual-", dir=scratch) as name:
        folder = Path(name)
        source = folder / "remaining.png"
        encode(residual).save(source)
        try:
            subprocess.run(
                [
                    str(learn),
                    "--input",
                    str(source),
                    "--output",
                    str(folder),
                    "--splats",
                    str(quantity),
                    "--iters",
                    "1650",
                    "--refine",
                    "570",
                    "--seed",
                    "71",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                env={**os.environ, "RUST_LOG": "warn"},
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            # The preceding, already checked fit is still available for export.
            import warnings

            warnings.warn(
                f"Skipped optional residual paint training ({exc})", RuntimeWarning
            )
            return []
        return json.loads((folder / "splats.json").read_text(encoding="utf8"))["splats"]


def patches_for(row, checker):
    result = {}
    for w, v in checker.views.items():
        p = precise_patch(frame_row(row, v.factor), v.dims)
        if not p:
            continue
        (y, x), k = p
        t, l = max(0, y.start - 2), max(0, x.start - 2)
        b, r = min(v.dims[1], y.stop + 2), min(w, x.stop + 2)
        if not k.any():
            continue
        pad = np.zeros((b - t, r - l), np.float32)
        pad[y.start - t : y.stop - t, x.start - l : x.stop - l] = k
        roi = np.s_[t:b, l:r]
        wt = v.weight[roi]
        edges = [
            (lo[1:], hi[1:], weight)
            for lo, hi, weight in source_pairs(v.target[roi], wt)
        ]
        result[w] = roi, pad, wt, edges
    return result


def solve_tint(patches, frames, checker):
    mass = 0.0
    cross = np.zeros(3)
    alpha_mass = 0.0
    rhs = np.zeros(4)

    def accumulate(ink, opacity, residual, weight):
        nonlocal mass, alpha_mass
        wi = weight * ink
        mass += float(np.sum(wi * ink))
        cross[:] += np.einsum("hw,hwc->c", wi, opacity[..., :3])
        alpha_mass += float(np.einsum("hw,hwc,hwc->", weight, opacity, opacity))
        rhs[:3] += np.einsum("hw,hwc->c", wi, residual[..., :3])
        rhs[3] += float(np.einsum("hw,hwc,hwc->", weight, opacity, residual))

    for w, (roi, k, wt, edges) in patches.items():
        base = frames[w][roi]
        residual = (checker.views[w].target[roi] - base).copy()
        residual[..., :3] -= 0.5 * residual[..., 3:]
        residual[..., 3] *= 1.15
        opacity = k[..., None] * np.concatenate(
            (0.5 * base[..., 3:] - base[..., :3], 1.15 * (1 - base[..., 3:])), axis=2
        )
        accumulate(k, opacity, residual, wt)
        for lo, hi, weight in edges:
            accumulate(
                k[hi] - k[lo],
                opacity[hi] - opacity[lo],
                residual[hi] - residual[lo],
                weight,
            )
    if mass < 1.0e-10:
        return 0.0, None
    denom = max(1.0e-12, alpha_mass - cross @ cross / mass)
    free = (rhs[3] - cross @ rhs[:3] / mass) / denom
    alphas = (
        np.unique(
            np.rint(255 * np.clip([free, 0.15, 0.30, 0.5, 0.75, 1.0], 1 / 255, 1))
        )
        / 255
    )
    # Each quantized opacity gets its own bounded optimal RGB.
    rgb = (rhs[:3] - alphas[:, None] * cross) / mass
    straight = np.rint(255 * np.clip(0.5 + rgb / alphas[:, None], 0, 1)) / 255
    centered = alphas[:, None] * (straight - 0.5)
    gains = (
        2 * centered @ rhs[:3]
        + 2 * rhs[3] * alphas
        - mass * (centered**2).sum(1)
        - 2 * alphas * (centered @ cross)
        - alpha_mass * alphas**2
    )
    j = int(np.argmax(gains))
    return float(gains[j]), [*(straight[j] * alphas[j]), float(alphas[j])]


def without_layer(index, tapes, checker):
    frames = {}
    cost = 0.0
    for w, v in checker.views.items():
        _, screen, changes = tapes[w]
        f = screen.copy()
        p = changes[index]
        if p is not None:
            (y, x), change = p
            f[y, x] -= change
            roi = np.s_[
                max(0, y.start - 2) : min(v.dims[1], y.stop + 2),
                max(0, x.start - 2) : min(w, x.stop + 2),
            ]
            score = local_scores(
                np.stack((screen[roi], f[roi])), v.target[roi], v.weight[roi]
            )
            cost += float(score[1] - score[0])
        frames[w] = f
    return cost, frames


def insert(frames, patches, color):
    next_frames = frames.copy()
    c = np.asarray(color, np.float32)
    for w, (roi, k, _, _) in patches.items():
        f = frames[w].copy()
        f[roi] += k[..., None] * (c - c[3] * f[roi])
        next_frames[w] = f
    return next_frames


def fit_glazes(model, target, focus, display, cap, learn, scratch, *, rounds=2):
    h, w = target.shape[:2]
    if max(h, w) > 256 or not 24 <= len(model["splats"]) <= 384:
        return
    checker = Boundary(target, display, model, focus)
    frames = checker.frames(model)
    if checker.badness(checker.maps(frames))[1] > 0.145:
        return
    bg = int(model["background"][3] > 0.001)
    remaining = cap - len(model["splats"]) - bg
    if remaining < 0:
        return
    for epoch in range(rounds):
        ns = min(82, max(28, round(len(model["splats"]) * 0.24), remaining + 12))
        rows = trained_shapes(target, frames[w], ns, learn, scratch)
        options = [(row, patches_for(row, checker)) for row in rows]
        eligible = list(range(len(options)))
        original = len(model["splats"])
        steps = 0
        for turn in range(min(40, max(12, remaining + 10))):
            if not eligible:
                break
            holes = {
                vw: int(
                    np.count_nonzero(
                        v.solid & (np.rint(frames[vw][..., 3] * 255) < 230)
                    )
                )
                for vw, v in checker.views.items()
            }
            if remaining > 0:
                removal = [(0.0, None, frames)]
            elif original:
                tapes = {
                    vw: v.removals(model, effects=True)
                    for vw, v in checker.views.items()
                }
                costs = sum(t[0] for t in tapes.values())
                prices = []
                for i in np.argsort(costs[:original])[:12]:
                    cost, cut = without_layer(i, tapes, checker)
                    prices.append((cost, int(i), cut))
                removal = sorted(prices, key=lambda q: q[0])[:3]
            else:
                break
            winner = None
            for cost, i, cut in removal:
                ranks = []
                for j in eligible:
                    gain, paint = solve_tint(options[j][1], cut, checker)
                    if paint is not None and gain - cost > 1.0e-7:
                        ranks.append((gain - cost, j, paint))
                for merit, j, paint in sorted(ranks, key=lambda q: -q[0]):
                    if winner is not None and merit <= winner[0]:
                        break
                    changed = insert(cut, options[j][1], paint)
                    if any(
                        np.count_nonzero(
                            v.solid & (np.rint(changed[vw][..., 3] * 255) < 230)
                        )
                        > holes[vw]
                        for vw, v in checker.views.items()
                    ):
                        continue
                    if checker.badness(checker.maps(changed))[1] > 0.14495:
                        continue
                    winner = merit, i, j, paint, changed
                    break
            if winner is None:
                break
            _, i, j, paint, frames = winner
            chosen = model["splats"].copy()
            if i is not None:
                del chosen[i]
                original -= 1
            else:
                remaining -= 1
            chosen.append({**options[j][0], "color": paint})
            eligible.remove(j)
            model = {**model, "splats": chosen}
            steps += 1
            yield model, {"round": epoch + 1, "stroke": steps, "free_slots": remaining}
        if not steps:
            break
