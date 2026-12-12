# SPDX-License-Identifier: MPL-2.0
"""Find bounded material regions, refit their layers on the actual underpaint, and reassemble."""
import math
import numpy as np
from PIL import Image
from flat_seed import components
from illustration_contours import contour_bank
from illustration_detail import thin_ridges
from illustration_fit import compose,prune,reference,refine,search_row,visible,weights
from illustration_glints import glints
from illustration_regions import full_row,shortage
from illustration_surfaces import material_cost,material_fields
from low_count import pack_rows,unpack_row
from native_layers import precise_patch,quantize


def box_overlap(a,b):
    l=max(a[0],b[0]);t=max(a[1],b[1]);r=min(a[2],b[2]);bottom=min(a[3],b[3])
    both=max(0,r-l)*max(0,bottom-t)
    return both/max(1.e-9,min((a[2]-a[0])*(a[3]-a[1]),(b[2]-b[0])*(b[3]-b[1])))


def part_boxes(source,model,pair):
    target=reference(source,208);h,w=target.shape[:2]
    gap=shortage(target,compose(model,w,h))
    rgb=target[...,:3]+.5*(1-target[...,3:])
    image=Image.fromarray(np.uint8(rgb*255+.5));rows=[]
    def bounded(xa,ya,xb,yb):
        return max(0,xa/w),max(0,ya/h),min(1,xb/w),min(1,yb/h)
    detail=reference(source,552)
    for eye in pair:
        points=glints(detail,eye)
        centers=[(r["pos"][0],1-r["pos"][1]) for r in points if min(r["color"][:3])>.85]
        if len(centers)<3:continue
        arr=np.array(centers);cx,cy,dx,dy,_=eye
        l,t=arr.min(0)-[.19*dx,.21*dy];r,b=arr.max(0)+[.20*dx,.20*dy]
        rows.append(("reflections",(max(0,l),max(0,t),min(1,r),min(1,b)),eye))
    palette=np.asarray(image.quantize(22,dither=Image.Dither.NONE))
    red,green,blue=rgb.transpose(2,0,1);lum=.27*red+.54*green+.19*blue
    from illustration_rims import profiles
    for side in (1,2,4,8):
        edge=profiles(rgb.min(2)>.84,side);n,depth=edge.shape
        gaps=np.flatnonzero(np.diff(np.r_[False,edge[:,0],False]))
        bands=[]
        for a,b in zip(gaps[::2],gaps[1::2]):
            curve=np.where((~edge[a:b]).any(1),np.argmax(~edge[a:b],axis=1),depth)
            cuts=a+1+np.flatnonzero(abs(np.diff(curve))>max(5,depth*.052))
            pts=[a,*cuts,b];bands.extend(zip(pts,pts[1:]))
        for start,end in bands:
            if not .069*n<=end-start<=.44*n:continue
            spans=[];returns=0
            for strip in edge[start:end]:
                dark=np.flatnonzero(~strip)
                if not len(dark) or dark[0]>=.30*depth:continue
                first=dark[0]
                again=np.flatnonzero(strip[first+1:min(len(strip),first+round(depth*.13)+2)])
                if len(again):
                    returns+=1;spans.append(first+1+again[0])
                else:spans.append(first)
            if returns<(end-start)*.30 or not spans:continue
            reach=np.quantile(spans,.91)
            if not depth*.018<reach<min(depth*.34,(end-start)*.88):continue
            pad=max(3.,(end-start)*.20);far=min(depth,reach+max(5.,pad*.64))
            if side==8:box=bounded(start-pad,h-far,end+pad,h)
            elif side==2:box=bounded(start-pad,0,end+pad,far)
            elif side==1:box=bounded(0,start-pad,far,end+pad)
            else:box=bounded(w-far,start-pad,w,end+pad)
            if not any(box_overlap(box,q[1])>.52 for q in rows):
                rows.append(("cropped rim",box,None))
    masks=[palette==v for v in np.unique(palette)]
    masks += [lum>.88,lum>.77,(red-green>.25)&(red>.69),
              (blue-red>.12)&(blue>.58),(red-blue>.24)&(red>.67)]
    choices=[]
    for mask in masks:
        for ys,xs in components(mask,max(12,int(h*w*.00068))):
            l,r=xs.min(),xs.max()+1;t,b=ys.min(),ys.max()+1
            sides=[v for v,flag in enumerate((l<=1,t<=1,r>=w-1,b>=h-1)) if flag]
            if not sides:continue
            bw,bh=r-l,b-t
            if max(bw/w,bh/h)>.57 or min(bw,bh)<4 or len(xs)>.18*h*w:continue
            if max(bw/w,bh/h)<.104:continue
            mx=max(4.,min(w*.065,max(bw*.17,bh*.11)));my=max(4.,min(h*.065,max(bh*.19,bw*.11)))
            box=bounded(l-mx,t-my,r+mx,b+my)
            if any(box_overlap(box,q[1])>.37 for q in rows):continue
            a,c=int(box[0]*w),int(box[1]*h);z,e=max(a+1,round(box[2]*w)),max(c+1,round(box[3]*h))
            region=gap[c:e,a:z];frac=len(xs)/max(1,bw*bh)
            richness=np.std(rgb[c:e,a:z],axis=(0,1)).mean()
            if richness<.037:continue
            score=(.5*np.mean(region)+.5*np.quantile(region,.83))*(bw*bh)**.26*(.8+.2*frac)
            # Light bounded ornaments and saturated bands are often lost
            # inside a large neighbouring flat mass; support must touch the frame.
            brightness=float(np.median(lum[ys,xs]));sat=float(np.median(np.ptp(rgb[ys,xs],axis=1)))
            score*=1+(.42 if brightness>.78 else 0)+min(.36,sat*.6)
            choices.append((score,box,sides))
    used={};count=0
    for gain,box,sides in sorted(choices,key=lambda q:-q[0]):
        if any(box_overlap(box,q[1])>.50 for q in rows):continue
        if all(used.get(s,0)>=2 for s in sides):continue
        for s in sides:used[s]=used.get(s,0)+1
        rows.append(("border paint",box,None));count+=1
        if count>=3:break
    return rows


