# SPDX-License-Identifier: MPL-2.0
"""Recover contiguous paint regions and their outline undercoat for low-count native art."""
import math
from collections import deque

import numpy as np

from low_count import resize_field
from material_fidelity import erode
from native_layers import precise_patch, solid_row


def components(mask, minimum):
    h,w=mask.shape
    pending=mask.copy()
    for y,x in zip(*np.nonzero(mask)):
        if not pending[y,x]:
            continue
        pending[y,x]=False
        points=[]
        queue=deque([(int(y),int(x))])
        while queue:
            a,b=queue.popleft()
            points.append((a,b))
            for yy,xx in ((a-1,b),(a+1,b),(a,b-1),(a,b+1)):
                if 0<=yy<h and 0<=xx<w and pending[yy,xx]:
                    pending[yy,xx]=False
                    queue.append((yy,xx))
        if len(points)>=minimum:
            coords=np.array(points)
            yield coords[:,0],coords[:,1]


def region_shape(ys,xs,dims):
    """Choose one oriented native silhouette for this component, including its real holes in the score."""
    h,w=dims[1],dims[0]
    pixels=np.zeros((h,w),dtype=bool)
    pixels[ys,xs]=True
    x,y=xs+.5,ys+.5
    cx,cy=x.mean(),y.mean()
    dx,dy=x-cx,y-cy
    main=.5*math.atan2(2*(dx*dy).sum(),(dx*dx-dy*dy).sum())
    best_value,best=0.,None
    for angle in {0.,round(main,6)}:
        c,s=math.cos(angle),math.sin(angle)
        u,v=x*c+y*s,-x*s+y*c
        left,right=u.min()-.5,u.max()+.5
        top,bottom=v.min()-.5,v.max()+.5
        a,b=(left+right)*.5,(top+bottom)*.5
        ex,ey=(right-left)*.5,(bottom-top)*.5
        for kind,kx,ky,turn in (("ellipse",1.,1.,0),("rectangle",.98,.98,0),
                                ("triangle",1.,1.,0),("triangle",1.,1.,math.pi),
                                ("triangle",1.,1.,math.pi/2),("triangle",1.,1.,-math.pi/2)):
            sx,sy=(ey,ex) if abs(abs(turn)-math.pi/2)<1e-6 else (ex,ey)
            row=solid_row(kind,a*c-b*s,a*s+b*c,sx*kx,sy*ky,-angle+turn,dims)
            area,k=precise_patch(row,dims)
            overlap=k[pixels[area]].sum()
            value=overlap/max(1,len(xs)+k.sum()-overlap)
            if value>best_value:
                best_value,best=float(value),row
    return best_value,best


def region_seed(ir,reference,focus,budget):
    h,w=reference.shape[:2]
    scale=min(1.,112/max(h,w))
    dims=max(2,round(w*scale)),max(2,round(h*scale))
    target=resize_field(reference,dims)
    alpha=target[...,3]
    body=alpha>max(.05,float(alpha.max())*.52)
    ys,xs=np.nonzero(body)
    if len(xs)<4:
        return None
    fit,body_row=region_shape(ys,xs,dims)
    if fit<.67:
        return None
    rgb=np.clip(target[...,:3]/np.maximum(alpha[...,None],1e-6),0,1)
    bins=np.clip((rgb*15.99).astype(np.int32),0,15)
    keys=bins[...,0]*256+bins[...,1]*16+bins[...,2]
    rim=body & ~erode(np.pad(body,2),2)[2:-2,2:-2]
    def material(mask):
        hist=np.bincount(keys[mask],minlength=4096)
        dominant=mask & (keys==hist.argmax())
        color=np.median(rgb[dominant],axis=0)
        opacity=float(np.percentile(alpha[mask],90))
        return [*(color*opacity),opacity]
    body_row={**body_row,"color":material(rim if rim.any() else body)}
    bank=[]
    hist=np.bincount(keys[body],minlength=4096)
    # Adjacent quantization bins can describe the same original ink. Merge by
    # colour distance before finding connected components in image space.
    palette=[]
    for code in np.argsort(-hist):
        if hist[code]<3 or len(palette)>=20:
            break
        ink=np.median(rgb[body & (keys==code)],axis=0)
        if any(np.max(np.abs(ink-other))<.083 for other in palette):
            continue
        palette.append(ink)
        similar=body & (np.max(np.abs(rgb-ink),axis=2)<.099)
        for py,px in components(similar,max(4,round(len(xs)*.0011))):
            match,row=region_shape(py,px,dims)
            if match<.48:
                continue
            a=float(np.percentile(alpha[py,px],88))
            color=np.array([*np.median(rgb[py,px],axis=0)*a,a],dtype=np.float32)
            area,k=precise_patch(row,dims)
            bank.append(({**row,"color":color.tolist()},area,k[...,None],color))
    if not bank:
        return None
    rows=[body_row]
    pixels=np.empty_like(target)
    pixels[:]=ir["background"]
    roi,k=precise_patch(body_row,dims)
    color=np.array(body_row["color"],dtype=np.float32)
    pixels[roi]+=k[...,None]*(color-color[3]*pixels[roi])
    weight=(1+2*resize_field(focus[...,None],dims)[...,0])*(1+.75*rim+1.1*(alpha<.05))
    for _ in range(budget-1):
        residual=target-pixels
        winner,best=None,0.
        for i,(_,roi,k,color) in enumerate(bank):
            delta=k*(color-color[3]*pixels[roi])
            gains=np.einsum("ij,ijk,ijk->k",weight[roi],delta,2*residual[roi]-delta)
            gain=float(gains[:3].sum()+2.8*gains[3])
            if gain>best:
                winner,best=i,gain
        if winner is None:
            break
        row,roi,k,color=bank.pop(winner)
        pixels[roi]+=k*(color-color[3]*pixels[roi])
        rows.append(row)
    return {**ir,"splats":rows}
