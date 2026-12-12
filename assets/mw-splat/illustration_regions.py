# SPDX-License-Identifier: MPL-2.0
"""Allocate spare native controls to measured local colour and contour deficits."""
import math
from pathlib import Path

import numpy as np
from PIL import Image
from illustration_fit import compose, prune, reference, search_row, weights
from illustration_detail import local_error, patch_for, thin_ridges
from illustration_focus import mouth_layers
from illustration_strokes import arc_options, stroke_options
from low_count import pack_rows, unpack_row
from native_layers import precise_patch, quantize


def shortage(target,frame):
    a=target[...,:3]+.5*(1-target[...,3:]);b=frame[...,:3]+.5*(1-frame[...,3:])
    gap=np.max(abs(a-b),axis=2)
    for axis in (0,1):
        ga=np.diff(a,axis=axis,prepend=np.take(a,[0],axis=axis))
        gb=np.diff(b,axis=axis,prepend=np.take(b,[0],axis=axis))
        gap+=1.45*np.max(abs(ga-gb),axis=2)
    return gap


def windows(target,canvas,pair,limit=7):
    h,w=target.shape[:2];output=[]
    def box(x,y,hw,hh):
        return (max(0,round(x-hw)),max(0,round(y-hh)),min(w,round(x+hw)),min(h,round(y+hh)))
    for cx,cy,dx,dy,_ in pair:
        output.append(box(cx*w,cy*h,dx*w*.81,dy*h*.85))
    used=np.zeros((h,w),np.float32)
    for l,t,r,b in output:used[t:b,l:r]=1
    gap=shortage(target,canvas)*weights(target)
    for _ in range(limit):
        choices=[]
        for hh in (.083,.13):
            for x in np.linspace(0,1,12):
                for y in np.linspace(0,1,12):
                    bounds=box(x*w,y*h,hh*w,hh*h);l,t,r,b=bounds
                    if r-l<8 or b-t<8:continue
                    region=gap[t:b,l:r];coverage=used[t:b,l:r].mean()
                    score=(np.mean(region)+.24*np.quantile(region,.85))*max(0.,1-coverage)**3
                    choices.append((score,bounds))
        if not choices:break
        _,bounds=max(choices);output.append(bounds)
        l,t,r,b=bounds;used[t:b,l:r]=1
    return output


def full_row(row,box,dims):
    l,t,r,b=box
    p=np.array(unpack_row(row,r-l,b-t))[None,:]
    p[0,:2]+=(l,t)
    return pack_rows({"splats":[row]},p,*dims)["splats"][0]


def local_pass(model, source, pair, cap, work):
    if cap<12:return model,[]
    target=reference(source,544)
    dims=target.shape[1::-1]
    slots=min(22,max(4,round(cap*.047)))
    base=prune(model,source,cap-slots,192,pair)
    frame=compose(base,*dims)
    boxes=windows(target,frame,pair,4)
    frame_weights=weights(target)
    available={j:0 for j in range(len(boxes))}
    accepted=[]
    rows=list(base["splats"])
    for j,(l,t,r,b) in enumerate(boxes):
        if min(r-l,b-t)<6:continue
        available[j]=1
    cache={}
    def propose(j,iteration):
        l,t,r,b=boxes[j]
        roi=np.s_[t:b,l:r];tar=target[roi];old=frame[roi]
        weight=frame_weights[roi].copy()
        dark,light=thin_ridges(tar)
        weight*=1+.78*np.minimum(1.,7*(dark+light))
        if j<len(pair):
            # A small connected catchlight carries more information than a
            # similar colour error spread over a plain cheek.
            weight*=1+.44*np.minimum(1.,5*shortage(tar,old))
        cand=search_row(old,tar-old,np.ones_like(weight),weight,work,
                        17331+j*109+iteration*1879,1900,contained=True)
        if not cand:return None
        _,local=cand;row=full_row(local,boxes[j],dims)
        z=precise_patch(row,dims)
        if z is None:return None
        area,k=z
        old=frame[area];colour=np.array(row["color"],np.float32)
        new=old+k[...,None]*(colour-colour[3]*old)
        gain=(local_error(target[area]-old,frame_weights[area])-local_error(target[area]-new,frame_weights[area]))
        if gain<=0:return None
        return (gain*(1.65 if j<len(pair) else 1.),row,area,new)
    for step in range(slots):
        for j,allowed in available.items():
            if allowed and j not in cache:cache[j]=propose(j,step)
        items=[(z[0],i,z) for i,z in cache.items() if z is not None]
        if not items:break
        _,j,(_,row,area,new)=max(items,key=lambda it:it[0])
        rows.append(row);frame[area]=new
        accepted.append(j)
        a,b=area
        for i,(l,t,r,bottom) in enumerate(boxes):
            if not(a.stop<=t or a.start>=bottom or b.stop<=l or b.start>=r):cache.pop(i,None)
    return quantize({**base,"splats":rows}),[{"box":list(b),"added":accepted.count(i)} for i,b in enumerate(boxes)]


