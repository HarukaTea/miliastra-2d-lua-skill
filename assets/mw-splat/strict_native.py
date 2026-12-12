# SPDX-License-Identifier: MPL-2.0
"""Select a clean, in-budget native model while retaining material and line fidelity."""
import json

import numpy as np

from material_fidelity import EdgeCheck, MaterialCheck
from export_contour import exported_contour
from micro_detail import scaled_view
from native_layers import assess_native, byte_color, compose, native_report, quantize, required_fidelity
from outline_refine import ContourCheck, finish_native_outline
from ramp_refine import encode


def matte_error(reference, pixels):
    rgb = pixels[..., :3] - reference[..., :3]
    alpha = pixels[..., 3:] - reference[..., 3:]
    visible = reference[..., 3] > .04
    if not visible.any():
        visible = np.ones(reference.shape[:2], dtype=bool)
    return float(np.mean([np.abs(rgb - bg * alpha)[visible].mean() for bg in (.13, .88)]))


def retains_detail(stats, first, support):
    for key, tolerance in (("contour_f1", .006), ("inner_line_recall", .013), ("thin_coverage", .012)):
        if stats[key] < first[key] - tolerance:
            return False
    for key, tolerance, group in (("opaque_shortfall", .002, "opaque_pixels"),
                                  ("holes_below_90pct", .003, "opaque_pixels"),
                                  ("flat_roughness", .0015, "flat_pixels"),
                                  ("flat_color_error", .003, "flat_pixels"),
                                  ("translucent_alpha_error", .003, "translucent_pixels")):
        if support[group] and (stats[key] - first[key]) * min(1, support[group] / 32) > tolerance:
            return False
    return (stats["gap_fill"] <= first["gap_fill"] + .009
            and stats["alpha_spill"] <= first["alpha_spill"] + .0015
            and stats["edge_error"] <= first["edge_error"] + .018
            and stats["score"] <= first["score"] + .025)


def rounded(pixels):
    rgba = np.asarray(encode(pixels), dtype=np.float32) / 255
    rgba[..., :3] *= rgba[..., 3:]
    return rgba


class CleanNativeSearch:
    def __init__(self, reference, focus, display_width, budget, measure, original, pixels, preserve_detail, display_check):
        self.reference = reference
        self.focus = focus
        self.width = display_width
        self.budget = budget
        self.measure = measure
        self.original = original
        self.preserve_detail = preserve_detail
        self.display_check = display_check
        self.h, self.w = reference.shape[:2]
        self.material = MaterialCheck(reference)
        self.edges = EdgeCheck(reference, display_width)
        self.contour = ContourCheck(reference, display_width)
        self.display_ref = scaled_view(reference, self.edges.width)
        self.first_matte_error = matte_error(self.display_ref, scaled_view(pixels, self.edges.width))
        baseline = rounded(pixels)
        self.tip_deficit = self.contour.measure(baseline)["tip_deficit"]
        width = self.width or self.w
        self.large_display = max(width,round(width*self.h/self.w))*2 > 320
        self.export_tip_deficit = (exported_contour(reference,baseline,display_width)["tip_deficit"]
                                   if self.large_display else self.tip_deficit)
        self.seen = set()
        self.tested = 0

    def choose(self, candidates, repair_limit=2):
        nearest = []
        accepted = []
        for name, proposal in candidates:
            model = quantize(proposal)
            count = len(model["splats"]) + int(byte_color(model["background"])[3] > 0)
            if count == 0 or count > self.budget:
                continue
            fingerprint = json.dumps(model, sort_keys=True)
            if fingerprint in self.seen:
                continue
            self.seen.add(fingerprint)
            self.tested += 1
            pixels = compose(model, self.w, self.h)
            encoded = rounded(pixels)
            burr = self.contour.measure(encoded)
            count_burr = burr["burr_regions"] + burr["burr_regions_2x"]
            if (count_burr > 5 or burr["tip_deficit"] > self.tip_deficit + .012
                    or matte_error(self.display_ref, scaled_view(encoded, self.edges.width)) > self.first_matte_error + .006):
                continue
            model, pixels, stats = assess_native(model, self.w, self.h, self.material, self.edges, self.measure)
            if not retains_detail(stats, self.original["after"], self.original["pixel_support"]):
                continue
            report = native_report(model, stats, self.original["before"], self.original["pixel_support"], name)
            if required_fidelity(report["review"],self.preserve_detail) or set(report["review"]).difference(self.original["review"]):
                continue
            if self.large_display:
                burr=exported_contour(self.reference,encoded,self.width)
                count_burr=burr["burr_regions"]+burr["burr_regions_2x"]
                if burr["tip_deficit"] > self.export_tip_deficit + .012:
                    continue
            if count_burr:
                nearest.append((count_burr, burr["peak_burr"], model, pixels, report))
            else:
                report["outline"] = {"before": burr, "after": burr, "changed": 0}
                accepted.append((count, stats["score"], model, pixels, report))
        if not accepted:
            for _, _, model, pixels, report in sorted(nearest, key=lambda item: item[:2])[:repair_limit]:
                model, pixels, report = finish_native_outline(model, pixels, report, self.reference,
                                                            self.focus, self.width, self.measure)
                encoded = rounded(pixels)
                burr = exported_contour(self.reference,encoded,self.width)
                if (burr["burr_regions"] or burr["burr_regions_2x"] or burr["tip_deficit"] > self.export_tip_deficit + .012
                        or not retains_detail(report["after"], self.original["after"], self.original["pixel_support"])
                        or required_fidelity(report["review"],self.preserve_detail)
                        or set(report["review"]).difference(self.original["review"])
                        or matte_error(self.display_ref, scaled_view(encoded, self.edges.width)) > self.first_matte_error + .006):
                    continue
                accepted.append((report["controls"], report["after"]["score"], model, pixels, report))
        from display_polish import polish_display,rank
        for _,_,model,pixels,report in sorted(accepted,key=lambda item:item[:2])[:3]:
            model,pixels,report,screen=polish_display(model,pixels,report,self.reference,self.width,
                                                     self.measure,self.preserve_detail,self.display_check)
            if not rank(screen)[0]:
                return model,pixels,report
        return None
