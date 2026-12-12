import math
from pathlib import Path
import tempfile
import unittest

import numpy as np

from illustration_fit import reference
from illustration_small_accents import accuracy
from illustration_sprite_exchange import exchange_visible_controls
from illustration_sprite_stems import recover_stems
from material_fidelity import erode
from native_layers import compose, solid_row
from ramp_refine import encode


class SpriteControlExchangeTest(unittest.TestCase):
    def test_reassigns_a_hidden_control_to_visible_material(self):
        dims = (96, 80)
        def shape(kind,x,y,rx,ry,a,tint):
            return {**solid_row(kind,x,y,rx,ry,a,dims),"color":[*tint,1.]}
        body = shape("ellipse",48,40,35,31,0,(.21,.28,.35))
        muted = (.28,.40,.49)
        base = [body,shape("ellipse",38,38,8,5,.4,muted),
                shape("ellipse",52,49,7,5,0,muted),
                shape("ellipse",58,34,5,4,.5,muted),shape("ellipse",36,48,3,2,.2,muted)]
        highlight = shape("ellipse",48,24,16,4.2,-.25,(.79,.72,.42))
        hidden = shape("ellipse",46,41,2,2,0,muted)
        model = {"background":[0.]*4,"splats":[hidden,*base]}
        source = encode(compose({**model,"splats":[*base,highlight]},*dims))
        truth = reference(source,max(dims))
        before = compose(model,*dims)
        with tempfile.TemporaryDirectory() as tmp:
            fitted,report=exchange_visible_controls(model,source,6,Path(tmp))
        after = compose(fitted,*dims)
        self.assertEqual(len(fitted["splats"]),6)
        self.assertGreater(report["exchanges"],0)
        self.assertLess(accuracy(after,truth).sum(),.4*accuracy(before,truth).sum())
        core = erode(truth[...,3]>.98,2)
        self.assertFalse(np.any(core&(after[...,3]<.90)))
        self.assertLessEqual(np.count_nonzero((after[...,3]>.5)!=(truth[...,3]>.5)),
                             np.count_nonzero((before[...,3]>.5)!=(truth[...,3]>.5)))

    def test_recovers_a_thin_diagonal_which_erosion_omits(self):
        dims=(96,80)
        tint=[.31,.56,.42,1.]
        def stroke(cx,cy,rx,ry,angle):
            return {**solid_row("ellipse",cx,cy,rx,ry,angle,dims),"color":tint}
        for sign in (-1,1):
            diagonal=stroke(48,38,23,1.2,sign*.48)
            trunk=stroke(23,59,4,7,0)
            truth_model={"background":[0.]*4,"splats":[trunk,diagonal]}
            source=encode(compose(truth_model,*dims))
            truth=reference(source,max(dims))
            before={**truth_model,"splats":[stroke(23,59,1,1,0),trunk]}
            core=erode(truth[...,3]>.98,2)
            outside=erode(truth[...,3]<.012,2)
            improved,count=recover_stems(before,truth,core,outside,reference(source,44))
            self.assertEqual(count,1)
            self.assertEqual(len(improved["splats"]),2)
            fit=compose(improved,*dims)
            self.assertGreater(np.count_nonzero((fit[...,3]>.5)&(truth[...,3]>.5)),
                               np.count_nonzero(compose(before,*dims)[...,3]>.5)+35)
