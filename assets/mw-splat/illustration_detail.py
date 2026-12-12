# SPDX-License-Identifier: MPL-2.0
"""Recover coherent visible islands and narrow ink strokes from source pixels."""
import math

import numpy as np
from PIL import Image, ImageFilter

from flat_seed import components
from illustration_fit import reference, weights
from native_layers import compose, precise_patch, solid_row


def convex_hull(points):
    pts=sorted(map(tuple,points))
    def turn(o,a,b):
        return (a[0]-o[0])*(b[1]-o[1])-(a[1]-o[1])*(b[0]-o[0])
    def side(seq):
        result=[]
        for p in seq:
            while len(result)>1 and turn(result[-2],result[-1],p)<=0:
                result.pop()
            result.append(p)
        return result
    return np.array(side(pts)[:-1]+side(reversed(pts))[:-1])


def thin_ridges(target):
    rgb=target[...,:3]+.5*(1-target[...,3:])
    lum=rgb @ np.array([.27,.54,.19],np.float32)
    near=np.pad(lum,3,mode="edge")
    h,w=lum.shape
    dark=np.zeros_like(lum);light=np.zeros_like(lum)
    for dy,dx in ((0,2),(2,0),(2,2),(2,-2),(1,3),(3,1),(3,-1),(1,-3)):
        a=near[3+dy:3+dy+h,3+dx:3+dx+w]-lum
        b=near[3-dy:3-dy+h,3-dx:3-dx+w]-lum
        dark=np.maximum(dark,np.minimum(a,b))
        light=np.maximum(light,np.minimum(-a,-b))
    return dark,light


def painted(kind, center, hx, hy, angle, dims, rgb):
    row=solid_row(kind,*center,max(.30,hx),max(.30,hy),angle,dims)
    return {**row,"color":[*np.clip(rgb,0,1),1.]}


