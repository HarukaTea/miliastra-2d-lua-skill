import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

from illustration_seam_cleanup import clean_triangle_seams
from native_layers import compose, solid_row
from ramp_refine import encode


class TriangleSeamTest(unittest.TestCase):
    def test_closes_a_gap_but_keeps_real_tips_at_different_angles(self):
        dims = (154, 112)
        center = np.array([77., 56.])
        ink = [.14, .27, .29, 1.]
        background = {**solid_row("ellipse", *center, 68, 49, 0., dims),
                      "color": [.71, .62, .34, 1.]}
        with tempfile.TemporaryDirectory() as folder:
            for angle in (0., -.45):
                with self.subTest(angle=angle):
                    axis = np.array([math.cos(angle), -math.sin(angle)])
                    def half(sign, gap):
                        middle = center + sign * (19 + gap/2) * axis
                        return {**solid_row("triangle", *middle, 9, 19-gap/2,
                                            angle-sign*math.pi/2, dims), "color": ink}
                    model = {"background": [0.]*4, "splats": [background, half(-1,0), half(1,0)]}
                    truth = compose(model, *dims)
                    broken = {**model, "splats": [background, half(-1,1.1), half(1,1.1)]}
                    previous = compose(broken, *dims)
                    fixed,report = clean_triangle_seams(broken, encode(truth), 3, Path(folder))
                    result = compose(fixed, *dims)
                    self.assertGreater(report["joined"], 0)
                    self.assertEqual(len(fixed["splats"]), 3)
                    self.assertLess(abs(result-truth).sum(), abs(previous-truth).sum()*.72)
                    np.testing.assert_allclose(result[...,3], previous[...,3], atol=1.e-6)
