# SPDX-License-Identifier: MPL-2.0
"""Fit continuous, measured hair shading while preserving visible facial features."""

import math
import numpy as np
from PIL import Image, ImageFilter
from illustration_fit import reference, weights, visible, remove_costs
from illustration_seams import seam_stats
from native_layers import compose, quantize, precise_patch
from low_count import shape_row


def tracks(mask):
    live = []
    complete = []
    for y, line in enumerate(mask):
        ends = np.flatnonzero(np.diff(np.r_[False, line, False]))
        runs = [
            (lo, hi) for lo, hi in zip(ends[::2], ends[1::2]) if 1 <= hi - lo < mask.shape[1] * 0.23
        ]
        # At branches continue the band with the greatest intersection. This
        # keeps neighbouring locks separate when a highlight interrupts one.
        links = []
        for j, tr in enumerate(live):
            _, left, right = tr[-1]
            shift = 0 if len(tr) < 3 else 0.25 * (left + right - tr[-3][1] - tr[-3][2])
            for k, (lo, hi) in enumerate(runs):
                overlap = min(hi, right + shift) - max(lo, left + shift)
                if overlap >= -0.45 and abs((lo + hi - left - right) * 0.5 - shift) < 2.7 + 0.32 * (
                    right - left
                ):
                    links.append((overlap / max(hi - lo, right - left), j, k))
        current = [[] for _ in runs]
        taken = set()
        for _, j, k in sorted(links, reverse=True):
            if j not in taken and not current[k]:
                current[k] = live[j]
                taken.add(j)
        complete.extend(tr for j, tr in enumerate(live) if j not in taken and len(tr) >= 8)
        for tr, (lo, hi) in zip(current, runs):
            tr.append((y, lo, hi))
        live = current
    return complete + [tr for tr in live if len(tr) >= 8]


def hair_zone(rgb, pair):
    h, w = rgb.shape[:2]
    y, x = np.mgrid[:h, :w] + 0.5
    span = np.linalg.norm((np.array(pair[1][:2]) - pair[0][:2]) * [w, h])
    if span < 20:
        return np.zeros((h, w), bool)
    xm = np.mean([q[0] for q in pair]) * w
    ym = np.mean([q[1] for q in pair]) * h
    lateral = abs(x - xm) / span
    zone = (y < ym - span * 0.12) | (lateral > 0.85 + 0.10 * np.minimum(1, (y - ym) / span))
    for ex, ey, rx, ry, _ in pair:
        zone &= ((x / w - ex) / (rx * 1.24)) ** 2 + ((y / h - ey) / (ry * 1.13)) ** 2 > 1
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    return zone & (lum < 0.85) & (np.max(rgb, axis=2) - np.min(rgb, axis=2) < 0.62)


def strongest_path(field):
    h, w = field.shape
    shifts = (-2, -1, 0, 1, 2)
    state = np.zeros((5, w), np.float32)
    back = np.zeros((h, 5, w), np.int8)
    win = (0.0, 0, 0, 0)
    for y, row in enumerate(field):
        new = []
        for j, dx in enumerate(shifts):
            prev = np.roll(state, dx, axis=1) - 0.032 * abs(np.arange(5)[:, None] - j)
            if dx > 0:
                prev[:, :dx] = 0
            elif dx < 0:
                prev[:, dx:] = 0
            ids = np.argmax(prev, axis=0)
            best = np.max(prev, axis=0)
            score = np.maximum(0, best + row - 0.012 - 0.007 * abs(dx))
            back[y, j] = np.where(best > 0, ids, -1)
            new.append(score)
        state = np.asarray(new)
        j, x = np.unravel_index(state.argmax(), state.shape)
        if state[j, x] > win[0]:
            win = (state[j, x], y, j, x)
    _, y, j, x = win
    points = []
    while y >= 0 and 0 <= x < w:
        points.append((x, y))
        prev = back[y, j, x]
        if prev < 0:
            break
        x -= shifts[j]
        j = int(prev)
        y -= 1
    return np.array(points[::-1])


