# SPDX-License-Identifier: MPL-2.0
"""Exchange visible native geometry between two independently fitted drawings."""
import json
import os
import subprocess
from pathlib import Path

import numpy as np

from illustration_fit import (assessment, compose, precise_patch, quantize, reference,
                              refine, remove_costs, render_in_order, resized, support_opacity,
                              visible, weights)
from illustration_focus import focal_weight
from material_fidelity import erode

VERSION = "2026-12-02-03"
LEARNER = Path(__file__).resolve().parent / "win64" / ("upstream-" + VERSION) / "learn.exe"


def protected(row):
    return any(k in row for k in ("feature", "region_fit", "ink_group"))


def best_pigment(under, residual, mask, importance):
    """Weighted least squares through the overpaint, in premultiplied RGBA."""
    weighted = importance * mask
    squared = weighted * mask
    mass = float(squared.sum())
    if mass < .15:
        return None
    pull = np.einsum("ij,ijk->k", weighted, residual)
    mean = np.einsum("ij,ijk->k", squared, under) / mass
    # Adding alpha replaces the underpaint and fills its missing alpha.
    rgb = under[..., :3]
    free = 1 - under[..., 3]
    curvature = (np.einsum("ij,ijk,ijk->", squared, rgb, rgb)
                 + 3 * np.sum(squared * free * free))
    slope = (-np.einsum("ij,ijk,ijk->", weighted, rgb, residual[..., :3])
             + 3 * np.sum(weighted * free * residual[..., 3]))
    variance = curvature - mass * (mean[:3] @ mean[:3])
    alpha = np.clip((slope + pull[:3] @ mean[:3]) / max(1e-8, variance), 0, 1)
    # Endpoints cover ink clipped by the native colour gamut.
    alphas = np.array([alpha, (alpha+1)*.5, 1.])
    pigment = np.clip(pull[:3] / mass + alphas[:, None] * mean[:3], 0, alphas[:, None])
    gains = (2 * (pigment @ pull[:3] + alphas * slope)
             - mass * (pigment * pigment).sum(axis=1)
             + 2 * alphas * mass * (pigment @ mean[:3]) - alphas**2 * curvature)
    i = int(np.argmax(gains))
    if gains[i] <= 0 or alphas[i] < .5/255:
        return None
    return float(gains[i]), [*pigment[i], alphas[i]]


