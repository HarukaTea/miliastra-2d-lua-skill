# SPDX-License-Identifier: MPL-2.0
"""Fit two-paint artwork or compact a previously exported native paint program."""

import argparse
import json
import math
import os
from pathlib import Path
import tempfile

import numpy as np
from PIL import Image

from clean_ladder import clean_ladder
from compact_native import compact_steps
from display_polish import NativeDisplayCheck, at_display_size
from dual_paint import dual_fit, planes
from edge_ink import recover_contrast
from export_contour import exported_contour
from fit_edges import interior_focus, normalised_rgba
from ink_retention import InteriorMarks
from layer_sweep import fit_visible_layers, refit_footprints
from glaze_fit import fit_glazes
from material_fidelity import EdgeCheck, MaterialCheck, erode
from micro_detail import scaled_view, sprite_score
from multiscale_fit import fit_display_views
from paint_strokes import refine_strokes, refit_inner_geometry
from native_layers import (
    IDS,
    compose,
    lua_module,
    native_report,
    quantize,
    required_fidelity,
)
from ramp_refine import encode
from settle_tips import settle_tips
from strict_native import matte_error, rounded
from surface_finish import SurfaceReview, fill_core
from tip_overpaint import patch_tips
from tone_fit import tune_paint
from thin_paint import thin_paint
from visible_detail import display_detail


def count(model):
    return len(model["splats"]) + int(model["background"][3] >= 0.5 / 255)


def read_seed(path, target):
    seed = json.loads(path.read_text(encoding="utf-8-sig"))
    h, w = target.shape[:2]
    if not math.isclose(float(seed["aspect_ratio"]), w / h, rel_tol=0.002):
        raise ValueError(
            "The original PNG and the native seed must have the same aspect ratio."
        )
    if not isinstance(seed["splats"], list):
        raise ValueError("Invalid native layer list.")
    for paint in [seed["background"], *(row["color"] for row in seed["splats"])]:
        rgba = np.asarray(paint, dtype=float)
        if (
            rgba.shape != (4,)
            or not np.isfinite(rgba).all()
            or np.any(rgba < -1e-6)
            or rgba[3] > 1.0 + 1e-6
            or np.any(rgba[:3] > rgba[3] + 1e-6)
        ):
            raise ValueError(
                "Native paint must contain four finite premultiplied RGBA channels."
            )
    for row in seed["splats"]:
        if row.get("kind", "splat") not in IDS:
            raise ValueError("Unknown native shape.")
        for key, n in (("pos", 2), ("size", 2), ("scale", 2), ("color", 4)):
            v = np.array(row[key], float)
            if v.shape != (n,) or not np.isfinite(v).all():
                raise ValueError("Invalid native geometry or paint.")
            if key in ("size", "scale") and np.any(v <= 0):
                raise ValueError("Invalid native size.")
        if not math.isfinite(row["rot"]):
            raise ValueError("Invalid native angle.")
    return quantize(seed)


