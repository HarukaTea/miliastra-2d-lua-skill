# SPDX-License-Identifier: MPL-2.0
"""Spend additional controls on the source features missing from a smaller fit."""
import numpy as np

from flat_seed import components
from island_fit import local_shapes
from joint_refine import fitted_colors
from low_count import resize_field
from material_fidelity import material_regions
from native_layers import compose, precise_patch


def grow_paint(model,target,focus,cap):
    available=cap-len(model["splats"])-int(model["background"][3]>.001)
    if available<=0:return model
    height,width=target.shape[:2]
    scale=min(1.,148/max(width,height))
    dims=max(2,round(width*scale)),max(2,round(height*scale))
    reference=resize_field(target,dims)
    priority=resize_field(focus[...,None],dims)[...,0]
    solid,flat,wash=material_regions(reference)
    alpha=reference[...,3]
    canvas=compose(model,*dims)
    under=[];over=[]
    axes=np.asarray([[0,0,0,1],[.23,.65,.12,-.5],[.58,-.36,-.22,0],[-.18,-.4,.58,0]],np.float32)
    for _ in range(available):
        residual=reference-canvas
        weights=1+1.6*priority+3*wash+2.5*flat+10*solid*np.maximum(0.,.97-canvas[...,3])
        channels=np.array([1.,1.,1.,3.5],np.float32)
        regions=[]
        for axis in axes:
            values=residual@axis
            for sign in (-1,1):
                field=sign*values
                high=float(field.max())
                if high<.035:continue
                for cut in (.34,.60):
                    binary=(field>max(.028,cut*min(.65,high))) & (alpha>.08)
                    for y,x in components(binary,2):
                        merit=float(np.sum(weights[y,x]*field[y,x]**2))
                        if merit>.028:regions.append((merit,y,x))
        best_gain=.0001;best=None;tested=set()
        for _,y,x in sorted(regions,key=lambda a:-a[0])[:22]:
            key=(len(y),y[0],x[0],y[-1],x[-1])
            if key in tested:continue
            tested.add(key)
            a=float(np.quantile(alpha[y,x],.85))
            color=np.array([*(np.mean(reference[y,x,:3],axis=0)*a/max(.001,float(alpha[y,x].mean()))),a]).clip(0,1)
            for row in local_shapes(y,x,dims):
                patch=precise_patch(row,dims)
                if patch is None:continue
                roi,k=patch
                local=canvas[roi];diff=residual[roi];wt=weights[roi]
                for ink in fitted_colors(k,local,diff,wt,color):
                    delta=k[...,None]*(ink-ink[3]*local)
                    gain=float(np.einsum("ij,ijk,ijk,k->",wt,delta,2*diff-delta,channels))
                    if gain>best_gain:best_gain,best=gain,(row,ink,roi,delta,False)
                if model["background"][3]<1.e-6:
                    through=k*(1-local[...,3])
                    mass=float(np.sum(wt*through*through))
                    if mass<1.e-5:continue
                    ink=np.einsum("ij,ijk->k",wt*through,diff)/mass
                    ink[3]=np.clip(ink[3],0,1)
                    ink[:3]=np.clip(ink[:3],0,ink[3])
                    delta=through[...,None]*ink
                    gain=float(np.einsum("ij,ijk,ijk,k->",wt,delta,2*diff-delta,channels))
                    if gain>best_gain:best_gain,best=gain,(row,ink,roi,delta,True)
        if best is None:break
        row,ink,roi,delta,behind=best
        canvas[roi]+=delta
        (under if behind else over).append({**row,"color":ink.tolist()})
    return {**model,"splats":[*reversed(under),*model["splats"],*over]}
