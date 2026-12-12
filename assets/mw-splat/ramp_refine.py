# SPDX-License-Identifier: MPL-2.0
"""Refine the ramp of each splat while keeping the original RGBA IR format."""
import copy
import math

import numpy as np
from PIL import Image

RAMP_AT_900 = 64
TEXTURE_OFFSET = 2 / 256


def patch_geometry(row, width, height):
    px, py = row["pos"][0]*width, row["pos"][1]*height
    half_x = row["size"][0]*width*.5*row["scale"][0]
    half_y = row["size"][1]*height*.5*row["scale"][1]
    c,s=math.cos(row["rot"]),math.sin(row["rot"])
    rx,ry=abs(c)*half_x+abs(s)*half_y,abs(s)*half_x+abs(c)*half_y
    cy=height-py
    x0,x1=max(0, math.floor(px-rx)), min(width, math.ceil(px+rx))
    y0,y1=max(0, math.floor(cy-ry)), min(height, math.ceil(cy+ry))
    if x0 >= x1 or y0 >= y1:
        return None
    x=np.arange(x0,x1,dtype=np.float32)[None,:]+.5-px
    y=cy-np.arange(y0,y1,dtype=np.float32)[:,None]-.5
    return (y0,y1,x0,x1), (c*x+s*y,-s*x+c*y)


def sampled_kernel(row, axes, dimensions):
    u,v=axes
    width,height=dimensions
    cap=RAMP_AT_900*height/900
    raw=np.asarray(row["size"],dtype=np.float32)*(width/2,height/2)
    scale=np.asarray(row["scale"],dtype=np.float32)
    hx,hy=raw*scale
    rx,ry=np.minimum(raw,cap)*scale
    a=np.sign(u)*np.maximum(0,np.abs(u)-hx+rx)/max(rx,1e-6)-TEXTURE_OFFSET
    b=np.sign(v)*np.maximum(0,np.abs(v)-hy+ry)/max(ry,1e-6)+TEXTURE_OFFSET
    t=np.clip(1-np.hypot(a,b),0,1)
    return (t*(.5+t*(1.5-t)))*((np.abs(u)<=hx)&(np.abs(v)<=hy))


def encode(premultiplied):
    alpha=premultiplied[...,3:4]
    straight=premultiplied[...,:3]/np.maximum(alpha,1e-6)
    image=np.concatenate((straight,alpha),axis=-1)
    return Image.fromarray(np.uint8(np.rint(np.clip(image,0,1)*255)))


def render(ir, width, height):
    canvas=np.empty((height,width,4),dtype=np.float32)
    canvas[:]=ir["background"]
    for splat in ir["splats"]:
        geometry=patch_geometry(splat,width,height)
        if not geometry:
            continue
        (y0,y1,x0,x1),axes=geometry
        mask=sampled_kernel(splat,axes,(width,height))[...,None]
        color=np.asarray(splat["color"],dtype=np.float32)
        area=canvas[y0:y1,x0:x1]
        area*=1-color[3]*mask
        area+=color*mask
    return canvas


def reduce_ramp(row, factors, dimensions):
    width,height=dimensions
    raw=np.asarray(row["size"],dtype=np.float32)*(.5*width,.5*height)
    cap=RAMP_AT_900*height/900
    old_scale=np.asarray(row["scale"],dtype=np.float32)
    old_ramp=np.minimum(raw,cap)*old_scale
    new_scale=old_scale/np.asarray(factors)
    # Preserve the transition midpoint when the soft edge becomes narrower.
    new_extent=raw*old_scale-.40*(old_ramp-np.minimum(raw,cap)*new_scale)
    new_size=2*new_extent/new_scale/(width,height)
    return {**row,"size":new_size.tolist(),"scale":new_scale.tolist()}


def local_cost(diff, color_weight, edge_weight):
    val=float(np.sum(diff**2*color_weight[...,None]))
    delta_x=np.diff(diff,axis=1)
    delta_y=np.diff(diff,axis=0)
    val+=.80*float(np.sum(delta_x**2*edge_weight[:,:-1,None])+np.sum(delta_y**2*edge_weight[:-1,:,None]))
    return val