def strokes(points, field, rgb, sign, reach):
    h, w = field.shape
    x, y = points.T
    if len(x) < 0.13 * h:
        return []
    # Discard intervals with no source pigment and smooth subpixel stair steps.
    m = np.clip(np.arange(-reach, reach + 1) + x[:, None], 0, w - 1)
    tone = field[y[:, None], m]
    strength = sign * (tone - tone[:, [reach]])
    off = np.maximum(0.0, 0.4 * np.maximum(strength[:, 0], strength[:, -1])[:, None] - strength)
    width = 2 * np.clip(np.sum(off, axis=1) / (np.maximum(0.001, off.max(1)) * 2), 0.55, reach)
    pieces = []

    def split(a, b):
        yy = y[a:b]
        xx = x[a:b]
        wd = width[a:b]
        slope, center = np.polyfit(yy - yy.mean(), xx, 1)
        norm = math.hypot(slope, 1)
        model = slope * (yy - yy.mean()) + center
        if np.quantile(abs(model - xx) / norm, 0.86) > max(1.25, np.median(wd) * 0.28) and b - a > 20:
            mid = (a + b) // 2
            split(a, mid + 1)
            split(mid, b)
            return
        if len(xx) < 7:
            return
        col = rgb[yy, xx]
        pig = np.median(col, axis=0)
        brush = shape_row(
            (
                xx.mean() + 0.5,
                yy.mean() + 0.5,
                len(yy) * norm * 0.64,
                max(0.83, np.median(wd) * 0.74 / norm),
                -math.atan2(1, slope),
                0.98,
            ),
            (w, h),
        )
        pieces.append({**brush, "color": [*pig, 1.0], "region_fit": "long hair shading"})

    split(0, len(x))
    return pieces if 0 < len(pieces) <= 6 else []


def add_flow(model, src, pair):
    if len(pair) != 2 or len(model["splats"]) < 80 or src.getchannel("A").getextrema() != (255, 255):
        return model, {}
    t = reference(src, 320)
    h, w = t.shape[:2]
    dims = w, h
    rgb = t[..., :3]
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    old = compose(model, w, h)
    draw = old[..., :3] @ np.array([0.27, 0.54, 0.19])
    hair = hair_zone(rgb, pair)
    y, x = np.mgrid[:h, :w]
    span = (pair[1][0] - pair[0][0]) * w
    stop = y < min(q[1] for q in pair) * h - span * 0.15
    zone = hair & stop
    if zone.sum() < 0.04 * w * h:
        return model, {}

    def ridge(v, reach, sign):
        return np.minimum(
            sign * (np.roll(v, reach, axis=1) - v), sign * (np.roll(v, -reach, axis=1) - v)
        )

    banks = []
    for sign in (1, -1):
        for reach in (3, 7, 12):
            real = ridge(lum, reach, sign)
            paint = ridge(draw, reach, sign)
            field = np.where(
                zone,
                0.40 * np.maximum(-0.10, real) + 0.6 * np.clip(real - np.maximum(0, paint), -0.10, 0.4),
                -0.8,
            )
            field[:, :reach] = field[:, -reach:] = -0.8
            for _ in range(5):
                p = strongest_path(field)
                if len(p) < 3:
                    break
                xx, yy = p.T
                rr = strokes(p, lum, rgb, sign, reach)
                if rr:
                    banks.append((rr, xx, yy))
                for offset in range(-max(reach, 4), max(reach, 4) + 1):
                    field[yy, np.clip(xx + offset, 0, w - 1)] = -0.24
    wt = weights(t)
    current = model
    spent = 0
    while banks and spent < 12:
        frame, delta = visible(current, dims)
        cost = remove_costs(t, wt, frame, delta)
        donors = []
        for i, q in enumerate(current["splats"]):
            tag = q.get("region_fit")
            if (
                q.get("feature")
                or q.get("ink_group")
                or tag
                in (
                    "measured eye",
                    "eye aperture",
                    "hair fringe",
                    "connected stroke",
                    "cloth fold",
                    "material shade",
                    "ear tint",
                    "strand highlight",
                    "hair ribbon",
                    "long hair shading",
                )
            ):
                continue
            if delta[i]:
                a, v = delta[i]
                mag = abs(v[..., :3]).max(2)
                if tag == "measured eye" and (mag > 0.08).sum() > 20:
                    continue
                cost[i] += 0.10 * mag.sum()
            donors.append((max(0, cost[i]), i))
        donors.sort()
        best = None
        for j, (rr, xx, yy) in enumerate(banks):
            n = len(rr)
            if n > len(donors) or n + spent > 12:
                continue
            patch = [precise_patch(q, dims) for q in rr]
            if any(z is None for z in patch):
                continue
            l = min(z[0][1].start for z in patch)
            r = max(z[0][1].stop for z in patch)
            u = min(z[0][0].start for z in patch)
            b = max(z[0][0].stop for z in patch)
            area = np.s_[u:b, l:r]
            paint = frame[area][..., :3].copy()
            for q, (a, k) in zip(rr, patch):
                tile = paint[a[0].start - u : a[0].stop - u, a[1].start - l : a[1].stop - l]
                tile += k[..., None] * (q["color"][:3] - tile)
            dd = paint - frame[area][..., :3]
            err = rgb[area] - frame[area][..., :3]
            gain = np.sum(wt[area][..., None] * dd * (2 * err - dd))
            # Value long, continuous source contrast as well as filled area.
            py = yy - u
            px = xx - l
            active = (py >= 0) & (py < b - u) & (px >= 0) & (px < r - l)
            py = py[active]
            px = px[active]
            if not len(px):
                continue
            ridge_gain = np.sum(abs(err[py, px]) - abs((err - dd)[py, px]))
            merit = (gain + ridge_gain * 0.72 - sum(z[0] for z in donors[:n])) / n
            if merit > 0.2 and (best is None or merit > best[0]):
                best = merit, j
        if best is None:
            break
        _, j = best
        rr, _, _ = banks.pop(j)
        indices = {i for _, i in donors[: len(rr)]}
        cand = quantize(
            {**model, "splats": [q for i, q in enumerate(current["splats"]) if i not in indices] + rr}
        )
        new = compose(cand, w, h)
        if (
            abs(new - t).mean() > abs(frame - t).mean()
            or abs(new - t)[zone].mean() >= abs(frame - t)[zone].mean()
        ):
            continue
        current = cand
        spent += len(rr)
    return (current, {"controls": spent}) if spent else (model, {})


