# SPDX-License-Identifier: MPL-2.0
"""Recover the visible paint at a skin/hair junction, including its occluding side."""
import math
import numpy as np
from PIL import Image,ImageFilter

from flat_seed import components
from illustration_detail import painted
from illustration_fit import reference,weights,visible,remove_costs
from illustration_union import fitted_union
from illustration_surfaces import material_cost,material_fields
from native_layers import compose,quantize,precise_patch


def ear_regions(target,pair):
    if len(pair)!=2:return []
    h,w=target.shape[:2];dims=np.array([w,h])
    eyes=[np.array(p[:2])*dims for p in pair]
    vec=eyes[1]-eyes[0];span=np.linalg.norm(vec);u=vec/span;v=np.array([-u[1],u[0]])
    middle=.5*(eyes[0]+eyes[1])+.32*span*v
    cx,cy=(middle+.5).astype(int);radius=max(2,round(span*.12))
    skin=np.median(target[max(0,cy-radius):min(h,cy+radius+1),max(0,cx-radius):min(w,cx+radius+1),:3],axis=(0,1))
    if not np.all(np.isfinite(skin)) or skin.mean()<.61:return []
    regions=[]
    for j,origin in enumerate(eyes):
        outward=u*(2*j-1)
        center=origin+.32*span*outward+.34*span*v
        lx,ty=np.maximum(0,np.floor(center-.30*span).astype(int))
        rx,by=np.minimum(dims,np.ceil(center+.30*span).astype(int))
        if rx-lx<7 or by-ty<7:continue
        gy,gx=np.mgrid[ty:by,lx:rx]+.5;offset=np.stack((gx-origin[0],gy-origin[1]),axis=-1)
        across=offset@outward/span;down=offset@v/span
        patch=target[ty:by,lx:rx];r,g,b=patch[...,:3].transpose(2,0,1)
        # A visible ear is warmer and darker than the contiguous face plane.
        # Hair has a lower red channel or a much narrower red-green contrast.
        warm=(r-g>.117)&(r-b>.103)&(abs(g-b)<.118)
        midtone=(r>max(.50,skin[0]-.48))&(r<skin[0]-.06)&(g<skin[1]-.12)
        feasible=(across>.10)&(across<.63)&(down>.085)&(down<.69)
        mask=warm&midtone&feasible&(patch[...,3]>.995)
        width=2*max(1,round(span*.015))+1
        seed=Image.fromarray(mask.astype('uint8')).filter(ImageFilter.MinFilter(width))
        mask&=np.asarray(seed.filter(ImageFilter.MaxFilter(width)),bool)
        best=None
        for yy,xx in components(mask,max(9,round(span*span*.0012))):
            n=len(xx)
            if n>.084*span*span:continue
            width=np.ptp(xx)+1;height=np.ptp(yy)+1
            if min(width,height)<.027*span or max(width,height)>.45*span:continue
            if n/(width*height)<.21:continue
            # Real ears touch both surrounding hair and skin. A cheek blush is
            # surrounded by skin, even when its pigment resembles the ear.
            sub=np.zeros(mask.shape,bool);sub[yy,xx]=True
            grown=np.asarray(Image.fromarray(sub.astype(np.uint8)).filter(ImageFilter.MaxFilter(2*max(2,round(span*.035))+1)),bool)
            ring=grown&~sub
            dark=np.mean(r[ring]<skin[0]-.47);bright=np.mean((r[ring]>skin[0]-.135)&(g[ring]>skin[1]-.15))
            if dark<.075 or bright<.045:continue
            score=n*min(1,dark/.25)*min(1,bright/.22)
            if best is None or score>best[0]:best=score,sub
        if best:
            sub=best[1];yy,xx=np.nonzero(sub);pad=max(3,round(span*.094))
            x0,x1=max(0,lx+xx.min()-pad),min(w,lx+xx.max()+pad+1)
            y0,y1=max(0,ty+yy.min()-pad),min(h,ty+yy.max()+pad+1)
            mask0=np.zeros((y1-y0,x1-x0),bool)
            mask0[yy+ty-y0,xx+lx-x0]=True
            regions.append((j,(x0,y0,x1,y1),mask0))
    return regions