class Audit:
    def __init__(self, target, display, focus, seed):
        self.target = target
        self.h, self.w = target.shape[:2]
        self.focus = focus
        self.detail_focus = interior_focus(target)
        self.width = display
        self.material = MaterialCheck(target)
        self.edges = EdgeCheck(target, display)
        self.display = NativeDisplayCheck(target, display)
        self.support = self.material.support()
        self.seed_views = self.views(seed)
        self.solid_masks = {
            w: erode(ref[..., 3] >= 0.98) for w, (ref, _) in self.seed_views.items()
        }
        self.seed_profile = self.profile(self.seed_views)
        self.first = self.measures(rounded(compose(seed, self.w, self.h)))

    def measures(self, image):
        return {
            **sprite_score(
                self.target, image, self.width, self.detail_focus, interior=True
            ),
            **self.material.measure(image),
            **self.edges.measure(image),
        }

    def views(self, model):
        views = {}
        for w in dict.fromkeys((self.w, self.width, 2 * self.width)):
            h = max(1, round(self.h * w / self.w))
            if model.get("pixel_grid") == [self.w, self.h] and w % self.w == 0:
                f = w // self.w
                ref = np.repeat(np.repeat(self.target, f, 0), f, 1)
            else:
                ref = self.target if w == self.w else scaled_view(self.target, w)
            views[w] = ref, at_display_size(model, w, h)
        return views

    def profile(self, views):
        out = {}
        for w, (ref, frame) in views.items():
            priority = (
                self.focus
                if w == self.w
                else scaled_view(self.focus[..., None], w)[..., 0]
            )
            select = priority > 0.65
            delta = frame - ref
            on_focus = (
                float(
                    np.mean(
                        [
                            np.mean(abs(delta[..., :3] - b * delta[..., 3:])[select])
                            for b in (0.13, 0.88)
                        ]
                    )
                )
                if select.any()
                else None
            )
            out[w] = {
                "two_matte_mae": matte_error(ref, frame),
                "focus_mae": on_focus,
                "solid_below_90": int(
                    np.count_nonzero(
                        self.solid_masks[w] & (np.rint(frame[..., 3] * 255) < 230)
                    )
                ),
            }
        return out

    def inspect(self, model, seed, metadata):
        model = quantize(model)
        frame = compose(model, self.w, self.h)
        raw = rounded(frame)
        metrics = self.measures(raw)
        native = native_report(
            model, metrics, self.first, self.support, "compressed_native_paint"
        )
        saved = exported_contour(self.target, raw, self.width)
        direct = self.display.measure(model)
        issues = required_fidelity(native["review"], True)
        current = self.views(model)
        profile = self.profile(current)
        fidelity = list(issues)
        for w, p in profile.items():
            seed_p = self.seed_profile[w]
            if (
                p["two_matte_mae"] > seed_p["two_matte_mae"] + 0.009
                and "two_matte_regression" not in fidelity
            ):
                fidelity.append("two_matte_regression")
            if (
                p["focus_mae"] is not None
                and p["focus_mae"] > seed_p["focus_mae"] + 0.006
                and "focus_regression" not in fidelity
            ):
                fidelity.append("focus_regression")
        if seed.get("pixel_grid") == [self.w, self.h]:
            for w, (_, candidate) in current.items():
                old = self.seed_views[w][1]
                if not np.array_equal(
                    np.asarray(encode(old)), np.asarray(encode(candidate))
                ):
                    fidelity.append("pixel_exact_regression")
                    break
        marks = [
            v[k] for v in (saved, direct) for k in ("burr_regions", "burr_regions_2x")
        ]
        quality = sum(
            p["two_matte_mae"] + (p["focus_mae"] or 0) for p in profile.values()
        )
        rank = (
            len(fidelity),
            sum(marks),
            max(saved["peak_burr"], direct["peak_burr"]),
            quality,
        )
        report = {
            "budget": metadata["ceiling"],
            "native": native,
            "edge_gate": {
                "passed": not any(marks),
                "subject": "native",
                "widths": [self.width, 2 * self.width],
                "exported": saved,
                "native_display": direct,
            },
            "fidelity_gate": {
                "passed": not fidelity,
                "issues": fidelity,
                "exported": metrics,
            },
            "compression": {
                **metadata,
                "seed_profiles": self.seed_profile,
                "output_profiles": profile,
            },
            "display_detail": display_detail(self.target, model, self.width),
        }
        return rank, model, frame, report