def sharpen(ir,target,focus,*,trim_alpha=0.):
    height,width=target.shape[:2]
    dimensions=(width,height)
    result=copy.deepcopy(ir)
    splats=result["splats"]
    coverage=[patch_geometry(row,width,height) for row in splats]
    kernels=[]
    for row,geo in zip(splats,coverage):
        kernels.append(sampled_kernel(row,geo[1],dimensions) if geo else None)
    final=render(result,*dimensions)
    strength=np.maximum(
        np.abs(np.diff(target,axis=0,append=target[-1:])).max(axis=-1),
        np.abs(np.diff(target,axis=1,append=target[:,-1:])).max(axis=-1),
    )
    weight=(1+2*focus)*(1+.9*np.minimum(1,strength*8))
    edges=(1+2*focus)*np.clip(strength*16,.07,1)
    through=np.ones((height,width),dtype=np.float32)
    suffix=[None]*len(splats)
    for i in reversed(range(len(splats))):
        geo=coverage[i]
        if not geo:
            continue
        y0,y1,x0,x1=geo[0]
        block=through[y0:y1,x0:x1]
        suffix[i]=block.copy()
        block*=1-kernels[i]*splats[i]["color"][3]

    prefix=np.empty_like(final)
    prefix[:]=result["background"]
    changed=0
    for i,row in enumerate(splats):
        geo=coverage[i]
        if not geo:
            continue
        (y0,y1,x0,x1),axes=geo
        ylo,yhi=max(0,y0-1),min(height,y1+1)
        xlo,xhi=max(0,x0-1),min(width,x1+1)
        diff=(final[ylo:yhi,xlo:xhi]-target[ylo:yhi,xlo:xhi]).copy()
        d_slice=(slice(y0-ylo,y1-ylo),slice(x0-xlo,x1-xlo))
        local_w=weight[ylo:yhi,xlo:xhi]
        local_edge=edges[ylo:yhi,xlo:xhi]
        # Penalize extra coverage beyond the source. This keeps a broad
        # soft splat from regaining an unwanted halo around a thin outline.
        outside=target[ylo:yhi,xlo:xhi,3]<.025 if trim_alpha else None

        def patch_cost():
            cost=local_cost(diff,local_w,local_edge)
            if trim_alpha:
                cost+=trim_alpha*float(np.maximum(0,diff[...,3][outside]).sum())
            return cost

        base_cost=patch_cost()
        original_diff=diff[d_slice].copy()
        color=np.asarray(row["color"],dtype=np.float32)
        before=prefix[y0:y1,x0:x1]
        old=kernels[i]
        factor=(color-before*color[3])*suffix[i][...,None]
        best_cost,best_kernel,best_row=base_cost,old,row
        use_focus=(local_edge.max()>.18 and base_cost>.00001)
        if use_focus:
            options=[reduce_ramp(row,factors,dimensions)
                     for factors in ((1.30,1),(1,1.30),(1.35,1.35),(1.85,1),(1,1.85))]
            if trim_alpha and np.any(outside[d_slice] & (old>.025)):
                sx,sy=row["scale"]
                options.extend({**row,"scale":[sx*fx,sy*fy]}
                               for fx,fy in ((.95,1),(1,.95),(.95,.95),(.88,1),(1,.88),(.88,.88)))
            for candidate in options:
                new=sampled_kernel(candidate,axes,dimensions)
                diff[d_slice]=original_diff+(new-old)[...,None]*factor
                cost=patch_cost()
                if cost<best_cost:
                    best_cost,best_kernel,best_row=cost,new,candidate
        if best_row is not row and base_cost-best_cost>max(1e-6,base_cost*.0015):
            splats[i]=best_row
            final[y0:y1,x0:x1]+=(best_kernel-old)[...,None]*factor
            changed+=1
        else:
            best_kernel=old
        before*=1-color[3]*best_kernel[...,None]
        before+=color*best_kernel[...,None]
    # Re-render from the exported IR so reports use the exact serialized shapes.
    return result,render(result,*dimensions),changed