def ribbons(rgb, mask):
    h, w = mask.shape
    lum = rgb @ np.array([0.27, 0.54, 0.19])
    image = Image.fromarray(np.uint8(lum * 255 + 0.5))
    bands = []
    for rad in (0.022, 0.046):
        high = lum - np.asarray(image.filter(ImageFilter.GaussianBlur(w * rad))) / 255.0
        for sign in (1, -1):
            for cut in (0.020, 0.053):
                for track in tracks((high * sign > cut) & mask):
                    if len(track) < h * 0.09:
                        continue
                    arr = np.array(track)
                    width = arr[:, 2] - arr[:, 1]
                    if np.median(width) < w * 0.011 or np.median(width) > 0.65 * len(track):
                        continue
                    for a, b in [
                        (0, len(arr)),
                        (0, round(0.65 * len(arr))),
                        (round(0.35 * len(arr)), len(arr)),
                    ]:
                        tr = arr[a:b]
                        if len(tr) < h * 0.08:
                            continue
                        yy, lo, hi = tr.T
                        xx = (lo + hi) * 0.5
                        pieces = []

                        def portion(j, k):
                            ys = yy[j:k]
                            xs = xx[j:k]
                            ww = hi[j:k] - lo[j:k]
                            slope, intercept = np.polyfit(ys - ys.mean(), xs, 1)
                            norm = math.hypot(1.0, slope)
                            thick = np.median(ww) / norm
                            off = abs(xs - np.polyval([slope, intercept], ys - ys.mean())) / norm
                            if np.quantile(off, 0.85) > max(1.6, 0.32 * thick) and k - j > 22:
                                mid = (j + k) // 2
                                portion(j, mid + 1)
                                portion(mid, k)
                                return
                            if (k - j) * norm < 1.7 * thick:
                                return
                            cx = np.clip(xs.astype(int), 0, w - 1)
                            ink = np.median(rgb[ys, cx], axis=0)
                            # Soft transverse edges and tapered ends keep a
                            # broad lock legible without adding an ink outline.
                            brush = shape_row(
                                (
                                    xs.mean(),
                                    ys.mean() + 0.5,
                                    len(ys) * norm * 0.66,
                                    max(1.6, thick * 0.88),
                                    -math.atan2(1, slope),
                                    0.98,
                                ),
                                (w, h),
                            )
                            pieces.append({**brush, "color": [*ink, 1.0], "region_fit": "hair ribbon"})

                        portion(0, len(tr))
                        if 0 < len(pieces) <= 4:
                            bands.append(pieces)
    return bands