def solve(seed, target, focus, width, ceiling, source_info, *, allow_intermediate=True):
    seed = quantize(seed)
    initial = count(seed)
    audit = Audit(target, width, focus, seed)
    info = {"seed_controls": initial, "ceiling": ceiling, **source_info}
    model = seed
    if initial > ceiling:
        model, pricing = next(compact_steps(seed, target, focus, width, [ceiling]))
        info["removal_and_fusion"] = pricing
    trials = []

    def consider(candidate, details):
        if count(candidate) > ceiling:
            return None
        result = audit.inspect(candidate, seed, {**info, **details})
        trials.append(result)
        return result

    first = consider(model, {"stage": "direct"})

    def accepted(result):
        return result is not None and result[0][0] == result[0][1] == 0

    if accepted(first) or seed.get("pixel_grid"):
        return first
    if initial > ceiling and audit.display.small:
        lighter = seed
        for reduced in clean_ladder(seed, target, focus, width, ceiling):
            lighter = reduced
        if count(lighter) == ceiling:
            checked = consider(lighter, {"stage": "clean_removals"})
            if accepted(checked):
                return checked
    # Refit the lower count at three resolutions, then correct only remaining
    # unsupported tips. Colour and opacity are rechecked after quantization.
    steps = 132 if count(model) >= 96 else 76
    for trial in fit_display_views(
        model, target, audit.detail_focus, width, True, steps=steps
    ):
        consider(quantize(trial), {"stage": "joint_display_refit"})
    passing = [q for q in trials if accepted(q)]
    if passing:
        return min(passing, key=lambda q: q[0][-1])
    anchor = min(trials, key=lambda q: q[0])
    if not audit.display.small:
        return anchor
    clean, edits = settle_tips(anchor[1], target, focus, width, steps=36)
    result = consider(clean, {"stage": "boundary_refit", "adjusted_tips": len(edits)})
    if accepted(result):
        return result
    # Corrections can temporarily use a few working slots. Only a program
    # back inside the hard ceiling is eligible to export.
    working = clean
    extra = max(3, min(16, ceiling // 11))
    repairs = 0
    for _ in range(3):
        spare = ceiling + extra - count(working)
        working, added = patch_tips(working, target, focus, width, max(0, spare))
        repairs += len(added)
        reduced = working
        if count(reduced) > ceiling:
            for candidate in clean_ladder(working, target, focus, width, ceiling):
                reduced = candidate
        checked = consider(
            reduced,
            {
                "stage": "boundary_repair",
                "adjusted_tips": len(edits),
                "repair_layers": repairs,
            },
        )
        if accepted(checked):
            return checked
        working, more = settle_tips(working, target, focus, width, steps=20)
        edits += more
        if not (added or more):
            break
    if allow_intermediate and initial - ceiling >= 12:
        intermediate = ceiling + max(6, round((initial - ceiling) / 3))
        upper = solve(
            seed,
            target,
            focus,
            width,
            intermediate,
            source_info,
            allow_intermediate=False,
        )
        if accepted(upper):
            lighter = upper[1]
            for reduced in clean_ladder(lighter, target, focus, width, ceiling):
                lighter = reduced
            checked = consider(
                lighter,
                {
                    "stage": "progressive_clean_removals",
                    "intermediate_controls": count(upper[1]),
                },
            )
            if accepted(checked):
                return checked
    return min(trials, key=lambda q: q[0])


def write_output(output, result):
    rank, model, frame, report = result
    output.mkdir(parents=True, exist_ok=True)
    content = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    if rank[0] or rank[1]:
        review = Path(tempfile.mkdtemp(prefix="edge-review-", dir=output))
        (review / "report.json").write_text(content, encoding="utf8")
        encode(frame).save(review / "candidate.png")
        print(
            f"Review required. {rank[1]} extra marks, fidelity {report['fidelity_gate']['issues']}. {review}",
            flush=True,
        )
        return 3 if rank[1] else 4
    with tempfile.TemporaryDirectory(prefix="native-write-", dir=output) as folder:
        temp = Path(folder)
        (temp / "native.json").write_text(
            json.dumps(model, allow_nan=False), encoding="utf8"
        )
        (temp / "native.lua").write_text(lua_module(model), encoding="utf8")
        encode(frame).save(temp / "native.png")
        (temp / "report.json").write_text(content, encoding="utf8")
        for name in ("native.json", "native.lua", "native.png", "report.json"):
            os.replace(temp / name, output / name)
    print(
        f"Wrote {count(model)}/{report['budget']} native controls to {output}",
        flush=True,
    )
    return 0


def finish_coverage(result, seed, target, focus, width):
    rank, model, _, report = result
    if (
        rank[:2] != (0, 0)
        or model.get("pixel_grid")
        or not model["splats"]
        or not report["native"]["after"]["holes_below_90pct"]
        or not NativeDisplayCheck(target, width).small
    ):
        return result
    audit = Audit(target, width, focus, seed)
    review = SurfaceReview(target, width, audit.measures, report["native"], True)
    start = review.inspect(model)
    refined, state, edits = fill_core(model, start, review, start)
    if not edits:
        return result
    metadata = {
        **report["compression"],
        "opaque_core": {
            "widths": list(review.references),
            "before": start["holes"],
            "after": state["holes"],
            "edits": edits,
        },
    }
    checked = audit.inspect(refined, seed, metadata)
    if checked[0][:2] != (0, 0):
        return result
    previous = report["compression"]["output_profiles"]
    profiles = checked[3]["compression"]["output_profiles"]
    if any(
        v["focus_mae"] is not None
        and v["focus_mae"] > previous[w]["focus_mae"] + 0.0015
        for w, v in profiles.items()
    ):
        return result
    return checked


def protect_marks(result, marks, seed, target, focus, width, source):
    rank, model, _, report = result
    if marks is None or rank[:2] != (0, 0):
        return result
    missing = marks.losses(model)
    before = len(missing)
    best_missing = before
    protected = {}
    if missing:
        audit = Audit(target, width, focus, seed)
        ceiling = count(model)
        for _ in range(3):
            previous = len(protected)
            protected.update((item[0], item) for item in missing)
            if len(protected) == previous:
                break
            priority = focus + marks.weights(protected.values())
            trial = solve(
                seed, target, priority, width, ceiling, source, allow_intermediate=False
            )
            meta = {**trial[3]["compression"], "ceiling": report["budget"]}
            checked = audit.inspect(trial[1], seed, meta)
            unresolved = marks.losses(checked[1])
            if checked[0][:2] == (0, 0) and (len(unresolved), checked[0][-1]) < (
                best_missing,
                result[0][-1],
            ):
                result = checked
                best_missing = len(unresolved)
            missing = unresolved
            if not missing:
                break
    rank, model, frame, report = result
    remaining = marks.losses(model)
    report["compression"]["interior_marks"] = {
        "source_supported": len(marks.marks),
        "lost_before": before,
        "lost_after": len(remaining),
        "reweighted": len(protected),
    }
    if remaining:
        report["fidelity_gate"]["passed"] = False
        report["fidelity_gate"]["issues"].append("lost_internal_paint")
        rank = (rank[0] + 1, *rank[1:])
    return rank, model, frame, report


def paint_score(report):
    detail = report["display_detail"]
    return sum(
        report["compression"]["output_profiles"][int(w)]["two_matte_mae"]
        - 0.22 * (v["inner_contrast"]["retained_contrast"] or 0)
        for w, v in detail.items()
    )


def try_detail_thinning(result, seed, target, focus, width, ceiling, marks, source):
    if count(seed) <= ceiling:
        return result
    trial = seed
    for trial in thin_paint(seed, target, focus, width, ceiling, marks):
        pass
    if count(trial) != ceiling:
        return result
    audit = Audit(target, width, focus, seed)
    info = {**source, "seed_controls": count(seed), "ceiling": ceiling}
    info["stage"] = "detail_preserving_thinning"
    info["protected_thinning"] = {
        "removed": count(seed) - ceiling,
        "observed_marks": len(marks.marks),
    }
    best = (
        paint_score(result[3])
        if result[0][:2] == (0, 0) and not marks.losses(result[1])
        else float("inf")
    )
    for proposal, settings in [(trial, {}), *tune_paint(trial, target, focus, width)]:
        if marks.losses(proposal):
            continue
        checked = audit.inspect(proposal, seed, {**info, "thinning_color": settings})
        if checked[0][:2] != (0, 0):
            continue
        score = paint_score(checked[3])
        if score < best - 1.0e-5:
            result, best = checked, score
    return result


def polish_paint(
    result, seed, target, focus, width, ceiling, marks, *, learn=None, scratch=None
):
    if marks is None or result[0][:2] != (0, 0):
        return result
    start = result[3]
    first = count(result[1])
    audit = Audit(target, width, focus, seed)
    profiles = start["compression"]["output_profiles"]

    best_score = paint_score(start)

    def inspect(trial, details):
        nonlocal result, best_score
        if marks.losses(trial):
            return
        checked = audit.inspect(trial, seed, details)
        if checked[0][:2] != (0, 0):
            return
        current = checked[3]["compression"]["output_profiles"]
        for w, base_detail in start["display_detail"].items():
            before = base_detail["inner_contrast"]["retained_contrast"]
            after = checked[3]["display_detail"][w]["inner_contrast"][
                "retained_contrast"
            ]
            if before is not None and after is not None and after < before - 0.001:
                return
        if any(
            p["two_matte_mae"] > profiles[w]["two_matte_mae"] + 0.0008
            or p["solid_below_90"] > profiles[w]["solid_below_90"]
            or (
                p["focus_mae"] is not None
                and p["focus_mae"] > profiles[w]["focus_mae"] + 0.001
            )
            for w, p in current.items()
        ):
            return
        candidate_score = paint_score(checked[3])
        if candidate_score < best_score - 1.0e-5:
            result, best_score = checked, candidate_score

    last = None
    step = 0

    def stroke_details(trial, step):
        added = count(trial) - first
        return {
            **start["compression"],
            "stage": "paint_stroke_refit",
            "paint_strokes": {
                "starting_controls": first,
                "added": added,
                "exchanged": step - added,
            },
        }

    for step, trial in enumerate(
        refine_strokes(result[1], target, focus, width, ceiling, exchange=True), 1
    ):
        last = trial
        if step % 6 == 0:
            inspect(trial, stroke_details(trial, step))
    if last is not None and step % 6:
        inspect(last, stroke_details(last, step))
    prior = result[3]["compression"]
    for trial, settings in refit_inner_geometry(result[1], target, focus, width):
        inspect(
            trial,
            {
                **prior,
                "stage": "interior_geometry_refit",
                "interior_geometry": settings,
            },
        )
    for iteration in range(3):
        previous = best_score
        prior = result[3]["compression"]
        for trial, settings in fit_visible_layers(
            result[1], target, focus, width, steps=92 if iteration == 0 else 68
        ):
            inspect(
                trial,
                {
                    **prior,
                    "stage": "layer_visibility_refit",
                    "visible_layer_pass": {"iteration": iteration + 1, **settings},
                },
            )
        prior = result[3]["compression"]
        for trial, settings in tune_paint(result[1], target, focus, width):
            inspect(
                trial,
                {
                    **prior,
                    "stage": "multiscale_paint_color",
                    "paint_color_pass": {"iteration": iteration + 1, **settings},
                },
            )
        if previous - best_score < 0.00065:
            break
    prior = result[3]["compression"]
    for trial, settings in refit_footprints(result[1], target, focus, width):
        inspect(
            trial, {**prior, "stage": "brush_footprint", "brush_footprint": settings}
        )
    if learn is not None and learn.is_file() and scratch is not None:
        prior = result[3]["compression"]
        anchor = result
        final = None
        steps = 0
        for steps, (trial, settings) in enumerate(
            fit_glazes(result[1], target, focus, width, ceiling, learn, scratch), 1
        ):
            final = (
                trial,
                {**prior, "stage": "residual_paint", "residual_paint": settings},
            )
            if steps == 1 or steps % 4 == 0:
                inspect(*final)
        if final and steps > 1 and steps % 4:
            inspect(*final)
        if result is not anchor:
            prior = result[3]["compression"]
            for trial, settings in tune_paint(result[1], target, focus, width):
                inspect(
                    trial,
                    {
                        **prior,
                        "stage": "residual_color_refit",
                        "residual_color_refit": settings,
                    },
                )
    return result


def recover_painted_contrast(result, seed, target, focus, width, marks):
    """Preserve the approved silhouette while restoring visible source-colour transitions."""
    if marks is None or result[0][:2] != (0, 0):
        return result
    baseline = result[3]
    audit = Audit(target, width, focus, seed)
    profiles = baseline["compression"]["output_profiles"]
    material = baseline["fidelity_gate"]["exported"]
    best_score = paint_score(baseline)
    for trial, settings in recover_contrast(result[1], target, focus, width):
        if marks.losses(trial):
            continue
        metadata = {**baseline["compression"], "stage": "visible_edge_ink", "edge_ink": settings}
        checked = audit.inspect(trial, seed, metadata)
        if checked[0][:2] != (0, 0):
            continue
        report = checked[3]
        current = report["compression"]["output_profiles"]
        if any(
            p["two_matte_mae"] > profiles[w]["two_matte_mae"] + 0.00045
            or (p["focus_mae"] is not None and p["focus_mae"] > profiles[w]["focus_mae"] + 0.00045)
            for w, p in current.items()
        ):
            continue
        detail = report["display_detail"]
        if any(
            previous["inner_contrast"]["retained_contrast"] is not None
            and detail[w]["inner_contrast"]["retained_contrast"]
            < previous["inner_contrast"]["retained_contrast"] - 0.0004
            for w, previous in baseline["display_detail"].items()
        ):
            continue
        new_material = report["fidelity_gate"]["exported"]
        if any(new_material[k] > material[k] + 0.00065 for k in ("flat_roughness", "flat_color_error")):
            continue
        score = paint_score(report)
        if score < best_score - 1.0e-5:
            result, best_score = checked, score
    return result


def optimize_program(
    seed,
    target,
    focus,
    width,
    ceiling,
    source,
    *,
    preserve_detail,
    automatic,
    learn,
    scratch,
):
    result = solve(seed, target, focus, width, ceiling, source)
    marks = None
    if not seed.get("pixel_grid") and NativeDisplayCheck(target, width).small:
        marks = InteriorMarks(target, seed, width)
        if preserve_detail:
            result = try_detail_thinning(
                result, seed, target, focus, width, ceiling, marks, source
            )
        result = protect_marks(result, marks, seed, target, focus, width, source)
    if (
        automatic
        and result[0][:2] == (0, 0)
        and not seed.get("pixel_grid")
        and NativeDisplayCheck(target, width).small
    ):
        audit = Audit(target, width, focus, seed)
        upper = count(result[1])
        metadata = result[3]["compression"]
        starting = result[3]["compression"]["output_profiles"]
        for trial in clean_ladder(
            result[1], target, focus, width, max(1, round(0.75 * upper))
        ):
            if (upper - count(trial)) % 3:
                continue
            checked = audit.inspect(
                trial,
                seed,
                {
                    **metadata,
                    "automatic_start_controls": upper,
                    "stage": "clean_budget_search",
                },
            )
            if checked[0][:2] != (0, 0):
                continue
            if marks is not None and marks.losses(trial):
                continue
            new = checked[3]["compression"]["output_profiles"]
            if all(
                p["two_matte_mae"] <= starting[w]["two_matte_mae"] + 0.003
                and (
                    p["focus_mae"] is None
                    or p["focus_mae"] <= starting[w]["focus_mae"] + 0.003
                )
                for w, p in new.items()
            ):
                result = checked
    if preserve_detail:
        limit = count(result[1]) if automatic else ceiling
        scratch.mkdir(parents=True, exist_ok=True)
        result = polish_paint(
            result,
            seed,
            target,
            focus,
            width,
            limit,
            marks,
            learn=learn,
            scratch=scratch,
        )
    sealed = finish_coverage(result, seed, target, focus, width)
    if marks is None or sealed is result or not marks.losses(sealed[1]):
        result = sealed
    if preserve_detail:
        result = recover_painted_contrast(result, seed, target, focus, width, marks)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--splats", type=int, required=True)
    parser.add_argument("--sprite-width", type=int, required=True)
    parser.add_argument("--focus", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--seed-splats", type=int)
    parser.add_argument("--auto", action="store_true")
    parser.add_argument("--preserve-inner-detail", action="store_true")
    args = parser.parse_args()
    target = normalised_rgba(args.input)
    h, w = target.shape[:2]
    if min(h, w) < 2 or not target[..., 3].any() or args.splats < 1:
        parser.error("A visible PNG and a positive ceiling are required.")
    width = args.sprite_width or w
    if width < 1:
        parser.error(
            "The display width must be positive or zero for the original width."
        )
    if args.focus:
        with Image.open(args.focus) as im:
            focus = np.asarray(im.convert("L"), np.float32) / 255
        if focus.shape != (h, w):
            parser.error("The focus PNG must match the input dimensions.")
    else:
        focus = np.zeros((h, w), np.float32)
    if args.model:
        seed = read_seed(args.model, target)
        source = {"seed_method": "existing_native_json"}
    else:
        if planes(target) is None:
            parser.error(
                "The line-art mode requires two dominant, contrasting flat paints."
            )
        size = args.seed_splats or max(args.splats, round(args.splats * 1.25))
        if size < 2:
            parser.error("Two-paint fitting needs at least two working layers.")
        lower = max(1, min(size - 1, round(size * 0.267)))
        seed, allocation = dual_fit(
            {"background": [0.0, 0.0, 0.0, 0.0], "splats": [], "aspect_ratio": w / h},
            target,
            size,
            lower,
        )
        for refined in fit_display_views(
            seed, target, interior_focus(target), width, True, steps=130
        ):
            seed = quantize(refined)
        source = {"seed_method": "two_paint_png", "seed_layers_by_paint": allocation}
    result = optimize_program(
        seed,
        target,
        focus,
        width,
        args.splats,
        source,
        preserve_detail=args.preserve_inner_detail,
        automatic=args.auto,
        learn=Path(__file__).with_name("win64") / "learn.exe",
        scratch=args.output,
    )
    return write_output(args.output, result)


if __name__ == "__main__":
    raise SystemExit(main())
