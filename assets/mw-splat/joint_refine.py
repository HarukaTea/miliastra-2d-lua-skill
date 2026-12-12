# SPDX-License-Identifier: MPL-2.0
"""Jointly refine the geometry and color of an existing sprite fit."""
from copy import deepcopy
import math

import numpy as np

from ramp_refine import local_cost, patch_geometry, reduce_ramp, render, sampled_kernel


def proposals(row, dimensions, pixels_per_display, step):
    width,height=dimensions
    kick=pixels_per_display*step
    yield row
    for x,y in ((kick,0),(-kick,0),(0,kick),(0,-kick)):
        yield {**row,"pos":[row["pos"][0]+x/width,row["pos"][1]+y/height]}
    adjust=min(.13,step*.22)
    for sx,sy in ((1+adjust,1),(1-adjust,1),(1,1+adjust),(1,1-adjust)):
        yield {**row,"scale":[row["scale"][0]*sx,row["scale"][1]*sy]}
    for turn in (-1,1):
        yield {**row,"rot":row["rot"]+turn*step*.12}
    yield reduce_ramp(row,(1.18,1.18),dimensions)
    yield reduce_ramp(row,(.87,.87),dimensions)


def union_geometry(candidates, dimensions):
    width,height=dimensions
    areas=[]
    for row in candidates:
        block=patch_geometry(row,width,height)
        if block:
            areas.append(block[0])
    if not areas:
        return None
    return min(a[0] for a in areas),max(a[1] for a in areas),min(a[2] for a in areas),max(a[3] for a in areas)


def cover(row, box, dimensions):
    y0,y1,x0,x1=box
    width,height=dimensions
    x=np.arange(x0,x1,dtype=np.float32)[None,:]+.5-width*row["pos"][0]
    y=height*(1-row["pos"][1])-np.arange(y0,y1,dtype=np.float32)[:,None]-.5
    c,s=math.cos(row["rot"]),math.sin(row["rot"])
    return sampled_kernel(row,(c*x+s*y,-s*x+c*y),dimensions)


def fitted_colors(through,prefix,desired,weight,old_color):
    """Fit premultiplied RGBA by weighted least squares inside the footprint."""
    g=through[...,None]
    weighted=g*weight[...,None]
    square=weighted*g
    mass=float(square.sum())
    if mass<1e-7:
        return (old_color,)
    rgb=prefix[...,:3]
    raw=(weighted*desired[...,:3]).sum(axis=(0,1))/mass
    average=(square*rgb).sum(axis=(0,1))/mass
    offset=g*(average-rgb)
    residual=g*raw-desired[...,:3]
    alpha_g=through*(1-prefix[...,3])
    energy=float(np.sum(weight[...,None]*offset**2)+1.85*np.sum(weight*alpha_g**2))
    dot=float(np.sum(weight[...,None]*residual*offset)-1.85*np.sum(weight*alpha_g*desired[...,3]))
    optimum=min(1,max(0,-dot/max(energy,1e-6)))
    prior=float(old_color[3])
    alphas=(prior,optimum,min(1,prior+.16),max(0,prior-.16))
    proposals=[old_color]
    for alpha in sorted(set(alphas)):
        # Regularization in effect space gives overlapping, nearly-opaque
        # patches a stable color even when alpha is not identifiable.
        proposal=np.clip(raw+alpha*average,0,alpha).astype(np.float32)
        proposals.append(np.asarray([*proposal,alpha],dtype=np.float32))
    return proposals


def cost(diff,weights,edges,density):
    # Alpha is part of the loss and is strengthened near the transparent
    # boundary. The same loss compares rounded opaque fills and small lines.
    residual=diff.copy()
    residual[...,3]*=1.36
    total=local_cost(residual,weights,edges)
    if density>=1.45 and min(residual.shape[:2])>1:
        # Adjacent samples approximate an area-filtered display pixel while
        # leaving the edge term responsible for its shape.
        local=(residual[:-1,:-1]+residual[1:,:-1]+residual[:-1,1:]+residual[1:,1:])*.25
        total+=.22*float(np.sum(local**2*weights[:-1,:-1,None]))
    return total