def component_rows(ys,xs,target,ridge=False):
    h,w=target.shape[:2]
    points=np.column_stack((xs+.5,ys+.5))
    center=points.mean(0);delta=points-center
    eig,vec=np.linalg.eigh(delta.T @ delta/len(points))
    u,v=vec[:,1],vec[:,0]
    t,z=delta@u,delta@v
    lo,hi=t.min()-.43,t.max()+.43
    length=hi-lo
    if length<2.8 or length>max(w,h)*.62:
        return []
    ratio=math.sqrt(max(eig[1],.2)/max(eig[0],.09))
    small=target[ys,xs]
    if small[:,3].min()<.99:
        return []
    rgb=np.median(small[:,:3],axis=0)
    angle=-math.atan2(u[1],u[0])
    dims=(w,h)
    proposals=[]
    # Solid isolated dots, highlights and slender marks get native curved rims.
    dot=painted("ellipse",center,2*math.sqrt(max(eig[1],.12)),
                2*math.sqrt(max(eig[0],.12)),angle,dims,rgb)
    if len(points)>5:
        proposals.append(([dot],1.))
    if len(points)<9:
        return proposals
    if ratio>1.80 and (ridge or ratio>2.3):
        # Fit the centreline and thickness in its own principal axes.
        # Each capsule overlaps its neighbours and samples its local ink.
        n=int(np.clip(round(length / max(6.,math.sqrt(eig[0]) * 5.8)),2,6))
        bins=np.linspace(lo,hi,n+1)
        knots=[]
        for a,b in zip(bins,bins[1:]):
            sel=(t>=a)&(t<=b)
            if sel.sum()<2:
                continue
            tt=t[sel];zz=z[sel]
            slope=np.sum((tt-tt.mean())*(zz-np.mean(zz)))/(np.sum((tt-tt.mean())**2)+.12)
            off=np.median(zz-slope*(tt-tt.mean()))
            normal=zz-(off+slope*(tt-tt.mean()))
            mid=center+tt.mean()*u+off*v
            unit=u+slope*v
            width=(np.quantile(normal,.96)-np.quantile(normal,.04)+.84)/math.sqrt(1+slope*slope)
            knots.append((mid,unit/math.sqrt(1+slope*slope),np.ptp(tt)*math.sqrt(1+slope*slope)+.75,width,sel))
        if len(knots)>=2:
            rows=[]
            for mid,unit,span,width,sel in knots:
                ink=np.percentile(small[sel,:3],50,axis=0)
                rows.append(painted("ellipse",mid,span*.65,width*.60,-math.atan2(unit[1],unit[0]),dims,ink))
            proposals.append((rows,1.55 if ridge else 1.4))
    if ridge or ratio>2.1 or len(points)<28:
        return proposals
    # Four radially separated points around a concave island. The orientation
    # is measured from the boundary; a rotated emblem takes the same route.
    x0,x1=xs.min(),xs.max();y0,y1=ys.min(),ys.max()
    mask=np.zeros((y1-y0+3,x1-x0+3),bool)
    mask[ys-y0+1,xs-x0+1]=True
    mid=mask[1:-1,1:-1]
    edge=mid&~(mask[:-2,1:-1]&mask[2:,1:-1]&mask[1:-1,:-2]&mask[1:-1,2:])
    ey,ex=np.nonzero(edge)
    rim=np.column_stack((ex+x0+.5,ey+y0+.5))
    hull=convex_hull(rim)
    area=.5*abs(hull[:,0] @ np.roll(hull[:,1],1)-hull[:,1] @ np.roll(hull[:,0],1))
    if not .43 < len(points)/max(1,area+length*.65) < .89:
        return proposals
    dr=rim-center;dist=np.linalg.norm(dr,axis=1);phase=np.arctan2(dr[:,1],dr[:,0])
    origin=np.angle(np.sum((dist/max(1.,dist.max()))**7 * np.exp(4j*phase)))/4
    tips=[];valleys=[]
    for j in range(4):
        axis=origin+j*math.pi/2
        def near(a,width):
            return abs(np.angle(np.exp(1j*(phase-a))))<width
        peak=np.flatnonzero(near(axis,.51));dip=np.flatnonzero(near(axis+math.pi/4,.42))
        if not len(peak) or not len(dip):
            return proposals
        tips.append(rim[peak[np.argmax(dist[peak])]])
        valleys.append(rim[dip[np.argmin(dist[dip])]])
    ray=np.linalg.norm(np.asarray(tips)-center,axis=1)
    valley=np.linalg.norm(np.asarray(valleys)-center,axis=1)
    if np.min(ray/np.maximum(1.,.5*(valley+np.roll(valley,1))))<1.16 or ray.mean()/max(1.,valley.mean())<1.42:
        return proposals
    rows=[]
    for j,tip in enumerate(tips):
        a,b=valleys[j-1],valleys[j]
        foot=.5*(a+b);axis=tip-foot
        rows.append(painted("triangle",.5*(tip+foot),.56*np.linalg.norm(a-b),
                            .53*np.linalg.norm(axis),math.atan2(-axis[0],-axis[1]),dims,rgb))
    rows.append(painted("ellipse",center,valley.mean()*1.04,valley.mean()*.99,0.,dims,rgb))
    from illustration_union import fitted_union
    rows=fitted_union(rows,mask.astype(float),x0-1,y0-1,dims,steps=25)
    proposals.append((rows,2.4))
    return proposals


