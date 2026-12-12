# SPDX-License-Identifier: MPL-2.0
"""Fit visible iris, sclera, and their occluding lids against the same underpaint."""
import math

import numpy as np
from PIL import Image, ImageFilter

from illustration_contours import contour_bank
from illustration_detail import painted
from illustration_fit import compose, reference, refine, remove_costs, search_row, visible, weights
from illustration_parts import local_row, on_underpaint
from illustration_regions import full_row
from illustration_seams import edge_context, paint_cost
from illustration_surfaces import material_cost, material_fields
from native_layers import quantize
from illustration_union import fitted_union
from low_count import shape_row


def moments(mask, color):
    ys,xs=np.nonzero(mask);points=np.column_stack((xs+.5,ys+.5))
    mid=points.mean(0);d=points-mid
    values,basis=np.linalg.eigh(d.T@d/len(d));axis=basis[:,1]
    width,height=np.sqrt(values[::-1])*2
    theta=-math.atan2(axis[1],axis[0])
    return painted("ellipse",mid,max(.65,width),max(.65,height),theta,mask.shape[::-1],color)


def warm_iris(area, cx, cy, bw, bh):
    """Recover the coloured iris disk independently from glare and pupil."""
    from flat_seed import components
    h,w=area.shape[:2];dims=(w,h)
    yy,xx=np.mgrid[:h,:w]+.5
    r,g,b=area.transpose(2,0,1)
    lum=area@np.array([.27,.54,.19])
    scope=((xx-cx)/(bw*.63))**2+((yy-cy)/(bh*.67))**2<1.
    amber=(r-b>.17)&(g-b>.095)&(r>.46)&scope
    found=list(components(amber,max(12,round(bw*bh*.065))))
    if not found:
        return [],None,None
    gy,gx=max(found,key=lambda it:len(it[0]))
    left,right=np.quantile(gx+.5,[.008,.992])
    top,bottom=np.quantile(gy+.5,[.02,.985])
    span=right-left
    if span<bw*.39 or bottom-top<bh*.22:
        return [],None,None
    mid=(left+right)*.5
    halo=(abs(xx-mid)<span*.67)&(yy>top-bh*.42)&(yy<bottom+1.7)
    blue=halo&(b>r*1.015)&(lum<.63)&(b>.095)&(yy<top+bh*.41)
    if blue.sum()<.07*len(gx):
        return [],None,None
    yy_b,xx_b=np.nonzero(blue)
    low,high=np.quantile(np.r_[xx_b,gx]+.5,[.013,.987])
    y0=float(np.quantile(yy_b+.5,.065)); y1=float(bottom)
    body=amber|blue
    for j in range(max(0,round(y0)),min(h,round(y1)+1)):
        row=np.flatnonzero(body[j] & (xx[j]>low-2) & (xx[j]<high+2))
        if len(row)>3:
            body[j,row[0]:row[-1]+1]=True
    body&=(xx>=low-2)&(xx<=high+2)&(yy<=y1+1.1)&(yy>=y0-.9)
    navy=np.quantile(area[blue],.33,axis=0)
    base=painted("ellipse",((high+low)*.5,(y0+y1)*.5),(high-low)*.53,(y1-y0)*.54,0.,dims,navy)
    shape=body.astype(np.float32)
    base=fitted_union([base],shape,0,0,dims,steps=47)[0]
    gold=np.zeros((h,w),bool);gold[gy,gx]=True
    # Preserve the small central pupil in the silhouette used to fit the gold.
    for j in np.unique(gy):
        col=gx[gy==j]
        if len(col)>3:gold[j,col.min():col.max()+1]=True
    colors=area[gy,gx]
    amber_ink=np.quantile(colors,.48,axis=0)
    fill=fitted_union([moments(gold,amber_ink)],gold.astype(np.float32),0,0,dims,steps=45)[0]
    layers=[base,fill]
    # Use a radial wash to represent the diffuse light within the iris.
    light=gold&(lum>np.quantile(lum[gy,gx],.62))&(yy>top+.37*(bottom-top))
    if light.sum()>9:
        patch=moments(light,np.quantile(area[light],.75,axis=0))
        x,y=patch["pos"];wx,hy=np.asarray(patch["size"])*np.array(dims)/2
        grad=shape_row((x*w,(1-y)*h,wx*1.22,hy*1.24,patch["rot"],1.),dims)
        layers.append({**grad,"color":patch["color"]})
    offset=max(2,round(span*.31))
    pad=np.pad(lum,((0,0),(offset,offset)),mode='edge')
    neighbour=np.minimum(pad[:,:w],pad[:,2*offset:])
    dark=(neighbour-lum>.085)&(abs(xx-mid)<.30*span)&(yy>top-.12*bh)&(yy<top+.72*(bottom-top))
    choices=[(a,b) for a,b in components(dark,5) if np.ptp(a)>=np.ptp(b)*.9]
    pupil=None
    if choices:
        py,px=max(choices,key=lambda q:len(q[0]))
        pupil=np.zeros((h,w),bool);pupil[py,px]=True
        dark_row=moments(pupil,np.quantile(area[py,px],.31,axis=0))
        layers.append({**dark_row,"feature":"measured pupil"})
        core=pupil&(lum>np.quantile(lum[py,px],.57))&(yy>=np.quantile(py+.5,.45))
        if core.sum()>=5:
            layers.append({**moments(core,np.quantile(area[core],.66,axis=0)),"feature":"measured pupil"})
    bright=(np.min(area,axis=2)>.78)&(np.ptp(area,axis=2)<.18)&body
    for ay,ax in sorted(components(bright,4),key=lambda z:-len(z[0]))[:4]:
        if len(ax)>.07*len(gx) or np.mean(ay)>top+.63*(bottom-top):
            continue
        mask=np.zeros((h,w),bool);mask[ay,ax]=True
        layers.append(moments(mask,np.quantile(area[ay,ax],.73,axis=0)))
    return layers,body,pupil