def add_silk(m, src, pair):
    if len(pair) != 2 or len(m["splats"]) < 80 or src.getchannel("A").getextrema() != (255, 255):
        return m, {}
    t = reference(src, 336)
    h, w = t.shape[:2]
    dims = w, h
    rgb = t[:, :, :3]
    mask = hair_zone(rgb, pair)
    base = compose(m, w, h)
    # Include both flanks of each observed colour band in the cost.
    priority = weights(t)
    allbands = ribbons(rgb, mask)
    candidates = []
    for rr in allbands:
        pp = [precise_patch(q, dims) for q in rr]
        if any(z is None for z in pp):
            continue
        l = max(0, min(v[0][1].start for v in pp) - 2)
        r = min(w, max(v[0][1].stop for v in pp) + 2)
        u = max(0, min(v[0][0].start for v in pp) - 2)
        b = min(h, max(v[0][0].stop for v in pp) + 2)
        a = np.s_[u:b, l:r]
        layer = np.zeros((b - u, r - l, 4), np.float32)
        for q, (reg, k) in zip(rr, pp):
            field = layer[reg[0].start - u : reg[0].stop - u, reg[1].start - l : reg[1].stop - l]
            field += k[..., None] * (q["color"] - field)
        if np.sum(layer[..., 3] * ~mask[a]) > 0.115 * np.sum(layer[..., 3]):
            continue
        candidates.append((rr, a, layer))
    if not candidates:
        return m, {}
    y, x = np.mgrid[:h, :w] + 0.5
    eyes = np.zeros_like(mask)
    for cx, cy, rx, ry, _ in pair:
        eyes |= ((x / w - cx) / rx) ** 2 + ((y / h - cy) / ry) ** 2 < 1.15
    current = m
    spent = 0
    bands = 0
    while candidates and spent < min(15, len(m["splats"]) // 10):
        full, delta = visible(current, dims)
        donors = []
        costs = remove_costs(t, priority, full, delta)
        for i, q in enumerate(current["splats"]):
            tag = q.get("region_fit")
            if (
                tag in ("hair ribbon", "cloth base", "cloth fold", "material shade")
                or q.get("ink_group")
                or q.get("feature")
                or tag
                in ("ear tint", "measured eye", "eye aperture", "connected stroke", "long hair shading")
            ):
                continue
            cost = costs[i]
            if delta[i]:
                a, v = delta[i]
                magnitude = abs(v[..., :3]).max(2)
                if tag in ("hair fringe", "strand highlight") and (magnitude > 0.07).sum() > 1:
                    continue
                if tag in ("measured eye", "eye aperture") and (magnitude > 0.09).sum() > 24:
                    continue
                if q.get("feature") and magnitude.sum() > 1.0:
                    continue
                # Charge for losing a visible silhouette anywhere in the picture.
                cost += 0.048 * np.sum(magnitude) + 0.27 * np.sum(magnitude * eyes[a])
            donors.append((max(0.0, float(cost)), i))
        donors.sort()
        if not donors:
            break
        choice = None
        for j, (rr, a, k) in enumerate(candidates):
            n = len(rr)
            if n > len(donors) or n + spent > min(15, len(m["splats"]) // 10):
                continue
            old = full[a][..., :3]
            change = k[..., :3] - k[..., 3, None] * old
            residual = rgb[a] - old
            energy = np.sum(priority[a][..., None] * change**2)
            if energy < 0.01:
                continue
            dot = np.sum(priority[a][..., None] * change * residual)
            # Use the measured tone, attenuating a ribbon when it crosses a dark root.
            alpha = float(np.clip(dot / energy, 0.0, 1.0))
            if alpha < 0.4:
                continue
            change = alpha * change
            gain = float(np.sum(priority[a][..., None] * change * (2 * residual - change)))
            for axis in (0, 1):
                v = np.diff(change, axis=axis)
                e = np.diff(residual, axis=axis)
                gain += 1.1 * float(np.sum(v * (2 * e - v)))
            debit = sum(z[0] for z in donors[:n])
            merit = (gain - debit) / n
            if merit > 0.19 and (choice is None or merit > choice[0]):
                choice = (merit, j, alpha)
        if choice is None:
            break
        _, j, alpha = choice
        rr, a, _ = candidates.pop(j)
        remove = {i for _, i in donors[: len(rr)]}
        newrr = [{**q, "color": [*np.multiply(q["color"][:3], alpha), alpha]} for q in rr]
        trial = quantize(
            {**m, "splats": [q for i, q in enumerate(current["splats"]) if i not in remove] + newrr}
        )
        frame = compose(trial, w, h)
        diff = abs(frame - t)[..., :3]
        old = abs(full - t)[..., :3]
        if (
            diff[mask].mean() >= old[mask].mean()
            or diff.mean() > old.mean() + 0.00002
            or diff[eyes].mean() > abs(base - t)[..., :3][eyes].mean() + 0.00055
        ):
            continue
        current = trial
        spent += len(rr)
        bands += 1
    return (current, {"ribbons": bands, "controls": spent}) if spent else (m, {})


def balance(old, new, src, pair):
    target = reference(src, 350)
    h, w = target.shape[:2]
    dims = w, h
    orig = compose(old, w, h)
    fr = compose(new, w, h)
    hair = hair_zone(target[..., :3], pair)
    y, x = np.mgrid[:h, :w] + 0.5
    mid = np.mean([p[:2] for p in pair], axis=0)
    span = abs(pair[0][0] - pair[1][0]) * w
    face = (
        (abs(x - mid[0] * w) < span * 1.1)
        & (y > mid[1] * h - span * 0.12)
        & (y < mid[1] * h + span * 1.12)
        & ~hair
    )
    mouth = (
        face
        & (abs(x - mid[0] * w) < span * 0.35)
        & (y > mid[1] * h + span * 0.36)
        & (y < mid[1] * h + span * 0.79)
    )
    desired = fr[..., :3].copy()
    # Bring any incidental change outside the hair back to the pre-exchange drawing.
    desired[face] = orig[..., :3][face]
    wt = (0.8 + face * 0.8 + mouth * 6).astype(np.float32)
    rows = new["splats"]
    trans = np.ones((h, w), np.float32)
    layers = []
    ids = []
    for i in range(len(rows) - 1, -1, -1):
        q = rows[i]
        patch = precise_patch(q, dims)
        if patch is None:
            continue
        a, k = patch
        alpha = q["color"][3]
        amount = k * trans[a] * alpha
        if (
            q.get("region_fit") in (None, "skin wash")
            and not q.get("feature")
            and not q.get("ink_group")
            and (amount * face[a]).sum() > 12
        ):
            co = np.zeros((h, w), np.float32)
            co[a] = amount
            layers.append(co.ravel())
            ids.append(i)
        trans[a] *= 1 - k * alpha
    if not ids:
        return new
    mat = np.stack(layers)
    wb = mat * wt.ravel()
    normal = wb @ mat.T
    normal += np.diag(0.018 * np.diag(normal) + 0.35)
    delta = np.linalg.solve(normal, wb @ (desired - fr[..., :3]).reshape(-1, 3))
    rr = rows.copy()
    for i, ds in zip(ids, delta):
        col = np.array(rr[i]["color"])
        col[:3] = np.clip(col[:3] + col[3] * np.clip(ds, -0.065, 0.065), 0, col[3])
        rr[i] = {**rr[i], "color": col.tolist()}
    cand = quantize({**new, "splats": rr})
    render = compose(cand, w, h)
    return (
        cand
        if abs(render - orig)[mouth].mean() < abs(fr - orig)[mouth].mean()
        and abs(render - target).mean() <= abs(fr - target).mean() + 0.00005
        else new
    )


def finish_hair(model, source, pair):
    if len(pair) != 2 or len(model["splats"]) < 80 or source.getchannel("A").getextrema() != (255, 255):
        return model, {}
    candidate, ribbon = add_silk(model, source, pair)
    candidate, flow = add_flow(candidate, source, pair)
    if not (flow or ribbon):
        return model, {}
    candidate = balance(model, candidate, source, pair)
    if len(model["splats"]) != len(candidate["splats"]):
        return model, {}
    # Verify the exported geometry at a different resolution from the search.
    target = reference(source, 468)
    h, w = target.shape[:2]
    before = compose(model, w, h)
    after = compose(candidate, w, h)
    mask = hair_zone(target[..., :3], pair)
    if not mask.any():
        return model, {}
    original_error = np.abs(before - target)[..., :3].mean(2)
    candidate_error = np.abs(after - target)[..., :3].mean(2)
    if (
        candidate_error[mask].mean() >= original_error[mask].mean()
        or candidate_error.mean() >= original_error.mean()
    ):
        return model, {}
    for cx, cy, rx, ry, _ in pair:
        y, x = np.ogrid[:h, :w]
        eye = (((x + 0.5) / w - cx) / rx) ** 2 + (((y + 0.5) / h - cy) / ry) ** 2 < 0.8
        if eye.any() and candidate_error[eye].mean() > original_error[eye].mean() + 0.001:
            return model, {}
    previous = seam_stats(target, before)
    updated = seam_stats(target, after)
    if (
        updated["new_jumps"] > previous["new_jumps"]
        or updated["supported_edges"] < 0.985 * previous["supported_edges"]
    ):
        return model, {}
    return candidate, {
        "long_shading_controls": flow.get("controls", 0),
        "soft_ribbons": ribbon.get("ribbons", 0),
        "ribbon_controls": ribbon.get("controls", 0),
    }
