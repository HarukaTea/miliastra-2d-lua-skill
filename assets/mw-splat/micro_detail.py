# SPDX-License-Identifier: MPL-2.0
"""Spend a small part of a splat budget on the remaining sprite details."""
import math
from copy import deepcopy

import numpy as np
from PIL import Image

from ramp_refine import RAMP_AT_900, local_cost, patch_geometry, render, sampled_kernel


def scaled_view(array, width):
    height = max(1, round(array.shape[0]*width/array.shape[1]))
    channels = [
        np.asarray(Image.fromarray(array[...,i]).resize((width,height), Image.Resampling.LANCZOS))
        for i in range(array.shape[2])
    ]
    return np.clip(np.stack(channels, axis=-1), 0, 1)


def sprite_score(target, candidate, display_width, focus, *, interior=False):
    """Evaluate premultiplied color and contrast at the sprite's display scales."""
    scores = []
    for width in (display_width, display_width*2):
        actual, shown = (scaled_view(image,width) for image in (target,candidate))
        priority = scaled_view(np.ascontiguousarray(focus[...,None]),width)[...,0]
        tissue = np.maximum(actual[...,3],shown[...,3])
        contrast = np.maximum(np.abs(np.diff(actual,axis=1,append=actual[:,-1:])).max(axis=-1),
                              np.abs(np.diff(actual,axis=0,append=actual[-1:])).max(axis=-1))
        weight=(.6+.4*tissue)*(1+2.5*np.clip(contrast*4,0,1))*(1+2*priority)
        diff=shown-actual
        diff[...,3]*=1.35
        color_error=math.sqrt(float(np.average(np.mean(diff**2,axis=-1), weights=weight)))
        dx=np.abs(np.diff(diff,axis=1,append=diff[:,-1:])).max(axis=-1)
        dy=np.abs(np.diff(diff,axis=0,append=diff[-1:])).max(axis=-1)
        edge_error=float(np.average(np.maximum(dx,dy),weights=weight))
        inner_error=0.
        if interior:
            # Ignore silhouette/transparent padding and measure the color
            # transitions inside the visible paint at this display scale.
            coverage=actual[...,3]
            next_x=np.minimum(coverage,np.roll(coverage,-1,axis=1))
            next_y=np.minimum(coverage,np.roll(coverage,-1,axis=0))
            next_x[:,-1]=0
            next_y[-1,:]=0
            interior_edge=np.maximum(next_x,next_y)
            inner_weight=np.clip((interior_edge-.82)/.16,0,1)
            inner_weight*=np.clip(contrast*5,.10,1.)
            if inner_weight.sum()>0:
                rgb_diff=diff[...,:3]
                inner_x=np.abs(np.roll(rgb_diff,-1,axis=1)-rgb_diff).max(axis=-1)
                inner_y=np.abs(np.roll(rgb_diff,-1,axis=0)-rgb_diff).max(axis=-1)
                inner_x[next_x<.82]=0
                inner_y[next_y<.82]=0
                inner_error=float(np.average(np.maximum(inner_x,inner_y),weights=inner_weight))
        scores.append((color_error,edge_error,inner_error))
    alpha=target[...,3]
    outside=float(candidate[...,3][alpha<.025].sum()/max(1, float(alpha.sum())))
    color,edge,inner=np.mean(scores,axis=0)
    result=dict(score=float(color+.75*edge+.65*outside+.65*inner),color_rmse=float(color),
                edge_error=float(edge),alpha_spill=outside)
    if interior:
        result["interior_error"]=float(inner)
    return result


def structure_axes(target):
    # Low-cost structure tensor. The dominant stroke orientation is tangent
    # to changes in premultiplied brightness and alpha.
    field = target @ np.asarray([.22,.50,.10,.18],dtype=np.float32)
    gy,gx=np.gradient(field)
    angle=np.empty(field.shape,dtype=np.float32)
    angle[:]=np.arctan2(-gy,gx)+math.pi*.5
    return angle


def shape_for(center, radius, angle, dimensions):
    w,h=dimensions
    x,y=center
    r=np.asarray(radius)
    transition=np.minimum(r*.46,1.2)
    cap=RAMP_AT_900*h/900
    raw=(cap*r/transition).tolist()
    return {
        "pos":[x/w,1-y/h],
        "size":[2*raw[0]/w,2*raw[1]/h],
        "rot":float(angle),
        "scale":[float(r[0]/raw[0]),float(r[1]/raw[1])],
    }


def centers(saliency, separation):
    ranked=saliency.copy()
    for _ in range(18):
        y,x=map(int,np.unravel_index(np.argmax(ranked),ranked.shape))
        if ranked[y,x]<.00005:
            break
        yield x,y
        ranked[max(0,y-separation):y+separation+1,max(0,x-separation):x+separation+1]=0