def line_pass(model,source,pair,cap):
    if cap<14:return model,{}
    target=reference(source,464);dims=target.shape[1::-1]
    mouth,extents=mouth_layers(target,pair) if pair else ([],None)
    reserve=min(24,max(4,round(cap*.085)))
    base=prune(model,source,max(0,cap-reserve-len(mouth)),192,pair)
    frame=compose(base,*dims)
    importance=weights(target)
    options=[]
    from itertools import chain
    for group,factor in chain(stroke_options(target),arc_options(target)):
        item=patch_for(group,dims)
        if item:options.append((group,factor,*item))
    def score(o):
        group,factor,area,paint=o
        old=frame[area];proj=old*(1-paint[...,3:])+paint
        gain=local_error(target[area]-old,importance[area])-local_error(target[area]-proj,importance[area])
        return gain*factor/(len(group)**.86)
    costs=np.array([score(q) for q in options]);rows=list(base["splats"])
    before=len(rows)
    while len(rows)-before<reserve and len(costs):
        i=int(np.argmax(costs))
        if costs[i]<=.016:break
        group,_,reg,k=options[i];costs[i]=-np.inf
        if len(rows)-before+len(group)>reserve:continue
        rows.extend(group);frame[reg]=frame[reg]*(1-k[...,3:])+k
        a,b=reg
        for j,(_,_,(y,x),_) in enumerate(options):
            if np.isfinite(costs[j]) and not(a.stop<=y.start or a.start>=y.stop or b.stop<=x.start or b.start>=x.stop):
                costs[j]=score(options[j])
    if mouth:
        reg,paint=patch_for(mouth,dims)
        old=frame[reg];proj=old*(1-paint[...,3:])+paint
        if local_error(target[reg]-proj,importance[reg])<local_error(target[reg]-old,importance[reg]):
            rows.extend(mouth)
    return quantize({**base,"splats":rows}),{"curve_controls":len(rows)-before,
             "detected_line":None if extents is None else [q.tolist() for q in extents]}


def finish_mouth(model,source,pair,cap):
    if not pair or cap<25:return model,False
    target=reference(source,550);dims=target.shape[1::-1]
    mouth,extent=mouth_layers(target,pair)
    if not mouth:return model,False
    region,_=patch_for(mouth,dims);original=compose(model,*dims)
    line=[r for r in mouth if r.get("kind","splat")!="splat"]
    if not line:return model,False
    mask=compose({"background":[0.,0.,0.,0.],"splats":line},*dims)[region][...,3]
    true=target[region];weight=weights(true)
    y,x=np.nonzero(mask>.25)
    if not len(x):return model,False
    selected=(x>=np.quantile(x,.14))&(x<=np.quantile(x,.86))
    y,x=y[selected],x[selected]
    stride=max(2,round(true.shape[0]*.13))
    lum=np.array([.27,.54,.19],np.float32)
    def contrast(image):
        values=image[...,:3]@lum
        return .5*(values[np.maximum(0,y-stride),x]+values[np.minimum(len(values)-1,y+stride),x])-values[y,x]
    expected=contrast(true);supported=expected>.008
    def gap(image):
        if not supported.any():return 0.
        return float(np.mean(np.minimum(2.,abs(contrast(image)[supported]-expected[supported])/(.022+expected[supported]))))
    old=local_error(true-original[region],weight);before=gap(original[region]);best=None
    variants=[line,mouth]
    if len(line)>=4:variants.append(line[1:-1])
    for group in variants:
        added=[{**row,"feature":"traced_line"} for row in group]
        candidate=quantize({**model,"splats":[*model["splats"],*added]})
        candidate=prune(candidate,source,cap,197,pair,keep_last=len(added))
        frame=compose(candidate,*dims);local=local_error(true-frame[region],weight);err=gap(frame[region])
        drift=float(np.mean(abs(target[...,:3]-frame[...,:3]))-np.mean(abs(target[...,:3]-original[...,:3])))
        if (local<old*.972 or (err<before-.045 and local<old*1.20)) and drift<.001:
            score=local/max(.001,old)+.95*err+55*drift
            if best is None or score<best[0]:best=score,candidate
    return (best[1],True) if best else (model,False)


