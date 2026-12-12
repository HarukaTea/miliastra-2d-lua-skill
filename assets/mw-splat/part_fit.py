# SPDX-License-Identifier: MPL-2.0
"""Reassign native controls by the measured value of painting each source region."""
import numpy as np

from display_polish import NativeDisplayCheck, rank
from export_contour import exported_contour
from flat_seed import components
from island_fit import local_shapes
from joint_refine import fitted_colors
from local_projection import ProjectionFit
from low_count import resize_field
from material_fidelity import EdgeCheck, MaterialCheck, material_regions
from micro_detail import scaled_view
from native_layers import assess_native, compose, native_report, precise_patch, required_fidelity, solid_row
from part_regions import SourceParts
from strict_native import matte_error, rounded


CHANNELS = np.array([1., 1., 1., 3.5], np.float32)


def maximal_rects(allowed):
    """Enumerate enclosing rectangles of a binary grid in one histogram sweep."""
    h, w = allowed.shape
    heights = np.zeros(w + 1, int)
    rectangles = []
    for y in range(h):
        heights[:w] = (heights[:w] + 1)*allowed[y]
        stack = []
        for x, value in enumerate(heights):
            start = x
            while stack and stack[-1][1] > value:
                start, size = stack.pop()
                rectangles.append((start, y-size+1, x, y+1))
            if value and (not stack or stack[-1][1] < value):
                stack.append((start, value))
    return np.array(rectangles, dtype=int).reshape(-1, 4)


def layered_rects(codes, order, cap):
    """Only fully opaque later paint may hide an earlier rectangle."""
    future_opaque = (codes >> 24) == 255
    result = []
    for code in order:
        missing = codes == code
        future_opaque[missing] = False
        opaque = int(code) >> 24 == 255
        allowed = missing | future_opaque if opaque else missing.copy()
        rects = maximal_rects(allowed)
        while missing.any():
            if len(result) >= cap:
                return None
            x1, y1, x2, y2 = rects.T
            cumulative = np.pad(missing.astype(int), ((1,0),(1,0))).cumsum(0).cumsum(1)
            gains = cumulative[y2,x2] - cumulative[y1,x2] - cumulative[y2,x1] + cumulative[y1,x1]
            candidates = np.flatnonzero(gains == gains.max())
            areas = (x2[candidates]-x1[candidates])*(y2[candidates]-y1[candidates])
            a,b,c,d = rects[candidates[areas.argmin()]]
            ys, xs = np.where(missing[b:d, a:c])
            left, top, right, bottom = a+xs.min(), b+ys.min(), a+xs.max()+1, b+ys.max()+1
            result.append((left, top, right, bottom, code))
            missing[top:bottom, left:right] = False
            if not opaque and missing.any():
                rects = maximal_rects(missing)
    return result


