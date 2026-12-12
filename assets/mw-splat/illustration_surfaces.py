# SPDX-License-Identifier: MPL-2.0
"""Only retain hard native paint where the corresponding source edge supports it."""
import math
import numpy as np
from PIL import Image,ImageFilter
from illustration_fit import reference,weights
from illustration_focus import focal_weight
from low_count import unpack_row
from native_layers import compose,precise_patch,quantize
from joint_refine import fitted_colors


def material_fields(target):
    rgb=target[...,:3]+.5*(1-target[...,3:])
    gx=np.diff(rgb,axis=1,append=rgb[:,-1:])
    gy=np.diff(rgb,axis=0,append=rgb[-1:])
    edge=np.maximum(np.max(abs(gx),axis=2),np.max(abs(gy),axis=2))
    near=np.asarray(Image.fromarray((np.clip(edge,0,1)*255+.5).astype('uint8')).filter(ImageFilter.MaxFilter(3)),np.float32)/255
    return np.exp(-22*near).astype(np.float32)


def material_cost(target,frame,flat,weight):
    err=frame-target
    rgb=err[...,:3]-.5*err[...,3:]
    value=np.sum(weight*(np.sum(rgb*rgb+.065*abs(rgb),axis=2)+1.9*err[...,3]**2))
    for axis in (0,1):
        for step,bias in ((1,7.),(3,1.2)):
            if target.shape[axis]<=step:continue
            s,t=(np.s_[step:,:],np.s_[:-step,:]) if axis==0 else (np.s_[:,step:],np.s_[:,:-step])
            gap=rgb[s]-rgb[t]
            v=weight[s]
            value+=np.sum(v*(.6+bias*np.minimum(flat[s],flat[t]))*
                          np.sum(gap*gap+.070*abs(gap),axis=2))
    return float(value)


def wash(row,dims,p,fx,fy,grow):
    dims=np.asarray(dims,float);cap=64*dims[1]/900
    raw=cap/np.array([fx,fy])
    extent=np.exp(p[2:4])*grow
    return {**row,"kind":"splat","size":(2*raw/dims).tolist(),"scale":(extent/raw).tolist()}


def material_pass(model,source,pair,side=203):
    target=reference(source,side);h,w=target.shape[:2];dims=(w,h)
    flat=material_fields(target);weight=weights(target)*np.sqrt(focal_weight(target,pair))
    rows=list(model["splats"]);frame=compose(model,*dims)
    prefix=np.broadcast_to(model["background"],(h,w,4)).astype(np.float32).copy()
    patches=[precise_patch(r,dims) for r in rows]
    transit=np.ones((h,w),np.float32)
    tails=[None]*len(rows)
    for i in reversed(range(len(rows))):
        tails[i]=transit.copy()
        if patches[i]:
            a,k=patches[i];transit[a]*=1-k*rows[i]["color"][3]
    changed=0
    for i,row in enumerate(rows):
        old=patches[i]
        if old is None:continue
        p=np.array(unpack_row(row,*dims));ex,ey=np.exp(p[2:4])
        options=[row]
        if not row.get("ink_group") and min(ex,ey)>1.5 and max(ex,ey)>4.:
            if row.get("kind","splat")=="splat":
                fx,fy=np.exp(p[5:7]);options.extend([wash(row,dims,p,min(1,fx*1.8),min(1,fy*1.8),1.10),
                    wash(row,dims,p,max(.075,fx*.62),max(.075,fy*.62),.94)])
            else:
                options.extend(wash(row,dims,p,fx,fy,grow) for fx,fy,grow in
                               [(1.,1.,1.42),(.85,.85,1.22),(.45,.64,1.14),(.17,.62,1.08),(.68,.21,1.08)])
        choices=[precise_patch(o,dims) for o in options]
        boxes=[q[0] for q in choices if q is not None]
        top=max(0,min(a.start for a,b in boxes)-3);bottom=min(h,max(a.stop for a,b in boxes)+3)
        left=max(0,min(b.start for a,b in boxes)-3);right=min(w,max(b.stop for a,b in boxes)+3)
        reg=np.s_[top:bottom,left:right]
        def mask(q):
            kernel=np.zeros((bottom-top,right-left),np.float32)
            if q:
                (yy,xx),v=q;kernel[yy.start-top:yy.stop-top,xx.start-left:xx.stop-left]=v
            return kernel
        c=np.array(row["color"],np.float32);base_mask=mask(old)
        under=prefix[reg];tail=tails[i][reg];t=target[reg];wt=weight[reg]
        before=frame[reg];back=before-(base_mask*tail)[...,None]*(c-c[3]*under)
        best=material_cost(t,before,flat[reg],wt)
        chosen=color=None;best_mask=base_mask;best_frame=before
        for opt,item in zip(options,choices):
            if item is None:continue
            k=mask(item);g=k*tail
            if not np.any(g>.005):continue
            colors=fitted_colors(g,under,t-back,wt,c)
            for ink in ((c,) if row.get("ink_group") else (c,colors[1],colors[-1])):
                if ink[3]<=.5/255:continue
                pix=back+g[...,None]*(ink-ink[3]*under)
                loss=material_cost(t,pix,flat[reg],wt)
                if loss<best-.0002:
                    best,chosen,color,best_mask,best_frame=loss,opt,ink,k,pix
        if chosen is not None:
            rows[i]={**chosen,"color":color.tolist()};changed+=int(chosen is not row)
            frame[reg]=best_frame;c=color
        under+=best_mask[...,None]*(c-c[3]*under)
    return quantize({**model,"splats":rows}),changed


