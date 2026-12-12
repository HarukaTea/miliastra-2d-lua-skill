# SPDX-License-Identifier: MPL-2.0
"""Measure the saved image at both requested sizes, including large HUD exports."""
import numpy as np
from PIL import Image, ImageFilter

from outline_refine import BURR_THRESHOLD, ContourCheck, fields, filtered, peaks, ridge_difference


class ConnectedRuns:
    """Count four-connected marks across scanlines without retaining a full label image."""
    def __init__(self):
        self.previous = []
        self.count = 0
        self.next_label = 0

    def add(self, mask):
        for row in mask:
            boundary = np.flatnonzero(np.diff(np.r_[False, row, False]))
            current = []
            parents = {}
            def root(label):
                while label in parents:
                    label = parents[label]
                return label
            pos = 0
            for left, right in boundary.reshape(-1, 2):
                while pos < len(self.previous) and self.previous[pos][1] <= left:
                    pos += 1
                labels = set()
                i = pos
                while i < len(self.previous) and self.previous[i][0] < right:
                    labels.add(root(self.previous[i][2]))
                    i += 1
                if labels:
                    label = min(labels)
                    for other in labels - {label}:
                        parents[other] = label
                        self.count -= 1
                else:
                    label = self.next_label
                    self.next_label += 1
                    self.count += 1
                current.append((left, right, label))
            self.previous = [(left, right, root(label)) for left, right, label in current]


def scaled_band(channels, width, height, top, bottom):
    source_width, source_height = channels[0].size
    box = (0, top * source_height / height, source_width, bottom * source_height / height)
    parts = [np.asarray(ch.resize((width, bottom - top), Image.Resampling.LANCZOS, box=box))
             for ch in channels]
    return np.clip(np.stack(parts, axis=-1), 0, 1)


def exported_contour(reference, image, display_width, *, draw_band=None):
    h, w = reference.shape[:2]
    width = display_width or w
    if max(width, round(width * h / w)) * 2 <= 320:
        draw=None if draw_band is None else lambda sw: draw_band(sw,max(1,round(h*sw/w)),0,max(1,round(h*sw/w)))
        return ContourCheck(reference, width).measure(image,draw_at=draw)
    original = [Image.fromarray(np.ascontiguousarray(ch)) for ch in reference.transpose(2, 0, 1)]
    saved = None if draw_band is not None else [Image.fromarray(np.ascontiguousarray(ch)) for ch in image.transpose(2, 0, 1)]
    total_energy = tip_loss = peak = 0.
    counts = []
    for sw in (width, width*2):
        sh = max(1, round(h * sw / w))
        stripe_height = min(128, max(1, 196608 // sw))
        counter = ConnectedRuns()
        magnitudes = np.zeros(2)
        excess_sum = np.zeros((2, 2))
        deficit_sum = np.zeros((2, 2))
        for begin in range(0, sh, stripe_height):
            end = min(sh, begin + stripe_height)
            top, bottom = max(0, begin - 3), min(sh, end + 3)
            core = slice(begin - top, end - top)
            ref = fields(scaled_band(original, sw, sh, top, bottom))
            sample = draw_band(sw,sh,top,bottom) if draw_band is not None else scaled_band(saved, sw, sh, top, bottom)
            actual = fields(sample)
            hot = np.zeros((end - begin, sw), dtype=np.float32)
            for i, (expected, drawn) in enumerate(zip(ref, actual)):
                magnitudes[i] += np.abs(np.diff(expected[core], axis=1)).sum(dtype=np.float64)
                magnitudes[i] += np.abs(np.diff(expected[max(0, core.start - 1):core.stop], axis=0)).sum(dtype=np.float64)
                weight = 1. if i == 0 else .7
                for j, (a, b) in enumerate(((expected, drawn), (1 - expected, 1 - drawn))):
                    tips = peaks(a)
                    near = filtered(tips, ImageFilter.MaxFilter(3))
                    surplus, missing = ridge_difference(a[core], b[core], tips[core], near[core], peaks(b)[core])
                    hot = np.maximum(hot, weight * surplus)
                    excess_sum[i, j] += surplus.sum(dtype=np.float64)
                    deficit_sum[i, j] += missing.sum(dtype=np.float64)
            counter.add(hot > BURR_THRESHOLD)
            peak = max(peak, float(hot.max()))
        magnitudes[magnitudes < .05] = max(1., .3 * min(sw, sh))
        weights = np.array([1., .7]) / magnitudes
        total_energy += float(weights @ excess_sum.sum(axis=1))
        tip_loss += float(weights @ deficit_sum.sum(axis=1))
        counts.append(counter.count)
    return {"burr_energy": total_energy / 2, "peak_burr": peak, "burr_regions": counts[0],
            "burr_regions_2x": counts[1], "tip_deficit": tip_loss / 2}
