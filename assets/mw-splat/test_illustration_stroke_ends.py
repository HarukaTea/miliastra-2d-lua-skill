import math
import unittest

import numpy as np

from illustration_stroke_ends import trim_stroke_ends
from native_layers import compose, solid_row
from ramp_refine import encode


class StrokeEndTest(unittest.TestCase):
    def test_rotated_translucent_strokes_keep_their_supported_ends(self):
        dims = (184,128)
        for angle in (0.,.51,math.pi/2,-.68):
            for kind in ("rectangle","splat"):
                with self.subTest(kind=kind,angle=angle):
                    def stroke(radius):
                        return {**solid_row(kind,86.,63.,radius,2.,angle,dims),
                                "color":[.21,.10,.25,.36]}
                    base = {"aspect_ratio":dims[0]/dims[1],"background":[0.,0.,0.,0.],
                            "splats":[stroke(66.)]}
                    truth = {**base,"splats":[stroke(41.)]}
                    source = encode(compose(truth,*dims))
                    before = compose(base,*dims)[...,3]
                    alpha = np.asarray(source)[...,3]/255
                    result,report = trim_stroke_ends(base,source)
                    after = compose(result,*dims)[...,3]
                    self.assertEqual(len(result["splats"]),1)
                    self.assertGreater(report["before"],10)
                    self.assertLess(report["after"],report["before"]*.1)
                    self.assertLess(np.abs(after-alpha).sum(),np.abs(before-alpha).sum())
                    self.assertTrue(np.all(after[alpha>.20]>.13))
                    self.assertEqual(trim_stroke_ends(truth,source)[0],truth)


if __name__=="__main__":
    unittest.main()
