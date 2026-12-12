import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

from illustration_paired_tips import missing_depth, restore_paired_tips, silhouette_pairs
from native_layers import compose, solid_row
from ramp_refine import encode


class PairedTipsTest(unittest.TestCase):
    def test_preserves_the_notch_and_recovers_the_short_tip(self):
        dims = (144, 128)
        center = np.array([72., 66.])
        with tempfile.TemporaryDirectory() as folder:
            for angle in (0., .46):
                with self.subTest(angle=angle):
                    c, s = math.cos(angle), math.sin(angle)
                    rotate = np.array([[c,s],[-s,c]])
                    def shape(kind, xy, radii):
                        position = center + rotate @ (np.array(xy) - center)
                        return {**solid_row(kind, *position, *radii, angle, dims),
                                "color": [.16, .39, .47, 1.]}
                    shapes = [shape("ellipse", (70,91), (45,17)),
                              shape("triangle", (57,57), (20,31)),
                              shape("triangle", (80,64), (19,25))]
                    model = {"background": [0.]*4, "splats": shapes}
                    source = encode(compose(model, *dims))
                    pairs = silhouette_pairs(np.asarray(source)[...,3] / 255)
                    self.assertEqual(len(pairs), 1)
                    tips, root, spans = pairs[0]
                    broken = {**model, "splats": shapes.copy()}
                    broken["splats"][1] = shape("rectangle", (57,65), (9,19))
                    before = compose(broken, *dims)[...,3]
                    fixed, report = restore_paired_tips(broken, source, 3, Path(folder))
                    after = compose(fixed, *dims)[...,3]
                    self.assertEqual(len(fixed["splats"]), 3)
                    self.assertTrue(report["accepted"])
                    true_mask = np.asarray(source)[...,3] > 127
                    self.assertLess(np.count_nonzero((after>.5)!=true_mask),
                                    np.count_nonzero((before>.5)!=true_mask)*.5)
                    for tip, span in zip(tips, spans):
                        self.assertLessEqual(missing_depth(after, tip, span), 2)
                    # Inspect the opening down to the bottom of the notch.
                    x, y = np.rint(root).astype(int)
                    region = np.s_[y-6:y+6, x-6:x+6]
                    self.assertLess(np.count_nonzero((after[region]>.5)!=true_mask[region]), 12)
