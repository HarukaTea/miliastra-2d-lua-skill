# SPDX-License-Identifier: MPL-2.0
"""Fit shared native geometry against source colour and opacity at actual draw sizes."""
import math

import numpy as np
from PIL import ImageFilter

from low_count import backward, forward, pack_rows, resize_field, unpack_row
from material_fidelity import material_regions
from micro_detail import edge_strength
from outline_refine import fields, filtered, peaks, ridge_difference


class ViewLoss:
    def __init__(self, target, focus, preserve_detail):
        self.target = target
        self.alpha = target[..., 3]
        solid, flat, wash = material_regions(target)
        contrast = np.minimum(1., 4 * edge_strength(target))
        self.weight = (1 + 1.5 * focus) * (.6 + .7 * self.alpha + 2.3 * contrast)
        self.alpha_weight = self.weight * (1 + 2.5 * (self.alpha < .05))
        for mask, gain, cap in ((solid, 1.3, 12), (wash, 2.8, 70)):
            if mask.any():
                self.alpha_weight = self.alpha_weight + mask * min(cap, gain * self.alpha.size / mask.sum())
        self.color_weight = self.weight + flat * 1.2
        self.grad_weights = []
        for axis in (0, 1):
            a = np.diff(target, axis=axis)
            strength = np.abs(a).max(axis=-1)
            weight = .2 + 2.2 * np.minimum(1., strength * 5)
            if preserve_detail:
                before = np.take(self.alpha, range(self.alpha.shape[axis]-1), axis=axis)
                after = np.take(self.alpha, range(1,self.alpha.shape[axis]), axis=axis)
                inside = (np.minimum(before, after) > .8) & (np.abs(a[..., :3]).max(axis=2) > .075)
                if inside.any():
                    weight += inside * min(10., .8 * self.alpha.size / inside.sum())
            self.grad_weights.append(weight)
        self.ridges = []
        for channel in fields(target):
            for side in (channel, 1-channel):
                tip = peaks(side)
                self.ridges.append((side, tip, filtered(tip, ImageFilter.MaxFilter(3))))

    def gradient(self, pixels, ridge_scale):
        residual = pixels-self.target
        alpha = residual[...,3]
        rgb = residual[...,:3]-.5*alpha[...,None]
        grad = np.empty_like(pixels)
        grad[...,:3] = self.color_weight[...,None] * (rgb + .15*rgb / np.sqrt(rgb*rgb+.035**2))
        grad[...,3] = self.alpha_weight * (1.55*alpha + .13*alpha/np.sqrt(alpha*alpha+.035**2)) - .5*grad[...,:3].sum(axis=2)
        for axis, weight in enumerate(self.grad_weights):
            jump = np.diff(residual,axis=axis)
            response = weight[...,None]*(.65*jump + .055*jump / np.sqrt(jump*jump+.035**2))
            if axis == 0:
                grad[:-1] -= response
                grad[1:] += response
            else:
                grad[:,:-1] -= response
                grad[:,1:] += response
        for index, channel in enumerate(fields(pixels)):
            drive = np.zeros_like(channel)
            for sign, field, offset in ((1.,channel,0),(-1.,1-channel,1)):
                ref,tip,near=self.ridges[2*index+offset]
                excess,missing=ridge_difference(ref,field,tip,near,peaks(field))
                # Push unsupported tips towards the source and keep genuine sharp ink.
                drive += sign*(ridge_scale*np.maximum(0.,excess-.035) - 1.8*missing)
            if index==0:
                grad[...,3] += drive
            else:
                grad[...,:3] += drive[...,None]*np.array([.22,.66,.12],np.float32)
                grad[...,3] -= .5*drive
        return grad


def fit_display_views(model, reference, focus, display_width, preserve_detail, steps=144):
    if not model["splats"]:
        return
    h,w = reference.shape[:2]
    scale = min(1.,180/max(h,w))
    base_w,base_h = max(2,round(w*scale)), max(2,round(h*scale))
    view_width=display_width or w
    max_width=max(2,round(192*w/max(w,h)))
    dims={}
    for width,weight in ((base_w,.9),(min(max_width,view_width),1.15),(min(max_width,view_width*2),1.)):
        size=(max(2,width),max(2,round(width*h/w)))
        dims[size]=dims.get(size,0.)+weight
    views=[]
    for (vw,vh),importance in dims.items():
        target=resize_field(reference,(vw,vh))
        priority=resize_field(focus[...,None],(vw,vh))[...,0]
        views.append((vw,vh,importance*base_w*base_h/(vw*vh),ViewLoss(target,priority,preserve_detail)))
    params=np.array([unpack_row(r,base_w,base_h) for r in model["splats"]],np.float64)
    kinds=[r.get("kind","splat") for r in model["splats"]]
    mean=np.zeros_like(params)
    variance=np.zeros_like(params)
    rates=np.array([.30,.30,.023,.023,.016,.09,.09,.020,.020,.020,.026])
    snapshots={max(1,steps//5),max(1,steps//2),steps}
    for step in range(1,steps+1):
        grad=np.zeros_like(params)
        for vw,vh,importance,loss in views:
            factors=np.array([vw/base_w,vw/(model["aspect_ratio"]*base_h)])
            local=params.copy()
            local[:,:2]*=factors
            local[:,2:4]+=np.log(factors)
            local[:,5]=np.minimum(0.,local[:,5]+math.log(factors[1]/factors[0]))
            image,tape=forward(local,model["background"],vw,vh,kinds)
            deriv=backward(local,tape,loss.gradient(image,6+16*step/steps))
            deriv[:,:2]*=factors
            grad+=importance*deriv
        mean=.9*mean+.1*grad
        variance=.99*variance+.01*grad*grad
        decay=.11+.89*(1-step/steps)**1.15
        params-=rates*decay*(mean/(1-.9**step))/(np.sqrt(variance/(1-.99**step))+1e-7)
        params[:,0]=np.clip(params[:,0],-base_w,2*base_w)
        params[:,1]=np.clip(params[:,1],-base_h,2*base_h)
        np.clip(params[:,2:4],math.log(.22),math.log(3*max(base_w,base_h)),out=params[:,2:4])
        minimum=np.minimum(.94,np.maximum(.018,.16/np.exp(params[:,2:4])))
        params[:,5:7]=np.clip(params[:,5:7],np.log(minimum),0.)
        np.clip(params[:,7:],0.,1.,out=params[:,7:])
        if step in snapshots:
            yield pack_rows(model,params,base_w,base_h)