def flat_rectangles(template, source, parts, cap, details=None):
    """Compile flat paint as native rectangles, respecting byte colour and coverage."""
    h, w = source.shape[:2]
    alpha = source[..., 3:]
    straight = np.concatenate((source[..., :3]/np.maximum(alpha, 1.e-6), alpha), axis=2)
    rgba = np.uint8(255*straight.clip(0, 1)+.5)
    codes = np.ascontiguousarray(rgba).view("<u4").reshape(h, w)
    palette, counts = np.unique(codes, return_counts=True)
    if len(palette) > min(192, cap+1):
        return None
    try_layers = len(palette) <= 48 and h*w <= 12000
    def rectangles(grid):
        active = {}
        result = []
        for y, line in enumerate(grid):
            cuts = np.r_[0, np.flatnonzero(line[1:] != line[:-1]) + 1, len(line)]
            current = {}
            for x1, x2 in zip(cuts[:-1], cuts[1:]):
                if not int(line[x1]) >> 24:
                    continue
                key = (int(x1), int(x2), int(line[x1]))
                current[key] = active.pop(key, y)
            result.extend((x1, top, x2, y, code) for (x1, x2, code), top in active.items())
            if not try_layers and len(result) + len(current) > cap:
                return None
            active = current
        result.extend((x1, top, x2, len(grid), code) for (x1, x2, code), top in active.items())
        return result
    horizontal = rectangles(codes)
    vertical = rectangles(codes.T)
    choices = [horizontal] if horizontal is not None and len(horizontal) <= cap else []
    if vertical is not None and len(vertical) <= cap:
        choices.append([(y1,x1,y2,x2,c) for x1,y1,x2,y2,c in vertical])
    if try_layers:
        colours = [p for p in np.argsort(-counts) if int(palette[p]) >> 24]
        order = [palette[p] for p in colours]
        layered = layered_rects(codes, order, min([cap, *[len(v)-1 for v in choices]]))
        if layered is not None:
            choices.append(layered)
        if details is not None:
            details.update(horizontal_runs=len(horizontal), vertical_runs=len(vertical),
                           covered_rectangles=len(layered) if layered is not None else None)
    if not choices:
        return None
    rows = []
    for x1, y1, x2, y2, code in min(choices, key=len):
        shape = solid_row("rectangle", (x1+x2)/2, (y1+y2)/2, (x2-x1)/2, (y2-y1)/2, 0., (w,h))
        px = min(parts.dims[0]-1, int((x1+x2)*.5*parts.dims[0]/w))
        py = min(parts.dims[1]-1, int((y1+y2)*.5*parts.dims[1]/h))
        # The centre/top-left of an undercoat may belong to a different upper layer.
        local_y, local_x = np.where(codes[y1:y2, x1:x2] == code)
        owner_labels = parts.labels[np.minimum(parts.dims[1]-1,(local_y+y1)*parts.dims[1]//h),
                                    np.minimum(parts.dims[0]-1,(local_x+x1)*parts.dims[0]//w)]
        owner = int(np.bincount(owner_labels).argmax()) if len(owner_labels) else int(parts.labels[py, px])
        color = np.array([(int(code) >> shift) & 255 for shift in (0,8,16,24)], np.float32)/255
        color[:3] *= color[3]
        rows.append({**shape, "color": color.tolist(), "part": owner})
    return {**template, "background": [0.,0.,0.,0.], "splats": rows, "pixel_grid": [w,h]}


def layer_costs(model, parts, weight):
    """Price removal on the final visible image, including all overlying ink."""
    target = parts.target
    screen = np.empty_like(target)
    screen[:] = model["background"]
    tape = []
    for row in model["splats"]:
        patch = precise_patch(row, parts.dims)
        if patch is None:
            tape.append(None)
            continue
        area, k = patch
        color = np.asarray(row["color"], np.float32)
        delta = k[..., None] * (color - color[3] * screen[area])
        tape.append((area, k * color[3], delta))
        screen[area] += delta
    through = np.ones(target.shape[:2], np.float32)
    error = target - screen
    rows = []
    for i in reversed(range(len(tape))):
        if tape[i] is None:
            rows.append((i, 0, 0.))
            continue
        area, alpha, delta = tape[i]
        delta = delta * through[area][..., None]
        ink = np.max(np.abs(delta), axis=2)
        by_part = np.bincount(parts.labels[area].ravel(), weights=ink.ravel(), minlength=parts.count+1)
        best = int(np.argmax(by_part[1:])) + 1
        owner = best if by_part[best] >= .51 * max(.001, by_part.sum()) else 0
        cost = float(np.einsum("ij,ijk,ijk,k->", weight[area], delta, 2*error[area]+delta, CHANNELS))
        rows.append((i, owner, cost))
        through[area] *= 1 - alpha
    return list(reversed(rows))


def shape_groups(parts, baseline):
    target, labels = parts.target, parts.labels
    diff = target - baseline
    scalar = np.maximum(np.max(abs(diff[..., :3] - .5*diff[..., 3:]), axis=2), 1.3*abs(diff[..., 3]))
    for owner in range(1, parts.count + 1):
        area = labels == owner
        groups = [(len(y), y, x) for y, x in components(area, 2)]
        atoms, scores = np.unique(parts.atoms[area], return_counts=True)
        for idx in np.argsort(-scores)[:10]:
            if scores[idx] < 3:
                continue
            y, x = np.where(area & (parts.atoms == atoms[idx]))
            groups.append((len(y), y, x))
        for cut in (.50, .78):
            high = np.quantile(scalar[area], cut)
            for y, x in components(area & (scalar > max(.025, high)), 2):
                groups.append((len(y)*(1+4*float(scalar[y, x].mean())), y, x))
        taken = set()
        for _, y, x in sorted(groups, key=lambda g: -g[0])[:22]:
            signature = (len(y), int(y.sum()), int(x.sum()), int(y.min()), int(x.min()))
            if signature in taken:
                continue
            taken.add(signature)
            yield owner, y, x


def fit_parts(initial, parts, focus, cap):
    target, dims = parts.target, parts.dims
    solid, flat, wash = material_regions(target)
    priority = resize_field(focus[..., None], dims)[..., 0]
    weight = 1 + 1.7*priority + 2.5*solid + 1.6*flat + 2*wash
    rows = layer_costs(initial, parts, weight)
    background = int(initial["background"][3] > .001)
    room = cap - background - len(rows)
    # If the current stack occupies the cap, start with a small exchange.
    # An outline or translucent undercoat can affect several apparent regions.
    release = 0 if room > 0 else min(4, max(1, round(.08 * len(rows))))
    keep_cost = max(0, len(rows) - release)
    drop = {i for i, _, _ in sorted(rows, key=lambda row: (row[2], row[0]))[:len(rows)-keep_cost]}
    core = [{**initial["splats"][i], "part": owner} for i, owner, _ in rows if i not in drop]
    model = {**initial, "splats": core}
    canvas = compose(model, *dims)
    support = np.bincount(parts.labels.ravel(), minlength=parts.count+1)
    owned = np.bincount([r["part"] for r in core], minlength=parts.count+1)
    owned[0] += background
    kept = owned.copy()
    bank = []
    for idx, owner, cost in rows:
        if idx not in drop or not owner:
            continue
        shape = initial["splats"][idx]
        patch = precise_patch(shape, dims)
        if patch is not None:
            area, k = patch
            ink = np.asarray(shape["color"], np.float32)
            bank.append((owner, shape, area, k, ink, ink))
    for owner, y, x in shape_groups(parts, canvas):
        a = target[y, x, 3]
        opacity = float(np.quantile(a, .85))
        tint = np.r_[target[y, x, :3].sum(axis=0) * opacity / max(.01, float(a.sum())), opacity].clip(0, 1)
        for shape in local_shapes(y, x, dims):
            patch = precise_patch(shape, dims)
            if patch is None:
                continue
            area, k = patch
            local = canvas[area]
            diff = target[area] - local
            options = fitted_colors(k, local, diff, weight[area], tint)
            def start_gain(ink):
                delta = k[..., None]*(ink-ink[3]*local)
                return float(np.einsum("ij,ijk,ijk,k->", weight[area], delta, 2*diff-delta, CHANNELS))
            ink = max(options, key=start_gain)
            bank.append((owner, shape, area, k, np.asarray(ink, np.float32), np.asarray(tint, np.float32)))
    under, over, awards = [], [], []
    cache = {}

    def evaluate(idx):
        owner, shape, area, k, ink, tint = bank[idx]
        local = canvas[area]
        residual = target[area] - local
        score = -1.
        winner = None
        choices = [(k[..., None]*(ink-ink[3]*local), ink, False)]
        if not background:
            choices.append(((k*(1-local[..., 3]))[..., None]*tint, tint, True))
        for delta, color, below in choices:
            gain = float(np.einsum("ij,ijk,ijk,k->", weight[area], delta, 2*residual-delta, CHANNELS))
            if gain > score:
                score, winner = gain, (color, below)
        return score, winner

    used = set()
    for _ in range(cap - int(kept.sum())):
        winner = None
        best = (.0, .0)
        for idx, (owner, _, area, _, _, _) in enumerate(bank):
            if idx in used:
                continue
            if idx not in cache:
                cache[idx] = evaluate(idx)
            gain, choice = cache[idx]
            if gain <= .0003:
                continue
            reserve = int(owned[owner] == 0 and support[owner] >= max(4, .002 * support[1:].sum()))
            if (reserve, gain) > best:
                best, winner = (reserve, gain), idx
        if winner is None:
            break
        owner, shape, area, k, _, _ = bank[winner]
        ink, below = cache[winner][1]
        local = canvas[area]
        if below:
            local += (k*(1-local[..., 3]))[..., None]*ink
        else:
            local += k[..., None]*(ink-ink[3]*local)
        (under if below else over).append({**shape, "part": owner, "color": ink.tolist()})
        used.add(winner)
        awards.append({"part": owner, "gain": round(best[1], 6), "below": bool(below)})
        owned[owner] += 1
        y, x = area
        for idx in list(cache):
            y2, x2 = bank[idx][2]
            if x2.start < x.stop and x.start < x2.stop and y2.start < y.stop and y.start < y2.stop:
                del cache[idx]
    return {**model, "splats": [*reversed(under), *core, *over]}, kept.tolist(), awards


def split_candidate(model, preview, stats, target, focus, width, preserve, measure, budget, *,
                    parts=None, exact_only=False):
    parts = parts or SourceParts(target, budget)
    info = {"backend": parts.backend, "trace_paths": parts.path_count, "region_count": parts.count,
            "working_size": parts.dims, "ceiling": budget, "selected": False}
    if parts.count < 2:
        return model, preview, stats, {**info, "reason": "one_visible_region"}
    exact_counts = {}
    exact = flat_rectangles(model, target, parts, budget, exact_counts)
    if exact_counts:
        info["rectangle_counts"] = exact_counts
    if exact_only and exact is None:
        return model, preview, stats, info
    materials, edges = MaterialCheck(target), EdgeCheck(target, width)
    display = NativeDisplayCheck(target, width)
    support = materials.support()
    h, w = target.shape[:2]
    view_width = min(width or w, w)
    reference_view = scaled_view(target, view_width)

    def evaluate(candidate, name):
        ir, pixels, measures = assess_native(candidate, w, h, materials, edges, measure)
        encoded = rounded(pixels)
        detail = native_report(ir, measures, stats["before"], support, name)
        issues = required_fidelity(detail["review"], preserve)
        saved = exported_contour(target, encoded, width)
        direct = display.measure(ir)
        marks = [saved["burr_regions"], saved["burr_regions_2x"], direct["burr_regions"], direct["burr_regions_2x"]]
        seam = parts.seams(encoded)
        matte = matte_error(reference_view, scaled_view(encoded, view_width))
        metric = {"issues": issues, "burr_regions": marks, "seam_error": seam, "two_matte_mae": matte,
                  "score": float(measures["score"]), "controls": detail["controls"]}
        quality = matte + .33*measures["score"] + .35*seam
        order = (int(bool(issues or sum(marks))), len(issues)+sum(marks), quality)
        detail["outline"] = {"before": stats["outline"]["after"], "after": saved, "changed": 1}
        return order, ir, pixels, detail, metric

    base = evaluate(model, stats["method"])
    if exact is not None:
        best = evaluate(exact, "exact_region_rectangles")
        kept = [0] * (parts.count + 1)
        awards = [{"part": r["part"]} for r in exact["splats"]]
    else:
        candidate, kept, awards = fit_parts(base[1], parts, focus, budget)
        best = evaluate(candidate, "region_budget")
    if awards and exact is None:
        projection = ProjectionFit(target, focus, width, preserve)
        for ir in projection.refine(best[1], 9):
            trial = evaluate(ir, "region_budget_projection")
            if trial[0] < best[0]:
                best = trial
    base_score, candidate_score = base[4], best[4]
    # Never trade passing alpha/edge gates for a better average score.
    # Also bound colour and seam regression against the identical-budget route.
    selected = (bool(awards) and (best[0] < base[0] or
                (best[0][:2] == base[0][:2] and best[0][2] <= base[0][2]+1.e-6
                 and candidate_score["controls"] < base_score["controls"]))
                and candidate_score["two_matte_mae"] <= base_score["two_matte_mae"]+.006
                and candidate_score["seam_error"] <= base_score["seam_error"]+.010)
    region_list = []
    offset = best[3]["background_controls"]
    for owner in range(parts.count + 1):
        indices = ([1] if owner == 0 and offset else []) + [
            i+1+offset for i, row in enumerate(best[1]["splats"]) if row["part"] == owner]
        yy, xx = np.where(parts.labels == owner)
        bounds = [int(xx.min()), int(yy.min()), int(xx.max())+1, int(yy.max())+1] if owner and len(xx) else None
        region_list.append({"id": owner, "bounds": bounds, "pixels": int(len(xx)) if owner else 0,
                            "retained": kept[owner], "awarded": sum(a["part"] == owner for a in awards),
                            "controls": len(indices), "draw_indices": indices})
    info.update(selected=selected, before=base_score, candidate=candidate_score, parts=region_list, awards=awards)
    if selected:
        return best[1], best[2], best[3], info
    return model, preview, stats, info