def pieces(mask,rect,target,n,wedge=False):
    yy,xx=np.nonzero(mask)
    if len(yy)<5:return []
    l,t,r,b=rect;h,w=target.shape[:2];dims=(w,h)
    xy=np.column_stack((xx+.5,yy+.5));offset=xy-xy.mean(0)
    _,vec=np.linalg.eigh(offset.T@offset);major=vec[:,1];proj=offset@major
    labels=np.array_split(np.argsort(proj),min(n,len(xy)//3))
    rows=[]
    for ix in labels:
        pts=xy[ix];mid=pts.mean(0);d=pts-mid
        eig,basis=np.linalg.eigh(d.T@d/len(d))
        direction=basis[:,1]
        color=np.median(target[t+yy[ix],l+xx[ix],:3],axis=0)
        length=max(.65,2.20*np.sqrt(max(.08,eig[1])));width=max(.60,2.18*np.sqrt(max(.08,eig[0])))
        if wedge and n>1 and mid[1]<xy[:,1].mean():
            tip=direction if direction[1]<0 else -direction
            rows.append(painted("triangle",mid+[l,t],width*1.28,length*1.40,
                                math.atan2(-tip[0],-tip[1]),dims,color))
        else:
            rows.append(painted("ellipse",mid+[l,t],length,width,-math.atan2(direction[1],direction[0]),dims,color))
    rows=fitted_union(rows,mask.astype(float),l,t,dims,steps=38)
    return rows


def face_overlap(mask,rect,target,side):
    l,t,r,b=rect;h,w=target.shape[:2]
    ys,xs=np.nonzero(mask);dir_face=1 if side==0 else -1
    points=[];paints=[];inks=[]
    for y in np.unique(ys):
        x=xs[ys==y];edge=x.max()+1 if dir_face==1 else x.min()
        x0=int(np.clip(l+edge+dir_face*2,0,w-1))
        face=target[t+y,x0,:3]
        if face[0]<.855 or face[1]<.69 or face.mean()<.75:continue
        points.append((l+edge,t+y+.5));paints.append(face)
        inks.append(target[t+y,int(np.clip(l+edge,0,w-1)),:3])
    layers=[]
    if len(points)>=7:
        pts=np.array(points,float);height=np.ptp(pts[:,1])
        if height>4:
            k,c=np.polyfit(pts[:,1],pts[:,0],1)
            good=abs(pts[:,0]-k*pts[:,1]-c)<max(1.7,height*.065)
            if good.sum()>=5:
                keep=pts[good];k,c=np.polyfit(keep[:,1],keep[:,0],1)
                ya,yb=keep[:,1].min()-.55,keep[:,1].max()+.85
                a=np.array([k*ya+c,ya]);bxy=np.array([k*yb+c,yb]);unit=(bxy-a)/np.linalg.norm(bxy-a)
                normal=np.array([unit[1],-unit[0]])*dir_face
                mid=(a+bxy)*.5;length=np.linalg.norm(bxy-a);depth=np.clip(.25*length,2.,10.)
                face=np.median(np.asarray(paints)[good],axis=0);ink=np.quantile(np.asarray(inks)[good],.28,axis=0)
                angle=-math.atan2(unit[1],unit[0])
                if np.mean(face-ink)>.075:
                    layers.append(painted("ellipse",mid-.12*normal,length*.55,.70,angle,(w,h),ink))
                layers.append(painted("rectangle",mid+normal*(depth*.5+.30),length*.51,depth*.50,angle,(w,h),face))
    return layers


def repair_ears(model,source,pair,cap):
    if not pair or cap<32:return model,[]
    target=reference(source,462);h,w=target.shape[:2];dims=(w,h)
    regions=ear_regions(target,pair)
    if len(regions)!=2:return model,[]
    wt=weights(target);flat=material_fields(target);report=[]
    # Trying the stamp before deletion exposes the redundant old oval. Deleting
    # first can keep its overhanging corners and waste a control elsewhere.
    for j,rect,mask in regions:
        l,t,r,b=rect;roi=np.s_[t:b,l:r];under=compose(model,*dims)
        actual=target[roi];old=under[roi]
        color=np.median(actual[mask,:3],axis=0)
        nearest=((old[...,:3]-color)**2).sum(axis=2)<.13
        fringe=(~mask)&nearest&((old[...,:3]-actual[...,:3]).mean(axis=2)>.060)
        grown=np.asarray(Image.fromarray(mask.astype('uint8')).filter(ImageFilter.MaxFilter(15)),bool)
        fringe=fringe&grown
        pale=grown&~mask&(actual[...,0]>.85)&(actual[...,1]>.69)&((actual[...,:3]-old[...,:3]).mean(axis=2)>.085)
        # Only evict an old primitive local to this junction and close to
        # the observed pigment. The rest of a shared cheek or hair layer stays available.
        _,effect=visible(model,dims);culprit=None;most=0.
        for ix,(row,change) in enumerate(zip(model["splats"],effect)):
            if change is None:continue
            (ys,xs),delta=change
            yy,bb=max(ys.start,t),min(ys.stop,b);xx,rr=max(xs.start,l),min(xs.stop,r)
            if yy>=bb or xx>=rr:continue
            ink=np.array(row["color"][:3])/max(.001,row["color"][3])
            if np.linalg.norm(ink-color)>.38:continue
            part=np.abs(delta[yy-ys.start:bb-ys.start,xx-xs.start:rr-xs.start,:3]).sum()
            fraction=part/(np.abs(delta[...,:3]).sum()+1.e-8)
            if fraction>.74 and part>most:most=part;culprit=ix
        def material_overlap(img):
            rgb=img[...,:3];red,green,blue=rgb.transpose(2,0,1)
            selected=(red-green>.117)&(red-blue>.101)&(red>.50)&(red<.94)&(green<.81)&(abs(green-blue)<.12)&grown
            return float(np.sum(selected&mask)/max(1,np.sum(selected|mask)))
        old_overlap=material_overlap(old)
        best=None
        for n in (2,3,4):
            ear=pieces(mask,rect,target,min(3,n),wedge=n>=3)
            if not ear:continue
            if n>=3:
                from low_count import shape_row
                body=np.quantile(actual[mask,:3],.68,axis=0)
                for row in ear:row["color"]=[*body,1.]
                yy,xx=np.nonzero(mask);tone=actual[yy,xx,:3].mean(axis=1)
                dark=tone<np.quantile(tone,.38)
                pts=np.column_stack((xx[dark]+l+.5,yy[dark]+t+.5))
                if len(pts)>3:
                    mid=pts.mean(0);eig,vec=np.linalg.eigh((pts-mid).T@(pts-mid)/len(pts));axis=vec[:,1]
                    wash=shape_row((*mid,max(1.,2.48*np.sqrt(eig[1])),max(1.,2.45*np.sqrt(max(0.,eig[0]))),
                                    -math.atan2(axis[1],axis[0]),.94),dims)
                    ear.append({**wash,"color":[*np.quantile(actual[yy[dark],xx[dark],:3],.18,axis=0),1.]})
            hair=[]
            if n>=3:
                for yy,xx in sorted(components(fringe,6),key=lambda it:-len(it[0]))[:2]:
                    if len(xx)<max(7,mask.sum()*.045):continue
                    sub=np.zeros_like(mask);sub[yy,xx]=True
                    hair.extend(pieces(sub,rect,target,1))
                for yy,xx in sorted(components(pale,6),key=lambda it:-len(it[0]))[:1]:
                    sub=np.zeros_like(mask);sub[yy,xx]=True
                    hair.extend(pieces(sub,rect,target,1))
            if n>=4:hair.extend(face_overlap(mask,rect,target,j))
            old_rows=[row for ix,row in enumerate(model["splats"]) if ix!=culprit]
            proposal=quantize({**model,"splats":[*old_rows,*ear,*hair]})
            # Evaluate deletions at an intermediate resolution including the
            # whole drawing and the local overlap between the face and hair.
            small=reference(source,204);hh,ww=small.shape[:2]
            local=np.zeros((hh,ww),np.float32)
            local[max(0,round(t*hh/h)):min(hh,round(b*hh/h)),max(0,round(l*ww/w)):min(ww,round(r*ww/w))]=1
            priority=weights(small)*(1+9*local)
            rows=proposal["splats"].copy()
            for _ in range(max(0,len(rows)-cap)):
                f,change=visible({**proposal,"splats":rows},(ww,hh))
                costs=remove_costs(small,priority,f,change);del rows[int(np.argmin(costs[:len(rows)-len(ear)-len(hair)]))]
            proposal={**proposal,"splats":rows}
            frame=compose(proposal,*dims)
            loc=material_cost(actual,frame[roi],flat[roi],wt[roi])
            original=material_cost(actual,old,flat[roi],wt[roi])
            global_delta=np.mean(abs(target[...,:3]-frame[...,:3]))-np.mean(abs(target[...,:3]-under[...,:3]))
            overlap=material_overlap(frame[roi])
            if (loc<original*.975 or (overlap>old_overlap+.052 and loc<original*1.16)) and global_delta<=max(.0012,(original-loc)/(h*w)):
                key=loc/max(.0001,original)-.90*overlap+105*global_delta
                if best is None or key<best[0]:best=key,proposal,original,loc,len(ear)+len(hair),overlap
        if best is not None:
            model=best[1];report.append({"side":j,"source_box":list(map(int,rect)),"analysis_size":list(dims),
                 "controls":best[4],"local_cost_ratio":round(float(best[3]/best[2]),4),
                 "paint_iou_before":round(old_overlap,4),"paint_iou_after":round(best[5],4)})
    return model,report


def polish_junctions(model,source,pair,cap,work):
    from illustration_contours import contour_bank
    from illustration_detail import thin_ridges
    from illustration_fit import prune,refine,search_row
    from illustration_regions import full_row
    from low_count import unpack_row,pack_rows
    if not pair or cap<38:return model,[]
    target=reference(source,608);h,w=target.shape[:2];dims=(w,h)
    regions=ear_regions(target,pair)
    if len(regions)!=2:return model,[]
    notes=[]
    for side,(l,t,r,b),ink_mask in regions:
        # Include upper hair strands and inner cheek as context. The source
        # pigment itself receives extra weight, regardless of its side or scale.
        margin=max(5,round((b-t)*.14))
        x0=max(0,l-(margin*2 if side==1 else margin));x1=min(w,r+(margin*2 if side==0 else margin))
        y0=max(0,t-margin*2);y1=min(h,b+margin)
        box=x0,y0,x1,y1;reg=np.s_[y0:y1,x0:x1];size=(x1-x0,y1-y0)
        tar=target[reg]
        mask=np.zeros(tar.shape[:2],bool);mask[t-y0:b-y0,l-x0:r-x0]=ink_mask
        impact=np.asarray(Image.fromarray(np.uint8(mask)*255).filter(ImageFilter.GaussianBlur(margin*.48)),np.float32)/255
        dark,light=thin_ridges(tar)
        weight=weights(tar)*(1+2.2*impact+1.3*np.minimum(1,7*(dark+light)))
        before,changes=visible(model,dims);ranks=[]
        for i,change in enumerate(changes):
            if change is None:continue
            (ys,xs),d=change
            ya,yb=max(y0,ys.start),min(y1,ys.stop);xa,xb=max(x0,xs.start),min(x1,xs.stop)
            if ya>=yb or xa>=xb:continue
            part=abs(d[ya-ys.start:yb-ys.start,xa-xs.start:xb-xs.start,:3]).sum()
            frac=part/max(.0001,float(abs(d[...,:3]).sum()))
            if frac>.78 and part>.24:ranks.append((float(frac)*float(part),i))
        removed=[i for _,i in sorted(ranks,reverse=True)[:min(13,max(4,round(cap*.070)))]]
        n=min(cap,max(5,len(removed)+2))
        kept=[row for i,row in enumerate(model["splats"]) if i not in removed]
        base=prune({**model,"splats":kept},source,cap-n,191,pair)
        under=compose(base,*dims)[reg].copy()
        folder=work/f"junction-{side}";folder.mkdir(exist_ok=True)
        im=Image.fromarray(np.uint8(np.clip(tar,0,1)*255+.5))
        bank=contour_bank(im,max(size),folder)
        blank={"aspect_ratio":size[0]/size[1],"background":[0.,0.,0.,0.],"splats":[]}
        original_cost=material_cost(tar,before[reg],material_fields(tar),weight)
        best=None
        for reusing in (True,False):
            loc={**blank,"splats":[]}
            if reusing:
                for i in sorted(removed):
                    row=model["splats"][i]
                    p=np.array(unpack_row(row,*dims),float)[None,:];p[0,:2]-=[x0,y0]
                    loc["splats"].append(pack_rows({"splats":[row]},p,*size)["splats"][0])
            for j in range(len(loc["splats"]),n):
                layer=compose(loc,*size);image=under*(1-layer[...,3:])+layer
                paint=search_row(image,tar-image,np.ones(size[::-1],np.float32),weight,folder,
                                 4943+side*443+j*149,2400,bank,contained=True)
                if paint is None:break
                loc["splats"].append(paint[1])
            loc=refine(loc,im,max(size),300,folder,rate=1.15,aa=1.65,edge=.58,
                       underpaint=under,priority=weight)
            restored=[{**full_row(row,box,dims),"region_fit":f"junction-{side}"} for row in loc["splats"]]
            candidate=quantize({**base,"splats":[*base["splats"],*restored]})
            after=compose(candidate,*dims);local=material_cost(tar,after[reg],material_fields(tar),weight)
            # Check the rendered drawing on the complete canvas, including spill.
            spread=np.mean(abs(target[...,:3]-after[...,:3]))-np.mean(abs(target[...,:3]-before[...,:3]))
            if local<original_cost*.982 and spread<.00072:
                score=local/original_cost+spread*36
                if best is None or score<best[0]:best=(score,candidate,local,len(restored))
        if best:
            model=best[1];notes.append({"side":side,"controls":best[3],"local_render_cost_ratio":round(float(best[2]/original_cost),4)})
    return model,notes


def silhouette_ears(model,source,pair,cap):
    from illustration_polygon import silhouette
    if len(pair)!=2 or cap<60:return model,[]
    target=reference(source,512);h,w=target.shape[:2];dims=(w,h)
    regions=ear_regions(target,pair)
    if len(regions)!=2:return model,[]
    original,changes=visible(model,dims)
    keep=set(range(len(model["splats"])))
    group=[];records=[]
    for side,rect,mask in regions:
        l,t,r,b=rect;local=target[t:b,l:r,:3];pigment=np.median(local[mask],axis=0)
        for j,change in enumerate(changes):
            if change is None:continue
            (ys,xs),d=change
            ya,yb=max(t,ys.start),min(b,ys.stop);xa,xb=max(l,xs.start),min(r,xs.stop)
            if ya>=yb or xa>=xb:continue
            col=np.array(model["splats"][j]["color"]);ink=col[:3]/max(.001,col[3])
            part=abs(d[ya-ys.start:yb-ys.start,xa-xs.start:xb-xs.start,:3]).sum()
            if part>.14 and part>.69*abs(d[...,:3]).sum() and np.linalg.norm(ink-pigment)<.39:
                keep.discard(j)
        # One continuous silhouette and one bounded lower tint. All triangles
        # in a paint share the same colour and meet along the measured contour.
        tone=local.mean(axis=2);bottom=mask&(tone>np.quantile(tone[mask],.60))
        yy,xx=np.nonzero(mask);bb,aa=np.nonzero(bottom)
        upper=np.quantile(local[mask],.34,axis=0)
        base=silhouette(mask,rect,dims,upper,5)
        if len(base)>9:base=silhouette(mask,rect,dims,upper,4)
        color=np.median(local[bottom],axis=0)
        fill=[]
        if len(aa)>8 and bb.mean()>yy.mean() and np.linalg.norm(color-upper)>.07:
            fill=silhouette(bottom,rect,dims,color,4)
            if len(fill)>6:fill=silhouette(bottom,rect,dims,color,3)
        for index,partition in enumerate((base,fill)):
            for row in partition:
                row["ink_group"]=f"visible-ear-{side}-{index}"
                row["region_fit"]=f"junction-{side}"
        group.extend(base+fill)
        records.append({"side":side,"visible_paint_controls":len(base)+len(fill)})
    if not group or len(group)>cap*.23:return model,[]
    from illustration_fit import prune
    stamped=quantize({**model,"splats":[*[row for j,row in enumerate(model["splats"]) if j in keep],*group]})
    candidate=prune(stamped,source,cap,212,pair,keep_last=len(group))
    painted=compose(candidate,*dims);weight=weights(target);flat=material_fields(target)
    before=after=0.;alignment=[]
    for side,(l,t,r,b),mask in regions:
        reg=np.s_[t:b,l:r];real=target[reg];color=np.median(real[mask,:3],axis=0)
        env=np.asarray(Image.fromarray(mask.astype('uint8')).filter(ImageFilter.MaxFilter(13)),bool)
        def iou(image):
            rgb=image[reg][...,:3];red,green,blue=rgb.transpose(2,0,1)
            support=(red-green>.112)&(red-blue>.097)&(red>.48)&(red<.94)&(green<.82)&(abs(blue-green)<.12)&env
            return np.sum(mask&support)/max(1,np.sum(mask|support))
        alignment.append(float(iou(painted)-iou(original)))
        before+=material_cost(real,original[reg],flat[reg],weight[reg])
        after+=material_cost(real,painted[reg],flat[reg],weight[reg])
    drift=np.mean(abs(target[...,:3]-painted[...,:3]))-np.mean(abs(target[...,:3]-original[...,:3]))
    if min(alignment)>-.055 and (after<before*.99 or (np.mean(alignment)>.06 and after<before*1.08)) and drift<.00125:
        return candidate,records
    return model,[]