def local_row(row,rect,full_dims):
    l,t,r,b=rect;size=(r-l,b-t)
    p=np.array(unpack_row(row,*full_dims),float)[None,:];p[0,:2]-=[l,t]
    return pack_rows({"splats":[row]},p,*size)["splats"][0]


def on_underpaint(rows,under):
    h,w=under.shape[:2]
    frame=under.copy();through=np.ones((h,w),np.float32)
    for row in rows:
        patch=precise_patch(row,(w,h))
        if patch is not None:
            region,k=patch;color=np.array(row["color"],np.float32)
            frame[region]+=k[...,None]*(color-color[3]*frame[region])
            through[region]*=1-k*color[3]
    return frame,through


def refit_parts(model,source,pair,cap,work):
    if cap<42 or source.getchannel("A").getextrema()!=(255,255):return model,[]
    targets=part_boxes(source,model,pair)
    full=reference(source,568);h,w=full.shape[:2];dims=(w,h)
    info=[]
    for idx,(kind,normalized,eye) in enumerate(targets):
        rect=tuple(int(round(v*(w if i%2==0 else h))) for i,v in enumerate(normalized))
        l,t,r,b=rect;size=(r-l,b-t)
        if min(size)<11:continue
        reg=np.s_[t:b,l:r];tar=full[reg]
        current,changes=visible(model,dims)
        local=[]
        fences=int(l>0)+2*int(t>0)+4*int(r<w)+8*int(b<h)
        for i,(row,change) in enumerate(zip(model["splats"],changes)):
            if change is None:continue
            (ys,xs),delta=change
            ya,yb=max(t,ys.start),min(b,ys.stop);xa,xb=max(l,xs.start),min(r,xs.stop)
            if ya>=yb or xa>=xb:continue
            if row.get("ink_group") or row.get("feature") or "region_fit" in row:continue
            energy=abs(delta[ya-ys.start:yb-ys.start,xa-xs.start:xb-xs.start,:3]).sum()
            ratio=energy/(abs(delta[...,:3]).sum()+1.e-8)
            if ratio>.72 and energy>.30:local.append((float(ratio*energy),i))
        limit=min(19,max(7,round(cap*.068)))
        removed={i for _,i in sorted(local,reverse=True)[:limit]}
        count=min(limit+4,max(9 if kind=="reflections" else 6,len(removed)+3))
        old_rows=model["splats"]
        base={**model,"splats":[row for i,row in enumerate(old_rows) if i not in removed]}
        under=compose(base,*dims)[reg].copy()
        dark,light=thin_ridges(tar);weight=weights(tar)*(1+1.7*np.minimum(1,7*(dark+light)))
        flat=material_fields(tar)
        folder=work/f"part-{idx}";folder.mkdir(exist_ok=True)
        image=Image.fromarray(np.uint8(tar*255+.5));bank=contour_bank(image,max(size),folder)
        blank={"background":[0.,0.,0.,0.],"aspect_ratio":size[0]/size[1],"splats":[]}
        seeds=[[local_row(old_rows[i],rect,dims) for i in sorted(removed)]]
        if eye:
            # An observed reflective island is first drawn as a coherent set.
            # The solver may insert its coloured water underneath the highlights.
            seeds.append([local_row(row,rect,dims) for row in glints(full,eye)][:count-2])
        else:
            from illustration_rims import rim_groups
            edge_sides=[k for k in (1,2,4,8) if not fences&k]
            rim=rim_groups(tar,under,edge_sides)
            seeds.append(rim[0] if rim else [])
        old_cost=material_cost(tar,current[reg],flat,weight);best=None
        for version,seed in enumerate(seeds):
            rows=list(seed)
            for j in range(len(rows),count):
                frame,trans=on_underpaint(rows,under)
                top=search_row(frame,tar-frame,np.ones_like(weight),weight,folder,
                               1937+idx*983+j*223+version*1997,1750,bank,contained=fences)
                underneath=None
                if rows and (kind=="reflections" or j%3==1):
                    underneath=search_row(under,tar-frame,trans,weight,folder,
                                          6803+idx*971+j*167+version*1811,1050,bank,contained=fences)
                if top is None and underneath is None:break
                if underneath is not None and (top is None or underneath[0]>top[0]):rows.insert(0,underneath[1])
                else:rows.append(top[1])
            group=refine({**blank,"splats":rows},image,max(size),225,folder,underpaint=under,
                         priority=weight,rate=1.06,edge=.58,aa=1.55)
            proposals=[{**full_row(row,rect,dims),"region_fit":idx} for row in group["splats"]]
            candidate=quantize({**model,"splats":[*base["splats"],*proposals]})
            if len(candidate["splats"])>cap:
                candidate=prune(candidate,source,cap,193,pair,keep_last=len(proposals))
            frame=compose(candidate,*dims)
            new_cost=material_cost(tar,frame[reg],flat,weight)
            whole=float(np.mean(abs(full[...,:3]-frame[...,:3]))-np.mean(abs(full[...,:3]-current[...,:3])))
            outside=np.mean(abs(frame[...,:3]-current[...,:3]))-(np.sum(abs(frame[reg][...,:3]-current[reg][...,:3]))/(h*w*3))
            if new_cost<old_cost*.947 and whole<.00090 and outside<.0044:
                rank=new_cost/old_cost+48*whole
                if best is None or rank<best[0]:best=rank,candidate,float(new_cost/old_cost),len(proposals)
        event={"kind":kind,"bounds":[round(float(q),4) for q in normalized],"retained":bool(best)}
        if best:
            model=best[1];event.update({"controls":best[3],"local_cost_ratio":round(best[2],4)})
        info.append(event)
    return model,info
