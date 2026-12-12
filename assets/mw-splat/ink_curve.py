# SPDX-License-Identifier: MPL-2.0
"""Rebuild a deliberately focused flat-ink region, pricing each connected stroke separately."""

import math
import numpy as np
from curve_caps import ellipse_geometry, ellipse_k
from flat_seed import components
from ink_marks import section_seeds
from island_fit import skeleton_paths


def seeds_for(mask, points):
    seeds = [ellipse_geometry(points)]
    for n in (2, 3, 5):
        seeds.extend(section_seeds(points, n))
    for path in skeleton_paths(mask):
        path = path[:, ::-1] + 0.5

        def split(p):
            a, b = p[0], p[-1]
            delta = b - a
            t = np.clip((p - a) @ delta / max(0.01, delta @ delta), 0, 1)
            dist = np.linalg.norm(p - (a + t[:, None] * delta), axis=1)
            pivot = int(np.argmax(dist))
            if (
                len(p) > 4
                and 0 < pivot < len(p) - 1
                and (dist[pivot] > 0.62 or np.linalg.norm(delta) < 1.0)
            ):
                split(p[: pivot + 1])
                split(p[pivot:])
                return
            length = np.linalg.norm(delta)
            if length < 0.60:
                return
            u = np.clip((points - a) @ delta / max(0.1, length**2), 0.0, 1.0)
            r = np.linalg.norm(points - (a + u[:, None] * delta), axis=1)
            thick = max(0.65, min(4.5, np.sum(r < 3.3) / max(2.0, length * 2)))
            seeds.append(
                np.array(
                    [
                        *(0.5 * (a + b)),
                        length * 0.57 + 0.35,
                        thick + 0.25,
                        -math.atan2(delta[1], delta[0]),
                    ]
                )
            )

        split(path)
    return seeds


def joint_ellipses(params, xx, yy, target, steps):
    params = np.array(params, float, copy=True)

    def masks(rows):
        return np.stack([ellipse_k(row, xx, yy) for row in rows])

    damping = 0.003
    for _ in range(steps):
        k = masks(params)
        transmit = 1 - k
        pred = 1 - np.prod(transmit, axis=0)
        res = target - pred
        old = float(res @ res)
        prefix = np.vstack((np.ones_like(xx), np.cumprod(transmit[:-1], axis=0)))
        suffix = np.vstack(
            (np.cumprod(transmit[:0:-1], axis=0)[::-1], np.ones_like(xx))
        )
        jac = []
        for row, through in zip(params, prefix * suffix):
            for j, step in enumerate(
                (0.14, 0.14, 0.14, 0.14, 0.14 / max(row[2], row[3]))
            ):
                lo = row.copy()
                hi = row.copy()
                lo[j] -= step
                hi[j] += step
                jac.append(
                    through
                    * (ellipse_k(hi, xx, yy) - ellipse_k(lo, xx, yy))
                    / (2 * step)
                )
        J = np.stack(jac)
        lhs = J @ J.T
        rhs = J @ res
        delta = np.linalg.solve(
            lhs + np.diag(np.maximum(0.05, np.diag(lhs)) * damping + 0.0001), rhs
        ).reshape(-1, 5)
        delta[:, :4] = np.clip(delta[:, :4], -2.1, 2.1)
        delta[:, 4] = np.clip(delta[:, 4], -0.17, 0.17)
        accepted = False
        for f in (1.0, 0.45, 0.16):
            trial = params + f * delta
            trial[:, 2:4] = np.maximum(0.44, trial[:, 2:4])
            q = target - (1 - np.prod(1 - masks(trial), axis=0))
            new = float(q @ q)
            if new < old - 1e-6:
                accepted = True
                params = trial
                break
        damping = max(0.0002, damping * 0.72) if accepted else min(10.0, damping * 5)
        if not accepted and damping >= 1.0:
            break
    pred = 1 - np.prod(1 - masks(params), axis=0)
    return params, pred, float(np.sum((target - pred) ** 2))


def component_options(coverage, mask, maximum):
    yy, xx = np.indices(mask.shape)
    xx = xx.ravel() + 0.5
    yy = yy.ravel() + 0.5
    target = coverage.ravel().astype(float)
    ys, xs = np.nonzero(mask)
    points = np.column_stack((xs + 0.5, ys + 0.5))
    if len(points) < 3:
        return []
    bank = seeds_for(mask, points)
    bank = [s for s in bank if np.isfinite(s).all() and min(s[2:4]) >= 0.35]
    if not bank:
        return []
    # The empty choice allows an unimportant speck to yield its slot to the
    # end of an eye or the bend in a mouth. Each cost uses actual coverage.
    params = np.empty((0, 5))
    pred = np.zeros_like(target)
    choices = [(float(target @ target), params.copy())]
    for n in range(1, maximum + 1):
        positive = (target - pred).reshape(mask.shape) > 0.29
        candidates = list(bank)
        for py, px in components(positive, 3):
            candidates.append(ellipse_geometry(np.column_stack((px + 0.5, py + 0.5))))
        residual = target - pred

        def merit(row):
            k = (1 - pred) * ellipse_k(row, xx, yy)
            return float(k @ (2 * residual - k))

        ordered = sorted(
            ((merit(s), i) for i, s in enumerate(candidates)), reverse=True
        )
        best = None
        for gain, idx in ordered[:2]:
            if gain <= 0.002:
                continue
            joined = np.vstack((params, candidates[idx]))
            trial, p, err = joint_ellipses(joined, xx, yy, target, 10)
            if best is None or err < best[0]:
                best = (err, trial, p)
        if best is None or choices[-1][0] - best[0] < 0.025:
            break
        err, params, pred = best
        choices.append((err, params.copy()))
        if err < 0.022 * len(points):
            break
    return choices