def track_lid(rgb, eye, rect, dims):
    """Follow the observed dark-to-light transition, with an arc as a loose prior."""
    l,t,_,_=rect
    h,w=rgb.shape[:2]
    cx,cy,bw,bh,_=eye
    cx,cy,bw,bh=cx*dims[0]-l,cy*dims[1]-t,bw*dims[0],bh*dims[1]
    lum=rgb@np.array([.27,.54,.19])
    scale=max(2,round(bh*.12))
    up=np.pad(lum,((scale,scale),(0,0)),mode="edge")
    contrast=up[2*scale:2*scale+h]-up[:h]
    center=np.arange(h)+.5
    a=max(1,round(cx-bw*.94));b=min(w-1,round(cx+bw*.98))
    if b-a<8:
        return None
    path=[];sides=[]
    for x in range(a,b):
        lateral=(x+.5-cx)/bw
        expected=cy-bh*(.64-.32*min(1,abs(lateral))**1.8)
        score=1.52*np.maximum(0,contrast[:,x]) + .79*np.clip(.50-lum[:,x],0,.50)
        score-=.76*((center-expected)/bh)**2
        score[(center<cy-bh*.98)|(center>cy-bh*.03)]=-100
        if not path:
            previous=score;path.append(previous);continue
        shift=np.stack((np.r_[-100.,previous[:-1]]-.035,previous,
                        np.r_[previous[1:],-100.]-.035))
        selected=shift.argmax(0);sides.append(selected-1)
        previous=score+shift.max(0);path.append(previous)
    y=[int(previous.argmax())]
    for step in reversed(sides):y.append(y[-1]+int(step[y[-1]]))
    points=np.column_stack((np.arange(a,b)+.5,np.asarray(y[::-1])+.5))
    yp=points[:,1].astype(int);xp=points[:,0].astype(int)
    signal=np.maximum(contrast[yp,xp],.42-lum[yp,xp])
    keep=np.flatnonzero(signal>.10)
    if len(keep)<.45*len(points):
        return None
    return points[keep[0]:keep[-1]+1]


