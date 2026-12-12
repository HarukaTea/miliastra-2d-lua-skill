import tempfile
import unittest
from pathlib import Path

import numpy as np

from illustration_small_accents import accuracy
from illustration_sprite_contours import connected_corner, corner_bank
from native_layers import compose, precise_patch, solid_row


class JoinedCornerTest(unittest.TestCase):
    def test_recovers_notches_with_a_connection_to_existing_paint(self):
        dims = (102, 84)
        dark = [.17, .12, .18, 1.]
        light = [.32, .74, .68, 1.]
        for mirror in (-1, 1):
            with self.subTest(mirror=mirror), tempfile.TemporaryDirectory() as folder:
                center = 51 + mirror*28
                body = {**solid_row("rectangle", center, 42, 18, 38, 0., dims), "color": light}
                tip = {**solid_row("triangle", 51, 43, 11, 21, mirror*np.pi/2, dims),
                       "color": light}
                model = {"background":dark,"splats":[body]}
                canvas = compose(model,*dims)
                truth = compose({**model,"splats":[body,tip]},*dims)
                edge = np.zeros(dims[::-1],np.float32)
                bank = corner_bank(truth,body,Path(folder))
                fitted = connected_corner(canvas,truth,edge,bank)
                self.assertIsNotNone(fitted)
                candidate = compose({**model,"splats":[body,fitted]},*dims)
                self.assertLess(accuracy(candidate,truth).sum(),accuracy(canvas,truth).sum()*.65)
                area,k = precise_patch(fitted,dims)
                existing = np.max(abs(canvas[area][...,:3]-light[:3]),axis=2)<.08
                self.assertGreater(np.sum(existing & (k>.55)),5)
