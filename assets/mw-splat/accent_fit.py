# SPDX-License-Identifier: MPL-2.0
"""Recover small signed colour strokes inside opaque paint using existing control slots."""
import numpy as np

from flat_seed import components, region_shape
from low_count import box_average, paint_gain, removal_order, resize_field, train_stack, without
from material_fidelity import EdgeCheck,MaterialCheck,erode
from native_layers import assess_native,compose,native_admissible,native_report,precise_patch,quality


def features(straight):
    r,g,b=straight.transpose(2,0,1)
    return np.stack((.22*r+.61*g+.17*b,r-b,g-(r+b)*.5),axis=-1)


def paint_accents(ir,reference,focus,limit):
    room=limit-len(ir["splats"])
    if room<=0:
        return ir
    h,w=reference.shape[:2]
    scale=min(1.,140/max(h,w))
    dims=max(2,round(w*scale)),max(2,round(h*scale))
    target=resize_field(reference,dims)
    alpha=target[...,3]
    inside=erode(alpha>.88)
    if inside.sum()<5:
        return ir
    pixels=compose(ir,*dims)
    actual=features(target[...,:3]/np.maximum(alpha[...,None],1.e-6))
    shown=features(pixels[...,:3]/np.maximum(pixels[...,3:],1.e-6))
    radius=max(2,round(.047*max(dims)))
    mass=np.maximum(.01,box_average(alpha,radius))
    smooth=np.stack([box_average(ch*alpha,radius)/mass for ch in actual.transpose(2,0,1)],axis=-1)
    relief=actual-smooth
    missing=actual-shown
    contrast=np.where(relief*missing>0,np.minimum(np.abs(relief)*1.8,np.abs(missing)),0.)
    priority=resize_field(focus[...,None],dims)[...,0]
    weight=(1+priority)*(1+8*np.minimum(1,contrast.max(axis=2)*6)*inside+1.5*(alpha<.025))
    parts=[]
    for channel in range(3):
        for sign in (-1,1):
            # Polarity separates two touching ink strokes of opposing colour.
            field=contrast[...,channel]
            mask=inside & (sign*relief[...,channel]>.02) & (field>.045)
            for ys,xs in components(mask,3):
                merit=float(np.sum(field[ys,xs]**2*(1+priority[ys,xs])))
                parts.append((merit,ys,xs))
    bank=[]
    for _,ys,xs in sorted(parts,key=lambda item:-item[0])[:26]:
        groups=[(ys,xs)]
        if len(xs)>18:
            points=np.column_stack((xs,ys)).astype(float)
            points-=points.mean(axis=0)
            values,axes=np.linalg.eigh(points.T@points)
            if values[1]>values[0]*2:
                along=points@axes[:,1]
                for section in np.array_split(np.argsort(along),2):
                    groups.append((ys[section],xs[section]))
        for yy,xx in groups:
            match,row=region_shape(yy,xx,dims)
            if match>.38:
                bank.append(row)
    rows=list(ir["splats"])
    for _ in range(room):
        residual=target-pixels
        winner,gain_best=None,.0001
        for i,row in enumerate(bank):
            result=paint_gain(row,pixels,residual,weight,dims)
            if result is not None and result[0]>gain_best:
                winner,gain_best=(i,result[1]),result[0]
        if winner is None:
            break
        i,color=winner
        row={**bank.pop(i),"color":color.tolist()}
        roi,k=precise_patch(row,dims)
        pixels[roi]+=k[...,None]*(color-color[3]*pixels[roi])
        rows.append(row)
    return {**ir,"splats":rows}


def finish_accents(model,image,report,reference,focus,display_width,preserve_inner,measure,budget):
    cap=budget-report["background_controls"]
    n=len(model["splats"])
    original=report["after"]
    best=(model,image,report)
    if 3<=n<=cap<=64 and original["score"]>.001:
        h,w=reference.shape[:2]
        material=MaterialCheck(reference)
        edge=EdgeCheck(reference,display_width)
        support=report["pixel_support"]
        order=removal_order(model,reference,focus)
        give_back=max(1,min(4,round(n*.16)))
        for cut in sorted({0,give_back}):
            retained=without(model,order[:cut])
            # Use at most one spare slot above the otherwise preferred count.
            limit=min(cap,n+1)
            fresh=paint_accents(retained,reference,focus,limit)
            if len(fresh["splats"])<=len(retained["splats"]):
                continue
            choices=[fresh]
            choices.extend(c for _,c in train_stack(fresh,reference,focus,display_width,preserve_inner,58))
            for candidate in choices:
                ir,pixels,m=assess_native(candidate,w,h,material,edge,measure)
                extra=max(0,len(ir["splats"])-len(best[0]["splats"]))
                improve=quality(best[2]["after"])-quality(m)
                if (improve>.0005+.0015*extra and m["score"]<=min(original["score"],report["before"]["score"])+.0003
                        and native_admissible(m,original,support) and native_admissible(m,report["before"],support)):
                    best=(ir,pixels,native_report(ir,m,report["before"],support,"interior_accents"))
    result,pixels,stats=best
    return result,pixels,{**stats,"accent_pass":True}