def final_accents(model,source,pair,cap):
    from illustration_glints import glints
    from illustration_focus import eye_layers
    if not pair or cap<40:return model,[]
    target=reference(source,552);dims=target.shape[1::-1]
    accepted=[]
    for i,eye in enumerate(pair):
        bags=[]
        marks=glints(target,eye)
        # Compare each reflection together with its own faint rim. An
        # unrelated bright patch cannot veto a sound reflection beside it.
        glint=[]
        for mark in marks:
            glint.append(mark)
            if min(mark["color"][:3])>.85:
                if len(glint)==2:
                    # A rectangular old highlight can extend beyond the pearl.
                    # Repaint its immediate surround from the measured ring.
                    tint=glint[0]
                    expanded={**tint,"size":[v*1.30 for v in tint["size"]]}
                    bags.append(("glint",[expanded,mark]))
                bags.append(("glint",glint));glint=[]
        if glint:bags.append(("glint",glint))
        radial=[r for r in eye_layers(target,eye) if r.get("ink_group")]
        if radial:bags.append(("radial",radial))
        for name,new in bags:
            # Replace redundant components at a constant count. Compare the
            # observed object at display scale as well as its neighbourhood.
            candidate=quantize({**model,"splats":[*model["splats"],*new]})
            candidate=prune(candidate,source,cap,216,pair,keep_last=len(new))
            x,y,w,h,_=eye;dh,dw=target.shape[:2]
            reg=np.s_[max(0,int((y-.70*h)*dh)):min(dh,math.ceil((y+.76*h)*dh)),
                      max(0,int((x-.70*w)*dw)):min(dw,math.ceil((x+.70*w)*dw))]
            weight=weights(target)
            before=compose(model,*dims);after=compose(candidate,*dims)
            old=local_error(target[reg]-before[reg],weight[reg]);now=local_error(target[reg]-after[reg],weight[reg])
            if now>=old*(.997 if name=="glint" else .985):continue
            whole=np.mean(np.abs(target[...,:3]-after[...,:3]))-np.mean(np.abs(target[...,:3]-before[...,:3]))
            if whole>max(.00032,.95*(old-now)/(dw*dh)):continue
            model=candidate;accepted.append({"focus":i,"primitive_group":name,"controls":len(new)})
    return model,accepted


def exchange_curves(model,source,pair,cap):
    from itertools import chain
    from illustration_focus import focal_weight
    if cap<18:return model,0
    target=reference(source,378);dims=target.shape[1::-1]
    importance=weights(target)*np.sqrt(focal_weight(target,pair))
    proposals=[]
    for group,_ in chain(stroke_options(target),arc_options(target)):
        patch=patch_for(group,dims)
        if patch is not None:proposals.append((group,*patch))
    accepted=0
    for _ in range(7):
        if not proposals:break
        current=compose(model,*dims)
        old_loss=local_error(target-current,importance)
        expense={}
        for n in sorted({len(group) for group,_,_ in proposals}):
            removed=prune(model,source,max(0,cap-n),177,pair)
            frame=compose(removed,*dims)
            expense[n]=(removed,frame,local_error(target-frame,importance)-old_loss)
        best_gain=.02;best=None
        for i,(group,region,ink) in enumerate(proposals):
            removed,frame,price=expense[len(group)]
            under=frame[region];new=under*(1-ink[...,3:])+ink
            gain=local_error(target[region]-under,importance[region])-local_error(target[region]-new,importance[region])-price
            if gain>best_gain:best_gain=gain;best=i
        if best is None:break
        group,_,_=proposals.pop(best)
        trimmed=expense[len(group)][0]
        model=quantize({**trimmed,"splats":[*trimmed["splats"],*group]})
        accepted+=len(group)
    return model,accepted
