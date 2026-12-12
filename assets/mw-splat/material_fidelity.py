# SPDX-License-Identifier: MPL-2.0
"""Measure opacity and brush variation only where the source supports that expectation."""
import numpy as np
from PIL import Image, ImageFilter
from micro_detail import scaled_view


def erode(mask, radius=1):
    data = Image.fromarray(mask.astype(np.uint8))
    return np.asarray(data.filter(ImageFilter.MinFilter(2*radius+1))) != 0


def material_regions(target):
    alpha = target[..., 3]
    solid = erode(alpha >= .98)
    # A flat opaque patch must have little source variation on both sides,
    # including corners. Deliberate gradients/highlights get their own colors.
    padded = np.pad(target[..., :3], ((1,1),(1,1),(0,0)), mode="edge")
    h, w = alpha.shape
    low, high = target[..., :3].copy(), target[..., :3].copy()
    for y in range(3):
        for x in range(3):
            np.minimum(low, padded[y:y+h,x:x+w], out=low)
            np.maximum(high, padded[y:y+h,x:x+w], out=high)
    flat = solid & ((high-low).max(axis=2) <= 7/255)
    # A subpixel outline often contains adjacent intermediate alpha values.
    # Only a continuous, gradually varying wash is a translucent material;
    # sharp fractional boundaries are assessed by gap, spill and contour.
    matte = Image.fromarray(np.rint(255*alpha).astype(np.uint8))
    alpha_hi=np.asarray(matte.filter(ImageFilter.MaxFilter(3)),dtype=np.int16)
    alpha_lo=np.asarray(matte.filter(ImageFilter.MinFilter(3)),dtype=np.int16)
    smooth_alpha = erode((alpha >= .08) & (alpha <= .92)) & (alpha_hi-alpha_lo <= 45)
    nearby=np.pad(smooth_alpha.astype(np.uint8),1)
    continuous=sum(nearby[y:y+h,x:x+w] for y in range(3) for x in range(3))
    translucent = smooth_alpha & (continuous>=3)
    return solid, flat, translucent


class MaterialCheck:
    def __init__(self, target):
        self.target = target
        self.solid, self.flat, self.translucent = material_regions(target)
        self.pairs = []
        # Check both neighbouring pixels and slightly wider bands so a broad
        # blotch on a painted fill does not disappear into a one-pixel metric.
        for stride in (1, 3):
            for axis in (0, 1):
                front, back = [slice(None)]*2, [slice(None)]*2
                front[axis], back[axis] = slice(stride, None), slice(None, -stride)
                front, back = tuple(front), tuple(back)
                mask = self.flat[front] & self.flat[back]
                mask &= (np.abs(target[front][..., :3]-target[back][..., :3]).max(axis=2) < .025)
                if np.any(mask):
                    self.pairs.append((front, back, mask))

    @staticmethod
    def masked_mean(values, mask):
        return float(values[mask].mean()) if mask.any() else 0.

    def measure(self, image):
        alpha = image[..., 3]
        shortage = np.maximum(self.target[..., 3]-alpha, 0)
        # Composite onto middle gray to see both dark and light paint errors.
        # The separate alpha measurements prevent a gray matte hiding a hole.
        residual = image[..., :3]-self.target[..., :3]+.5*(self.target[..., 3:]-image[..., 3:])
        jumps = [float(np.abs(residual[a]-residual[b])[mask].mean()) for a,b,mask in self.pairs]
        return {
            "opaque_shortfall": self.masked_mean(shortage, self.solid),
            "holes_below_90pct": self.masked_mean(alpha < .90, self.solid),
            "flat_roughness": float(np.mean(jumps)) if jumps else 0.,
            "flat_color_error": self.masked_mean(np.abs(residual).mean(axis=2), self.flat),
            "translucent_alpha_error": self.masked_mean(np.abs(alpha-self.target[...,3]), self.translucent),
        }

    def support(self):
        return {"opaque_pixels":int(self.solid.sum()), "flat_pixels":int(self.flat.sum()),
                "translucent_pixels":int(self.translucent.sum())}


def spread(array):
    data = Image.fromarray(np.rint(np.clip(array,0,1)*255).astype(np.uint8))
    return np.asarray(data.filter(ImageFilter.MaxFilter(3)),dtype=np.float32)/255


def outline(mask):
    # The frame border also bounds a shape touching the canvas.
    inner = np.pad(mask,1)
    return mask & ~erode(inner)[1:-1,1:-1]


class EdgeCheck:
    def __init__(self,target,width):
        self.width = min(224,width or target.shape[1])
        self.target = scaled_view(target,self.width)
        alpha = self.target[...,3]
        self.level = min(.5, .5*float(alpha.max()))
        self.boundary = outline(alpha>self.level)
        self.near = spread(self.boundary)>0
        self.strokes = []
        for axis in (0,1):
            a = np.take(alpha,range(alpha.shape[axis]-1),axis=axis)
            b = np.take(alpha,range(1,alpha.shape[axis]),axis=axis)
            diff = np.diff(self.target[...,:3],axis=axis)
            for ch in range(3):
                line = diff[...,ch]
                mask = (np.minimum(a,b)>.82)&(np.abs(line)>.085)
                if mask.any():
                    self.strokes.append((axis,ch,line,mask))
        flank = alpha>.55
        h,w = alpha.shape
        pad = np.pad(flank,3)
        gaps = np.zeros_like(flank)
        for dy,dx in ((0,1),(1,0),(1,1),(1,-1)):
            left = np.zeros_like(flank)
            right = np.zeros_like(flank)
            for reach in (1,2,3):
                y,x=dy*reach,dx*reach
                left |= pad[3+y:3+y+h,3+x:3+x+w]
                right |= pad[3-y:3-y+h,3-x:3-x+w]
            gaps |= left & right
        self.gaps = gaps & (alpha<.12)
        opaque=alpha>.5
        padded=np.pad(opaque.astype(np.uint8),2)
        neighbors=sum(padded[y:y+h,x:x+w] for y in range(5) for x in range(5))
        clear=np.pad(alpha<.28,2,constant_values=True)
        opposite=np.zeros_like(opaque)
        for dy,dx in ((0,1),(1,0),(1,1),(1,-1)):
            a=clear[2+2*dy:2+2*dy+h,2+2*dx:2+2*dx+w]
            b=clear[2-2*dy:2-2*dy+h,2-2*dx:2-2*dx+w]
            opposite |= a & b
        self.thin=opaque & (neighbors<=11) & opposite

    def measure(self,image):
        shown = scaled_view(image,self.width)
        boundary = outline(shown[...,3]>self.level)
        precision = float(self.near[boundary].mean()) if boundary.any() else float(not self.boundary.any())
        recall = float((spread(boundary)[self.boundary]>0).mean()) if self.boundary.any() else 1.
        recovered, total = 0.,0.
        for axis,ch,line,mask in self.strokes:
            diff = np.diff(shown[...,ch],axis=axis)
            matches = np.where(line[mask]>0,spread(diff)[mask],spread(-diff)[mask])
            expected = np.abs(line[mask])
            recovered += float(np.minimum(matches,expected).sum())
            total += float(expected.sum())
        return {"contour_f1":2*precision*recall/max(1e-12,precision+recall),
                "inner_line_recall":recovered/total if total else 1.,
                "thin_coverage":float(np.minimum(1,shown[...,3][self.thin]/self.target[...,3][self.thin]).mean())
                                if self.thin.any() else 1.,
                "gap_fill":float(np.maximum(0,shown[...,3]-self.target[...,3])[self.gaps].mean()) if self.gaps.any() else 0.}