def exchange(base, donor, source, cap, pair, origin):
    target = reference(source, 244)
    dims = target.shape[1::-1]
    priority = weights(target) * focal_weight(target, pair)
    # Compare a removal against the RGB and alpha terms used to fit its replacement.
    channel_scale = np.array([1., 1., 1., np.sqrt(3.)], np.float32)
    pool = [(row, precise_patch(row, dims)) for row in donor["splats"]]
    rows = list(base["splats"])
    limit = min(30, max(2, round(cap * .20)))
    for _ in range(limit):
        if not pool:
            break
        stack = {**base, "splats": rows}
        kept = rows.copy()
        if len(rows) >= cap:
            frame, changes = visible(stack, dims)
            allowed = [i for i, row in enumerate(rows) if not protected(row)]
            if not allowed:
                break
            costs = remove_costs(target * channel_scale, priority, frame * channel_scale,
                                 [None if v is None else (v[0], v[1]*channel_scale) for v in changes])
            cut = min(allowed, key=costs.__getitem__)
            del kept[cut]
            removal = costs[cut]
        else:
            removal = 0.
        n = len(kept)
        levels = sorted({n//3, (n*2)//3, n})
        under, through, frame = render_in_order({**base, "splats": kept}, dims, levels)
        residual = target - frame
        best = None
        for j, (_, patch) in enumerate(pool):
            if patch is None:
                continue
            area, kernel = patch
            for level in levels:
                fit = best_pigment(under[level][area], residual[area],
                                   kernel * through[level][area], priority[area])
                if fit is not None and (best is None or fit[0] > best[0]):
                    best = fit[0], j, level, fit[1]
        if best is None or best[0] <= max(.002, removal * 1.015):
            break
        _, j, level, color = best
        row, _ = pool.pop(j)
        # Imported geometry is independent of any semantic group in the donor stack.
        shape = {key: row[key] for key in ("pos", "size", "scale", "rot", "kind") if key in row}
        kept.insert(level, {**shape, "color": color, "geometry_from": origin})
        rows = kept
    return quantize({**base, "splats": rows})


def metrics(model, source, pair):
    from illustration_seams import seam_stats
    target = reference(source, 480)
    frame = compose(model, *target.shape[1::-1])
    core = erode(target[..., 3] >= .98, 2)
    outside = erode(target[..., 3] <= .012, 2)
    alpha = frame[..., 3]
    score = .4 * assessment(model, source, pair, 208) + .6 * assessment(model, source, pair, 480)
    data = {"score": float(score), "core_holes": int(np.sum(core & (alpha < .90))),
            "spill": int(np.sum(outside & (alpha > .10)))}
    jumps = []
    for width in (160, 640):
        side = min(768, max(1, round(width * max(source.size) / source.width)))
        sample = reference(source, side)
        drawing = compose(model, *sample.shape[1::-1])
        jumps.append(seam_stats(sample, drawing)["new_jumps"])
    data["quiet_jumps"] = jumps
    if pair:
        focal = focal_weight(target, pair) > 2
        if focal.any():
            data["focal_rmse"] = float(np.sqrt(np.mean((target[focal]-frame[focal])**2)))
    return data


def combine(local, upstream, source, cap, pair, work):
    result = local
    initial = metrics(local, source, pair)
    record = {"selected": "local", "candidates": {"local": initial}}
    best = initial["score"]
    soft_retry = None
    tolerance = max(2, round(np.prod(reference(source, 480).shape[:2]) * .00012))
    def consider(candidate, label, origin):
        nonlocal best, result, soft_retry
        candidate, _ = support_opacity(candidate, source, cap)
        summary = metrics(candidate, source, pair)
        summary["imported"] = sum(row.get("geometry_from") == origin for row in candidate["splats"])
        summary["ridge_search_controls"] = sum(bool(row.get("ridge_search")) for row in candidate["splats"])
        record["candidates"][label] = summary
        admissible = all(n <= old + max(2, round(old * .06))
                         for n, old in zip(summary["quiet_jumps"], initial["quiet_jumps"]))
        if (not admissible and summary["score"] < best
                and (soft_retry is None or summary["score"] < soft_retry[0])):
            soft_retry = summary["score"], candidate, label, origin
        if (admissible and summary["score"] < best and summary["core_holes"] <= initial["core_holes"] + tolerance
                and summary["spill"] <= initial["spill"] + tolerance
                and summary.get("focal_rmse", 0) <= initial.get("focal_rmse", 0) * 1.003):
            result, best = candidate, summary["score"]
            record["selected"] = label
        return candidate
    # A portrait's annotated features can only be edited on their existing base.
    routes = [(local, upstream, "local", "upstream")]
    if not pair:
        routes.append((upstream, local, "upstream", "local"))
    for base, donor, name, origin in routes:
        mixed = exchange(base, donor, source, cap, pair, origin)
        added = sum(row.get("geometry_from") == origin for row in mixed["splats"])
        if not added:
            continue
        hold = [i for i, row in enumerate(mixed["splats"]) if protected(row)]
        travel = np.array([2.5, 2.5, .21, .21, .16, .38, .38, .22, .22, .22, .22])
        fine = refine(mixed, source, 384, 175, work, rate=.68, aa=1.35, edge=.5,
                      pair=pair, frozen_rows=hold, movement=travel, clean_weight=.22)
        for suffix, candidate in (("exchange", mixed), ("refined", fine)):
            consider(candidate, name + "_" + suffix, origin)
    if cap >= 18:
        from illustration_ridge_exchange import fill_ridges
        from illustration_shape_sweep import adapt_profiles
        origin = "local" if record["selected"].startswith("upstream") else "upstream"
        donor = local if origin == "local" else upstream
        start_label = record["selected"]
        start = result
        ridges = fill_ridges(result, donor, source, pair, cap, work)
        ridge_label = start_label + "_ridges"
        ridges = consider(ridges, ridge_label, origin)
        # A new ridge can initially worsen the fit at its ends. Refit nearby
        # paint before judging whether the complete stroke earns its controls.
        for label, candidate in ((ridge_label, ridges), (start_label, start)):
            for step, side in enumerate((285,420)):
                changed = adapt_profiles(candidate, source, pair, side)
                hold = [i for i,row in enumerate(changed["splats"]) if protected(row)]
                changed = refine(changed,source,350+76*step,230,work,rate=.69,aa=1.22,
                                 edge=.48,clean_weight=.28,pair=pair,frozen_rows=hold)
                candidate = consider(changed, f"{label}_profiles_{step+1}", origin)
    if soft_retry is not None and soft_retry[0] < best:
        _, seed, label, origin = soft_retry
        hold = [i for i,row in enumerate(seed["splats"]) if protected(row)]
        for strength in (5.,24.):
            cleaned = refine(seed,source,390,200,work,rate=.6,aa=1.25,edge=.42,
                             clean_weight=strength,pair=pair,frozen_rows=hold)
            consider(cleaned, label + f"_clean_{strength:g}", origin)
    return result, record


def fit_hybrid(local, source, budget, pair, work, iterations, fine):
    cap = budget - int(local["background"][3] >= .5/255)
    if not local["splats"]:
        return local, {"selected": "local", "status": "empty foreground"}
    if not 2 <= cap <= 256:
        return local, {"selected": "local", "status": "outside exchange range"}
    if not LEARNER.is_file():
        return local, {"selected": "local", "status": "optional upstream learner missing"}
    print("Comparing upstream geometry and source edges...", flush=True)
    upstream, status = learn_upstream(source, cap, local["background"], work, iterations, fine, 1536)
    if upstream is None:
        return local, {"selected": "local", **status}
    model, report = combine(local, upstream, source, cap, pair, work)
    return model, {"upstream": VERSION, **report}


def learn_upstream(source, cap, background, work, iterations, fine, side):
    directory = work / "upstream"
    directory.mkdir()
    train = resized(source, side)
    train.save(directory / "source.png")
    try:
        run = subprocess.run([LEARNER, "-i", "source.png", "-o", ".", "-n", str(cap),
                              "--iters", str(iterations), "--refine", str(fine), "--seed", "171"],
                             cwd=directory, capture_output=True, env={**os.environ, "RUST_LOG": "warn"})
    except OSError as error:
        return None, {"status": "upstream unavailable", "error": str(error)}
    if run.returncode:
        return None, {"status": "upstream unavailable", "exit_code": run.returncode}
    upstream = quantize(json.loads((directory/"splats.json").read_text(encoding="utf8")))
    upstream["aspect_ratio"] = source.width / source.height
    if background[3] == 0:
        upstream["background"] = [0., 0., 0., 0.]
    elif upstream["background"][3] != 1:
        upstream["background"] = background.copy()
    return upstream, {}
