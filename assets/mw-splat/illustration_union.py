# SPDX-License-Identifier: MPL-2.0
"""Fit the union of a few native hard shapes to an antialiased component mask."""
import math
import numpy as np
from native_layers import solid_row

def coverage(p, kind, x, y):
    cx,cy,hx,hy,a=p
    c,s=math.cos(a),math.sin(a);xx=x-cx;yy=cy-y
    u,v=c*xx+s*yy,-s*xx+c*yy
    if kind=='ellipse':
        z=np.maximum(1.e-6,np.hypot(u/hx,v/hy))
        distance=(1-z)*z/np.maximum(1.e-8,np.hypot(u/hx**2,v/hy**2))
    elif kind=='rectangle':
        ex,ey=hx-abs(u),hy-abs(v)
        distance=np.minimum(ex,ey)-np.hypot(np.minimum(0,ex),np.minimum(0,ey))+np.maximum(0,-np.minimum(ex,ey))
    else:
        side=(1-v/hy-2*abs(u)/hx)/np.hypot(1/hy,2/hx)
        distance=np.minimum(v+hy,side)
    return np.clip(.5+distance,0.,1.)

def optimize(kinds, initial, target, rect, *, steps=42, weights=None):
    left,top,right,bottom=rect
    yy,xx=np.mgrid[top:bottom,left:right].astype(np.float64)+.5
    x,y=xx.ravel(),yy.ravel();want=target[top:bottom,left:right].ravel()
    w=np.ones_like(want) if weights is None else weights[top:bottom,left:right].ravel()
    pars=np.asarray(initial,np.float64).copy()
    def masks(rows):
        return np.stack([coverage(row,k,x,y) for k,row in zip(kinds,rows)])
    damp=.01
    for _ in range(steps):
        old=masks(pars);remain=1-old
        prefix=np.vstack((np.ones_like(x),np.cumprod(remain[:-1],axis=0)))
        suffix=np.vstack((np.cumprod(remain[:0:-1],axis=0)[::-1],np.ones_like(x)))
        res=want-(1-np.prod(remain,axis=0));error=w@(res**2);jac=[]
        for i,(row,kind) in enumerate(zip(pars,kinds)):
            for j,epsilon in enumerate((.23,.23,.22,.22,.22/max(1.,row[2],row[3]))):
                a=row.copy();b=row.copy();a[j]-=epsilon;b[j]+=epsilon
                a[2:4]=np.maximum(.28,a[2:4])
                jac.append(prefix[i]*suffix[i]*(coverage(b,kind,x,y)-coverage(a,kind,x,y))/(b[j]-a[j]))
        jac=np.stack(jac);gram=(jac*w)@jac.T
        update=np.linalg.solve(gram+np.diag(np.maximum(.05,np.diag(gram))*damp+.0001),jac@(w*res)).reshape(-1,5)
        update[:,:4]=np.clip(update[:,:4],-4.,4.);update[:,4]=np.clip(update[:,4],-.18,.18)
        accepted=False
        for scale in (1.,.45,.18):
            trial=pars+scale*update;trial[:,2:4]=np.maximum(.42,trial[:,2:4])
            e=want-1+np.prod(1-masks(trial),axis=0)
            if w@(e*e)<error-1.e-6:
                pars=trial;damp=max(.0003,damp*.72);accepted=True;break
        if not accepted:
            damp*=3
            if damp>12:break
    return pars


def fitted_union(rows, mask, left, top, dims, steps=30):
    """Optimise real native solids against the measured mask of a paint island."""
    h,w=mask.shape
    if not rows or min(h,w)<2 or np.sum(mask)<1:return rows
    initial=[]
    for row in rows:
        x,y=row["pos"];ex,ey=np.array(row["size"])*np.array(row["scale"])*np.array(dims)*.5
        initial.append([x*dims[0]-left,(1-y)*dims[1]-top,ex,ey,row["rot"]])
    kinds=[r["kind"] for r in rows]
    pars=optimize(kinds,initial,mask,(0,0,w,h),steps=steps)
    result=[]
    for row,(x,y,ex,ey,angle) in zip(rows,pars):
        result.append({**row,**solid_row(row["kind"],x+left,y+top,ex,ey,angle,dims)})
    return result
