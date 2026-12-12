import tempfile
import unittest
from pathlib import Path

import numpy as np

from illustration_small_accents import recover_accents
from native_layers import compose, solid_row
from ramp_refine import encode


class SmallAccentTest(unittest.TestCase):
    def test_recovers_different_pigments_without_an_extra_control(self):
        dims = (120, 88)
        base = {**solid_row("ellipse", 60, 44, 51, 35, 0, dims),
                "color": [.16, .18, .21, 1.]}
        hidden = {**solid_row("ellipse", 60, 44, 4, 2, 0, dims),
                  "color": [.8, .2, .1, 1.]}
        model = {"background": [0., 0., 0., 0.], "splats": [hidden, base],
                 "aspect_ratio": dims[0] / dims[1]}
        old = compose(model, *dims)
        cases = [(76, .61, [.1, .84, .85, 1.]), (44, -.37, [.92, .13, .62, 1.])]
        with tempfile.TemporaryDirectory() as folder:
            for x, angle, color in cases:
                with self.subTest(x=x, color=color):
                    mark = {**solid_row("ellipse", x, 39, 5, 2.6, angle, dims),
                            "color": color}
                    truth = compose({**model, "splats": [base, mark]}, *dims)
                    pixels = np.max(np.abs(truth[..., :3] - old[..., :3]), axis=2) > .3
                    result, report = recover_accents(model, encode(truth), 2, Path(folder))
                    after = compose(result, *dims)
                    self.assertEqual(len(result["splats"]), 2)
                    self.assertEqual(len(report["accepted_boxes"]), 1)
                    before_error = np.abs(old[pixels] - truth[pixels]).mean()
                    self.assertLess(np.abs(after[pixels] - truth[pixels]).mean(), before_error * .35)
                    np.testing.assert_allclose(after[..., 3], old[..., 3], atol=1.e-6)