def source_features(source, side):
    target=reference(source,side);h,w=target.shape[:2]
    rgb=target[...,:3]+.5*(1-target[...,3:])
    image=Image.fromarray((rgb*255+.5).astype(np.uint8))
    r,g,b=rgb.transpose(2,0,1)
    luma=.25*r+.57*g+.18*b
    dark,light=thin_ridges(target)
    def masks():
        for count in (15,32):
            labels=np.asarray(image.quantize(count,dither=Image.Dither.NONE))
            for lab in np.unique(labels):
                yield labels==lab, False
        for field,levels in [(luma,[.085,.18,.33,.57,.83,.91,.96]),(r-g,[.14,.24,.37]),
                             (b-g,[.12,.24,.34]),(r-b,[.16,.33])]:
            for lev in levels:
                yield field>lev,False
        for field in (dark,light):
            for level in (.024,.076,.165):
                yield field>level,True
    seen=set()
    result=[]
    minsize=max(4,round(h*w*.000047))
    for mask,ridge in masks():
        for ys,xs in components(mask,minsize):
            n=len(ys)
            if n>h*w*.038 or xs.max()-xs.min()<1 or ys.max()-ys.min()<1:
                continue
            # Duplicate thresholds of the same feature are common on flat paint.
            key=(round(xs.mean()/1.75),round(ys.mean()/1.75),round(math.log(n)*4),ridge)
            if key in seen:
                continue
            seen.add(key)
            for rows,factor in component_rows(ys,xs,target,ridge):
                result.append((rows,factor))
    return result


def patch_for(rows,dims):
    patches=[precise_patch(row,dims) for row in rows]
    if any(p is None for p in patches):
        return None
    top=max(0,min(p[0][0].start for p in patches)-1)
    bottom=min(dims[1],max(p[0][0].stop for p in patches)+1)
    left=max(0,min(p[0][1].start for p in patches)-1)
    right=min(dims[0],max(p[0][1].stop for p in patches)+1)
    region=np.s_[top:bottom,left:right]
    paint=np.zeros((bottom-top,right-left,4),np.float32)
    for (yyxx,k),row in zip(patches,rows):
        yy,xx=yyxx
        area=np.s_[yy.start-top:yy.stop-top,xx.start-left:xx.stop-left]
        ink=np.asarray(row["color"],np.float32)
        paint[area]+=k[...,None]*(ink-ink[3]*paint[area])
    return region,paint


def local_error(residual,priority):
    err=np.abs(residual)
    loss=np.sum(priority[...,None]*(err*err+.048*err))
    for axis in (0,1):
        delta=np.abs(np.diff(residual,axis=axis))
        w=np.minimum(np.take(priority,range(priority.shape[axis]-1),axis=axis),
                     np.take(priority,range(1,priority.shape[axis]),axis=axis))
        loss+=1.5*np.sum(w[...,None]*(delta*delta+.035*delta))
    return float(loss)


def details(model, source, slots, side=360):
    if slots<=0:
        return model
    target=reference(source,side);dims=target.shape[1::-1]
    dark,light=thin_ridges(target)
    importance=weights(target)*(1+2.2*np.minimum(1,9*(dark+light)))
    canvas=compose(model,*dims)
    options=[]
    for rows,factor in source_features(source,side):
        patch=patch_for(rows,dims)
        if patch:
            options.append((rows,factor,*patch))
    def value(option):
        rows,factor,area,paint=option
        old=canvas[area]
        new=old*(1-paint[...,3:])+paint
        residual=target[area]-old
        benefit=local_error(residual,importance[area])-local_error(target[area]-new,importance[area])
        return benefit*factor/(len(rows)**.85)
    scores=np.array([value(o) for o in options])
    selected=[]
    while len(scores) and len(selected)<slots:
        idx=int(np.argmax(scores))
        if scores[idx]<.022:
            break
        rows,_,reg,paint=options[idx]
        scores[idx]=-np.inf
        if len(selected)+len(rows)>slots:
            continue
        selected.extend(rows)
        canvas[reg]=canvas[reg]*(1-paint[...,3:])+paint
        a,b=reg
        for j,(_,_,(y,x),_) in enumerate(options):
            if np.isfinite(scores[j]) and not (a.stop<=y.start or y.stop<=a.start or b.stop<=x.start or x.stop<=b.start):
                scores[j]=value(options[j])
    return {**model,"splats":[*model["splats"],*selected]}