def sample_patch(canvas,target,shape,dimensions,colors,edges):
    geometry=patch_geometry(shape,*dimensions)
    if not geometry:
        return None
    (y0,y1,x0,x1),axes=geometry
    width,height=dimensions
    left,right=max(0,x0-1),min(width,x1+1)
    top,bottom=max(0,y0-1),min(height,y1+1)
    inner=(slice(y0-top,y1-top),slice(x0-left,x1-left))
    window=np.s_[top:bottom,left:right]
    area=np.s_[y0:y1,x0:x1]
    kernel=sampled_kernel(shape,axes,dimensions)[...,None]
    base=canvas[area]
    wanted=target[area]
    pixel=kernel*colors[area][...,None]
    influence=float(np.sum(kernel*pixel))
    if influence<=1e-6:
        return None
    error=(canvas[window]-target[window]).copy()
    error[...,3]*=1.4
    before=local_cost(error,colors[window],edges[window])
    improvement=0.
    chosen_color=None
    chosen_error=None
    for alpha in (.48,.76,1.0):
        premult=np.clip(np.sum(pixel*(wanted[...,:3]-base[...,:3]*(1-alpha*kernel)),axis=(0,1))/influence,0,alpha)
        color=np.asarray([*premult,alpha],dtype=np.float32)
        candidate=base*(1-alpha*kernel)+color*kernel
        delta=candidate-wanted
        delta[...,3]*=1.4
        error[inner]=delta
        gain=before-local_cost(error,colors[window],edges[window])
        overflow=np.mean(np.maximum(0,candidate[...,3]-np.maximum(base[...,3],wanted[...,3]+.04)))
        gain-=3.5*overflow*kernel.size
        if gain>improvement:
            improvement,chosen_color,chosen_error=gain,color,candidate
    if chosen_color is None:
        return None
    return improvement,{**shape,"color":chosen_color.tolist()},area,chosen_error


def refine_sprite(ir,target,focus,limit,display_width):
    """Append locally optimised detail splats within the fixed final budget."""
    height,width=target.shape[:2]
    dims=width,height
    budget=max(0, limit-len(ir["splats"]))
    edited=deepcopy(ir)
    result=render(ir,*dims)
    alpha=target[...,3]
    angle=structure_axes(target)
    foreground=alpha>=.18
    edge=edge_strength(target)
    colors=(1+2*focus)*(1+2*np.minimum(1,5*edge))
    edge_weights=(1+2*focus)*(.11+np.minimum(1,8*edge))
    sprite_scale=width/display_width
    neighborhood=max(2,round(sprite_scale*1.3))
    for _ in range(budget):
        residual=np.mean((result-target)**2,axis=-1)
        residual+=(np.maximum(0,alpha-result[...,3])**2)*.45
        merit=residual*foreground*(.6+np.minimum(1,4.6*edge))
        best=None
        for x,y in centers(merit,neighborhood):
            tangent=float(angle[y,x])
            for sx,sy,rotation in (
                (.60,.55,0),(.90,.82,0),(1.38,1.14,0),
                (1.65,.65,tangent),(2.25,.82,tangent),(1.6,.68,tangent+math.pi/2),
            ):
                radii=(max(.7,sx*sprite_scale),max(.7,sy*sprite_scale))
                shape=shape_for((x+.5,y+.5),radii,rotation,dims)
                trial=sample_patch(result,target,shape,dims,colors,edge_weights)
                if trial is not None and (best is None or trial[0]>best[0]):
                    best=trial
        if best is None or best[0]<.0025:
            break
        _,row,region,pixels=best
        edited["splats"].append(row)
        result[region]=pixels
    return edited,render(edited,*dims)


def edge_strength(target):
    dx=np.diff(target,axis=1,append=target[:,-1:])
    dy=np.diff(target,axis=0,append=target[-1:])
    return np.maximum(np.abs(dx).max(axis=-1),np.abs(dy).max(axis=-1))



def reallocate_details(ir,target,focus,limit,display_width,quantity=8):
    """Recycle splats that contribute least to color and edge fidelity."""
    width,height=target.shape[1],target.shape[0]
    dims=(width,height)
    original=render(ir,*dims)
    weights=(1+2*focus)*(1+2*np.minimum(1,5*edge_strength(target)))
    detail=.1+np.minimum(1,6*edge_strength(target))
    source=ir["splats"]
    geometry=[patch_geometry(row,*dims) for row in source]
    masks=[sampled_kernel(row,entry[1],dims) if entry else None for row,entry in zip(source,geometry)]
    later=[None]*len(source)
    transit=np.ones(target.shape[:2],dtype=np.float32)
    for i in reversed(range(len(source))):
        if geometry[i] is None:
            continue
        y0,y1,x0,x1=geometry[i][0]
        current=transit[y0:y1,x0:x1]
        later[i]=current.copy()
        current*=1-source[i]["color"][3]*masks[i]
    beneath=np.empty_like(target)
    beneath[:]=ir["background"]
    removals=[]
    for i,row in enumerate(source):
        if geometry[i] is None:
            removals.append((0.,i))
            continue
        y0,y1,x0,x1=geometry[i][0]
        local_y0,local_y1=max(0,y0-1),min(height,y1+1)
        local_x0,local_x1=max(0,x0-1),min(width,x1+1)
        block=np.s_[y0:y1,x0:x1]
        outline=np.s_[local_y0:local_y1,local_x0:local_x1]
        kernel=masks[i][...,None]
        color=np.asarray(row["color"],dtype=np.float32)
        prefix=beneath[block]
        delta=kernel*(color-color[3]*prefix)
        diff=(original[outline]-target[outline]).copy()
        cost=local_cost(diff,weights[outline],detail[outline])
        diff[y0-local_y0:y1-local_y0,x0-local_x0:x1-local_x0]-=delta*later[i][...,None]
        removals.append((local_cost(diff,weights[outline],detail[outline])-cost,i))
        prefix+=delta
    count=min(quantity,max(0,len(source)-1))
    dropped={i for _,i in sorted(removals)[:count]}
    base={**ir,"splats":[row for i,row in enumerate(source) if i not in dropped]}
    return refine_sprite(base,target,focus,limit,display_width)