def join_focal_paint(smooth,donor,source,pair,cap,work):
    """Keep large continuous paint from one fit and recompose localized detail from another."""
    from illustration_fit import prune,quantize,refine,visible,exchange
    from illustration_focus import mouth_layers
    target=reference(source,204);h,w=target.shape[:2];dims=(w,h)
    if len(pair)!=2 or cap<40:return smooth
    yy,xx=np.mgrid[:h,:w]+.5
    feature=np.zeros((h,w),np.float32)
    for cx,cy,dx,dy,_ in pair:
        r=((xx/w-cx)/(dx*.84))**2+((yy/h-cy)/(dy*.81))**2
        feature=np.maximum(feature, np.clip(1.85-r,0.,1.))
    _,line=mouth_layers(target,pair)
    if line:
        lo,hi=line
        feature[max(0,int(lo[1]-3)):min(h,round(hi[1]+4)),max(0,int(lo[0]-3)):min(w,round(hi[0]+4))]=1
    def localized(m):
        _,changes=visible(m,dims);fraction=[]
        for change in changes:
            if change is None:fraction.append(0.);continue
            region,delta=change
            value=np.sum(np.abs(delta),axis=2)
            fraction.append(float(np.sum(value*feature[region])/(value.sum()+1.e-7)))
        return np.array(fraction)
    outside=[r for r,q in zip(smooth["splats"],localized(smooth)) if q<.65]
    inside=[r for r,q in zip(donor["splats"],localized(donor)) if q>.61]
    if not inside:return smooth
    m={**smooth,"splats":[*outside,*inside]}
    if len(m["splats"])>cap:m=prune(m,source,cap,192,pair)
    if len(m["splats"])<cap:m=exchange(m,source,pair,cap,work,7183,208,cap-len(m["splats"]))
    return refine(m,source,282,220,work,pair=pair,edge=.46,aa=1.5)


def surface_score(model,source,pair):
    from illustration_fit import assessment
    t=reference(source,246);dims=t.shape[1::-1];fr=compose(model,*dims)
    flat=material_fields(t);weight=weights(t)
    # Explicitly charge hard seams in smooth paint away from the paired focal features.
    loss=material_cost(t,fr,flat,weight)/float(weight.sum())
    outside=1/np.maximum(1,focal_weight(t,pair))
    false_edges=0.
    for axis in (0,1):
        if t.shape[axis]<=1:continue
        a,b=(np.s_[1:,:],np.s_[:-1,:]) if axis==0 else (np.s_[:,1:],np.s_[:,:-1])
        diff=np.max(abs(fr[a]-fr[b]),axis=2)-np.max(abs(t[a]-t[b]),axis=2)
        false_edges+=np.mean(np.maximum(0,diff-.005)*flat[a]*outside[a])
    check=reference(source,412);frame=compose(model,*check.shape[1::-1])
    quiet=material_fields(check)>.68
    sharp=0.
    for axis in (0,1):
        if check.shape[axis]<=1:continue
        a,b=(np.s_[1:,:],np.s_[:-1,:]) if axis==0 else (np.s_[:,1:],np.s_[:,:-1])
        jump=np.max(abs(frame[a][...,:3]-frame[b][...,:3]),axis=2)
        sharp+=float(np.mean((jump>20/255)&quiet[a]&quiet[b]))
    return float(assessment(model,source,pair)+.90*loss+4.2*false_edges+38.*sharp)