def eye_seeds(target, eye, rect, dims):
    """Read measured sclera and lash material for layered search initialisation."""
    from illustration_focus import eye_layers
    from flat_seed import components
    l,t,r,b=rect
    area=target[t:b,l:r,:3];h,w=area.shape[:2]
    cx,cy,rx,ry,_=eye
    cx,cy,rx,ry=cx*dims[0]-l,cy*dims[1]-t,rx*dims[0],ry*dims[1]
    rows=[]
    y,x=np.mgrid[:h,:w]+.5
    red,green,blue=area.transpose(2,0,1)
    warm,body,pupil=warm_iris(area,cx,cy,rx,ry)
    sclera=(green>.70)&(blue>.72)&(blue>red-.103)&(abs(blue-green)<.102)&(abs(x-cx)>.32*rx)
    sclera&=((x-cx)/(rx*.99))**2+((y-cy)/(ry*.61))**2<1.
    for ys,xs in sorted(components(sclera,7),key=lambda z:-len(z[0]))[:3]:
        ink=np.median(area[ys,xs],axis=0)
        mask=np.zeros((h,w),bool);mask[ys,xs]=True
        rows.append(moments(mask,ink))
    if body is not None:
        touch=np.asarray(Image.fromarray(np.uint8(body)*255).filter(ImageFilter.MaxFilter(11)),bool)
        white=np.zeros((h,w),bool)
        for ys,xs in components(sclera,8):
            if np.count_nonzero(touch[ys,xs])>=3:
                white[ys,xs]=True
        aperture=white|body
        if white.sum()>=12 and aperture.sum()>25:
            color=np.quantile(area[white],.46,axis=0)
            base=moments(aperture,color)
            rows=fitted_union([base],aperture.astype(np.float32),0,0,(w,h),36)
    iris=[local_row(row,rect,dims) for row in eye_layers(target,eye) if not row.get("ink_group")]
    track=track_lid(area,eye,rect,dims)
    lashes=[]
    if track is not None:
        # Each short piece follows the tangent of a single source curve.
        # Share the darkest paint at the joins and fade towards the endpoints.
        n=len(track)
        for a,b in ((0,n//3),(n//3-1,2*n//3),(2*n//3-1,n-1)):
            start,end=track[[a,b]]
            path=track[a:b+1]
            xy=path.astype(int)
            color=np.quantile(area[xy[:,1],xy[:,0]],.29,axis=0)
            delta=end-start
            length=np.linalg.norm(delta)
            if length>=2 and np.mean(color)<.41:
                row=painted("ellipse",(start+end)*.5,length*.58,max(1.2,ry*.061),
                            -math.atan2(delta[1],delta[0]),(w,h),color)
                lashes.append(row)
    return rows,iris,lashes,track,warm,body,pupil


def eye_cost(want, drawn, flat, context, weight, rim):
    rgb=want[...,:3]
    value=material_cost(want,drawn,flat,weight)
    value+=.80*paint_cost(rgb,drawn[...,:3],context,weight)
    value+=float(np.sum(rim[...,None]*abs(rgb-drawn[...,:3])**1.35))*2.7
    return value


def protected_prune(model, source, cap, pair, untouched, keep_last):
    """Recycle low-impact rows without paying for one eye with pixels from the other."""
    pruned=reference(source,260);hh,ww=pruned.shape[:2]
    yy,xx=np.mgrid[:hh,:ww]+.5
    protect=np.zeros((hh,ww),bool)
    from illustration_focus import focal_weight
    importance=weights(pruned)*focal_weight(pruned,pair)
    for j,(x,y,dx,dy,_) in enumerate(pair):
        if j==untouched:
            core=((xx/ww-x)/(dx*1.04))**2+((yy/hh-y)/(dy*.82))**2
            protect=core<1.
            importance+=18*np.exp(-1.3*core)
    rows=model["splats"].copy()
    trial={**model,"splats":rows}
    while len(rows)>cap:
        frame,changes=visible(trial,(ww,hh))
        costs=remove_costs(pruned,importance,frame,changes)
        available=[]
        for i,row in enumerate(rows[:-keep_last]):
            if row.get("feature") or row.get("ink_group") or row.get("region_fit") in ("eye aperture","skin wash"):
                continue
            change=changes[i]
            if change:
                reg,delta=change
                ink=np.sum(abs(delta[...,:3])*protect[reg][...,None])
                if ink>.16:
                    continue
            available.append(i)
        if not available:
            break
        del rows[min(available,key=costs.__getitem__)]
    return trial


def fit_apertures(model,source,pair,cap,work):
    if cap<90 or len(pair)!=2 or source.getchannel("A").getextrema()!=(255,255):
        return model,[]
    target=reference(source,620);h,w=target.shape[:2];dims=(w,h)
    notes=[]
    for idx,eye in enumerate(pair):
        cx,cy,bw,bh,_=eye
        l=max(0,round(w*(cx-1.15*bw)));r=min(w,round(w*(cx+1.15*bw)))
        t=max(0,round(h*(cy-1.10*bh)));b=min(h,round(h*(cy+.83*bh)))
        rect=(l,t,r,b);reg=np.s_[t:b,l:r];area=target[reg];hh,ww=area.shape[:2]
        if min(hh,ww)<16:
            continue
        white,iris,lash,track,warm,body,pupil=eye_seeds(target,eye,rect,dims)
        if len(iris)<3 or track is None:
            continue
        y,x=np.mgrid[t:b,l:r]+.5
        center=np.exp(-1.37*(((x-cx*w)/(bw*w*.91))**2+((y-cy*h)/(bh*h*.85))**2))
        ridge=np.zeros((hh,ww),dtype=np.uint8);pts=track.astype(int)
        ridge[pts[:,1],pts[:,0]]=255
        spread=np.asarray(Image.fromarray(ridge).filter(ImageFilter.MaxFilter(7)),np.float32)/255
        context=edge_context(area[...,:3]);flat=material_fields(area)
        priority=weights(area)*(.38+4.3*center+1.4*spread)
        folder=work/f"eye-aperture-{idx}";folder.mkdir(exist_ok=True)
        im=Image.fromarray(np.rint(np.clip(area,0,1)*255).astype('uint8'))
        bank=contour_bank(im,max(im.size),folder)
        original,changes=visible(model,dims)
        rows=model["splats"];ranks=[]
        for j,change in enumerate(changes):
            if change is None or rows[j].get("feature") or rows[j].get("ink_group") or rows[j].get("region_fit") in ("skin wash","eye aperture"):
                continue
            (ys,xs),delta=change
            ya,yb=max(t,ys.start),min(b,ys.stop);xa,xb=max(l,xs.start),min(r,xs.stop)
            if ya>=yb or xa>=xb:continue
            local=abs(delta[ya-ys.start:yb-ys.start,xa-xs.start:xb-xs.start,:3]).sum(2)
            total=abs(delta[...,:3]).sum()
            central=float(np.sum(local*center[ya-t:yb-t,xa-l:xb-l]))
            ratio=local.sum()/max(1.e-7,total)
            if ratio>.85 and central>.29:
                ranks.append((central*ratio,j))
        owned={j for _,j in sorted(ranks,reverse=True)[:max(8,min(26,round(.113*cap)))]}
        slots=len(owned)+min(4,max(0,round(cap*.026)))
        if slots<9:
            continue
        base={**model,"splats":[row for j,row in enumerate(rows) if j not in owned]}
        under=compose(base,w,h)[reg]
        previous=eye_cost(area,original[reg],flat,context,priority,spread)
        baseline_mae=float(np.mean(abs(target[...,:3]-original[...,:3])))
        best=None
        if pupil is not None:
            ring=np.asarray(Image.fromarray(np.uint8(pupil)*255).filter(ImageFilter.MaxFilter(11)),bool)&~pupil
            lum_vector=np.array([.27,.54,.19])
            source_light=area[...,:3]@lum_vector
            desired_contrast=float(np.mean(source_light[ring])-np.mean(source_light[pupil]))
            original_light=original[reg][...,:3]@lum_vector
            old_contrast=float(np.mean(original_light[ring])-np.mean(original_light[pupil]))
            around=np.asarray(Image.fromarray(np.uint8(pupil)*255).filter(ImageFilter.MaxFilter(9))
                              .filter(ImageFilter.GaussianBlur(2.5)),np.float32)/255
            priority*=1+3.7*around
            previous=eye_cost(area,original[reg],flat,context,priority,spread)
        def pupil_score(frame):
            if pupil is None:return 0.
            lum=frame[reg][...,:3]@lum_vector
            contrast=float(np.mean(lum[ring])-np.mean(lum[pupil]))
            return contrast
        def pupil_shape_cost(frame):
            if pupil is None:
                return 0.
            lum=frame[reg][...,:3]@lum_vector
            x_span=np.ptp(np.nonzero(pupil)[1])+1
            offset=max(2,round(x_span*.92))
            def dark_profile(field):
                data=np.pad(field,((0,0),(offset,offset)),mode="edge")
                return np.maximum(0,np.minimum(data[:,:ww],data[:,2*offset:])-field)
            source=dark_profile(source_light)
            rendered=dark_profile(lum)
            focus=ring|pupil
            return float(np.mean(abs(source[focus]-rendered[focus])))
        if body is not None:
            iris_edge=np.asarray(Image.fromarray(np.uint8(body)*255).filter(ImageFilter.MaxFilter(7)),bool)
            light_r,light_g,light_b=area[...,:3].transpose(2,0,1)
            quiet_surround=(~iris_edge)&(light_g-light_b<.072)&(light_r>.65)
        def pigment_spill(frame):
            if body is None or not quiet_surround.any():
                return 0.
            red,green,blue=frame[reg][...,:3].transpose(2,0,1)
            amber=np.maximum(0,np.minimum(red-blue-.12,green-blue-.067))
            return float(np.mean(amber[quiet_surround]))
        old_spill=pigment_spill(original)
        variants=[([],False,14),([*white,*iris],False,14),([],False,2)]
        if warm:
            variants.extend((([*white[:2],*warm,*lash],True,6),([*white[:2],*warm],True,2)))
        for variant,(initial,keep_iris,shapes) in enumerate(variants):
            local=list(initial[:slots-2 if keep_iris else slots-3])
            fixed=set(range(len(local))) if keep_iris else set()
            for shot in range(len(local),slots):
                painted_frame,trans=on_underpaint(local,under)
                goal=area-painted_frame
                top=search_row(painted_frame,goal,np.ones_like(priority),priority,folder,3589+shot*233+variant*287,3200,bank,contained=True,allowed=shapes)
                underneath=None
                if local and shot%3==1:
                    underneath=search_row(under,goal,trans,priority,folder,8191+shot*131+variant*357,1700,bank,contained=True,allowed=shapes)
                if top is None and underneath is None:break
                if underneath and (top is None or underneath[0]>top[0]):
                    local.insert(0,underneath[1])
                    fixed={i+1 for i in fixed}
                else:local.append(top[1])
            blank={"background":[0.,0.,0.,0.],"aspect_ratio":ww/hh,"splats":local}
            tuned=refine(blank,im,max(im.size),415,folder,underpaint=under,priority=priority,edge=.66,aa=1.55,fixed_shapes=fixed)
            for program in (local,tuned["splats"]):
                inserted=[{**full_row(row,rect,dims),"region_fit":"eye aperture"} for row in program]
                entry=quantize({**model,"splats":[*base["splats"],*inserted]})
                entry=protected_prune(entry,source,cap,pair,1-idx,keep_last=len(inserted))
                if len(entry["splats"])!=len(rows):continue
                frame=compose(entry,w,h)
                if pupil is not None and desired_contrast>.03 and pupil_score(frame)<max(.57*desired_contrast,.66*old_contrast):
                    continue
                cost=eye_cost(area,frame[reg],flat,context,priority,spread)
                full_delta=float(np.mean(abs(target[...,:3]-frame[...,:3])))-baseline_mae
                moved=abs(frame[...,:3]-original[...,:3])
                outside=(moved.sum()-moved[reg].sum())/(h*w*3)
                spill=pigment_spill(frame)
                if cost<previous*(.98 if not keep_iris else 1.07) and full_delta<.00115 and outside<.0019 and spill<old_spill+.009:
                    score=cost/previous+55*full_delta+28*outside+5.8*pupil_shape_cost(frame)+22*spill-(.13 if keep_iris else 0.)
                    if best is None or score<best[0]:
                        best=score,entry,len(inserted),cost/previous,keep_iris
        if body is not None and pupil is not None:
            # Keep the face and the existing rim. Exchange only the paint
            # whose visible contribution belongs to the iris.
            iris_scope=np.asarray(Image.fromarray(np.uint8(body)*255).filter(ImageFilter.MaxFilter(11)),bool)
            focused=[]
            for _,j in ranks:
                (ys,xs),delta=changes[j]
                ya,yb=max(t,ys.start),min(b,ys.stop);xa,xb=max(l,xs.start),min(r,xs.stop)
                impact=abs(delta[ya-ys.start:yb-ys.start,xa-xs.start:xb-xs.start,:3]).sum(2)
                in_iris=float(np.sum(impact*iris_scope[ya-t:yb-t,xa-l:xb-l]))
                if in_iris>.58*abs(delta[...,:3]).sum():focused.append((in_iris,j))
            focused=sorted(focused,reverse=True)
            for offset in (0,2):
                use=min(len(focused),len(warm)+offset)
                if use<len(warm)-1:
                    continue
                keep=[row for i,row in enumerate(rows) if i not in {q[1] for q in focused[:use]}]
                hold={**model,"splats":keep};lower=compose(hold,w,h)[reg]
                program=list(warm[:use])
                core_importance=priority*(.35+2.2*iris_scope)
                for q in range(use-len(program)):
                    fill,_=on_underpaint(program,lower)
                    insert=search_row(fill,area-fill,np.ones_like(priority),core_importance,folder,7117+q*1037,1500,bank,contained=True,allowed=2)
                    if insert:program.insert(0,insert[1])
                local={"background":[0.,0.,0.,0.],"aspect_ratio":ww/hh,"splats":program}
                tuned=refine(local,im,max(im.size),335,folder,underpaint=lower,priority=core_importance,
                             edge=.62,aa=1.50,fixed_shapes=range(len(program)))
                entry=quantize({**model,"splats":[*keep,*[{**full_row(row,rect,dims),"region_fit":"eye aperture"} for row in tuned["splats"]]]})
                if len(entry["splats"])!=len(rows):continue
                frame=compose(entry,w,h)
                cost=eye_cost(area,frame[reg],flat,context,priority,spread)
                eye_mae=np.mean(abs(frame[reg][...,:3]-area[...,:3]))
                base_mae=np.mean(abs(original[reg][...,:3]-area[...,:3]))
                if pupil_score(frame)<max(.65*desired_contrast,.70*old_contrast) or eye_mae>base_mae*1.02:
                    continue
                spill=pigment_spill(frame)
                score=cost/previous-.14+5.8*pupil_shape_cost(frame)+22*spill
                if cost<previous*1.075 and spill<old_spill+.009 and (best is None or score<best[0]):
                    best=score,entry,len(program),cost/previous,True
        notes.append({"eye":idx,"bounds":[l/w,t/h,r/w,b/h],"retained":best is not None,
                      "lid_nodes":len(track),"retired_local_rows":len(owned)})
        if best:
            model=best[1]
            notes[-1].update(controls=best[2],local_cost_ratio=round(best[3],4),
                             measured_iris=best[4])
    from illustration_eye_materials import refit_measured_eyes
    return refit_measured_eyes(model,source,pair,notes)