def step_pass(ir,target,focus,display_width,step,*,display_optimize=True):
    height,width=target.shape[:2]
    dimensions=width,height
    density=width/display_width
    result=deepcopy(ir)
    rows=result["splats"]
    composed=render(ir,*dimensions)
    projected=([DisplayMetric(composed,target,focus,display_width),
                DisplayMetric(composed,target,focus,2*display_width)] if display_optimize else [])
    alpha=target[...,3]
    dx=np.diff(target,axis=1,append=target[:,-1:])
    dy=np.diff(target,axis=0,append=target[-1:])
    structure=np.maximum(np.abs(dx).max(axis=-1),np.abs(dy).max(axis=-1))
    weight=(1+1.4*focus)*(1+2.1*np.minimum(1,structure*6)+.6*(alpha<.05))
    edges=(1+focus)*(.13+1.7*np.minimum(1,structure*10))
    shapes=[tuple(proposals(row,dimensions,density,step)) for row in rows]
    boxes=[union_geometry(options,dimensions) for options in shapes]
    tails=[None]*len(rows)
    bases=[None]*len(rows)
    transit=np.ones(target.shape[:2],dtype=np.float32)
    for i in reversed(range(len(rows))):
        if not boxes[i]:
            continue
        y0,y1,x0,x1=boxes[i]
        view=transit[y0:y1,x0:x1]
        tails[i]=view.copy()
        bases[i]=cover(rows[i],boxes[i],dimensions)
        view*=1-bases[i]*rows[i]["color"][3]

    prefix=np.empty_like(composed)
    prefix[:]=ir["background"]
    altered=0
    for i,row in enumerate(rows):
        box=boxes[i]
        if not box:
            continue
        y0,y1,x0,x1=box
        top,bottom=max(0,y0-1),min(height,y1+1)
        left,right=max(0,x0-1),min(width,x1+1)
        expanded=np.s_[top:bottom,left:right]
        part=np.s_[y0:y1,x0:x1]
        inner=np.s_[y0-top:y1-top,x0-left:x1-left]
        under=prefix[part]
        original_kernel=bases[i]
        color=np.asarray(row["color"],dtype=np.float32)
        tail=tails[i]
        before=composed[part]
        base=before-original_kernel[...,None]*tail[...,None]*(color-color[3]*under)
        desired=target[part]-base
        diff=(composed[expanded]-target[expanded]).copy()
        local_weight=weight[expanded]
        local_edges=edges[expanded]
        old_cost=cost(diff,local_weight,local_edges,density)
        display_patches=[handler for panel in projected if (handler:=panel.patch(box)) is not None]
        display_weight=3.5*density**2
        best_value,best_row,best_color,best_mask,best_pixels=old_cost,row,color,original_kernel,None
        # Distinct geometric proposals retain the total control count. The
        # color of each proposal is solved again against the current blend.
        for candidate in shapes[i]:
            mask=original_kernel if candidate is row else cover(candidate,box,dimensions)
            transmission=mask*tail
            if float(transmission.max())<=.008:
                continue
            for tested in fitted_colors(transmission,under,desired,weight[part],color):
                image=base+transmission[...,None]*(tested-tested[3]*under)
                diff[inner]=image-target[part]
                value=cost(diff,local_weight,local_edges,density)
                if display_patches:
                    display_delta=image-before
                    for handler,ratio in zip(display_patches,(1,.25)):
                        value+=display_weight*ratio*handler(display_delta)
                if value<best_value:
                    best_value,best_row,best_color,best_mask,best_pixels=value,candidate,tested,mask,image
        if best_pixels is not None and old_cost-best_value>max(1.e-6,old_cost*.0008):
            rows[i]={**best_row,"color":best_color.tolist()}
            for handler in display_patches:
                handler(best_pixels-before,commit=True)
            before[:]=best_pixels
            altered+=1
        else:
            best_color,best_mask=color,original_kernel
        under*=1-best_color[3]*best_mask[...,None]
        under+=best_color*best_mask[...,None]
    settled=render(result,*dimensions)
    if float(np.max(np.abs(settled-composed)))>.002:
        raise RuntimeError("Sprite refinement lost composition consistency")
    return result,settled,altered





class DisplayMetric:
    def __init__(self, composed, target, focus, width):
        from micro_detail import scaled_view

        height=max(1,round(target.shape[0]*width/target.shape[1]))
        def coefficients(source,dest):
            density=max(1.,source/dest)
            centers=(np.arange(dest)+.5)*(source/dest)-.5
            delta=(centers[:,None]-np.arange(source)[None,:])/density
            weights=np.where(np.abs(delta)<3,np.sinc(delta)*np.sinc(delta/3),0)
            weights/=weights.sum(axis=1,keepdims=True)
            return weights.astype(np.float32)
        self.x=coefficients(target.shape[1],width)
        self.y=coefficients(target.shape[0],height)
        self.image=self.project(composed,self.x,self.y)
        self.target=scaled_view(target,width)
        mask=scaled_view(focus[...,None],width)[...,0]
        ref=self.target
        c=np.maximum(np.abs(np.diff(ref,axis=0,append=ref[-1:])).max(axis=-1),
                     np.abs(np.diff(ref,axis=1,append=ref[:,-1:])).max(axis=-1))
        self.weight=(.6+.4*ref[...,3])*(1+2.5*np.clip(c*4,0,1))*(1+2*mask)
        self.shape=(height,width)

    @staticmethod
    def project(values,x,y):
        intermediate=np.einsum("is,sxc->ixc",y,values)
        return np.einsum("ixc,jx->ijc",intermediate,x)

    @staticmethod
    def accumulate(diff,weight):
        diff=diff.copy()
        diff[...,3]*=1.35
        base=np.sum(diff**2*weight[...,None])*.25
        dx=np.abs(np.diff(diff,axis=1,append=diff[:,-1:])).max(axis=-1)
        dy=np.abs(np.diff(diff,axis=0,append=diff[-1:])).max(axis=-1)
        return float(base+.048*np.sum(np.maximum(dx,dy)*weight))

    def patch(self, box):
        y0,y1,x0,x1=box
        x=self.x[:,x0:x1]
        y=self.y[:,y0:y1]
        cols=np.flatnonzero(np.any(x!=0,axis=1))
        rows=np.flatnonzero(np.any(y!=0,axis=1))
        if not len(cols) or not len(rows):
            return None
        a,b,c,d=int(rows[0]),int(rows[-1])+1,int(cols[0]),int(cols[-1])+1
        x=x[c:d]
        y=y[a:b]
        top,bottom=max(0,a-1),min(self.shape[0],b+1)
        left,right=max(0,c-1),min(self.shape[1],d+1)
        patch=np.s_[a-top:b-top,c-left:d-left]
        view=self.image[top:bottom,left:right]
        ref=self.target[top:bottom,left:right]
        weights=self.weight[top:bottom,left:right]
        cost=self.accumulate(np.clip(view,0,1)-ref,weights)
        def value(delta, *, commit=False):
            projected=self.project(delta,x,y)
            if commit:
                view[patch]+=projected
                return 0.
            shown=view.copy()
            shown[patch]+=projected
            return self.accumulate(np.clip(shown,0,1)-ref,weights)-cost
        return value

