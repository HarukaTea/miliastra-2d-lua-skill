# SPDX-License-Identifier: MPL-2.0
"""Recover bounded bright glints even where their antialiased rim meets pale skin."""
import math
import numpy as np

from illustration_detail import painted


def glints(target,eye):
    h,w=target.shape[:2];cx,cy,bw,bh,hue=eye
    cx*=w;cy*=h;bw*=w;bh*=h
    radius=bw*.5
    if radius<6:return []
    rgb=target[...,:3]
    white=np.min(rgb,axis=2)
    yy,xx=np.mgrid[max(0,int(cy+.06*bh)):min(h,math.ceil(cy+.80*bh)),
                   max(0,int(cx-.59*bw)):min(w,math.ceil(cx+.59*bw))]
    if not yy.size:return []
    step=max(1,round(radius*.045));yy=yy[::step,::step].ravel();xx=xx[::step,::step].ravel()
    keep=white[yy,xx]>.87;xx=xx[keep]+.5;yy=yy[keep]+.5
    if not len(xx):return []
    phase=np.arange(16)*math.pi/8
    unit=np.column_stack((np.cos(phase),np.sin(phase)))
    radii=np.arange(.65,max(2.,radius*.31)+.45,.65)
    def sample(x,y):
        return rgb[np.clip(y.astype(int),0,h-1),np.clip(x.astype(int),0,w-1)]
    seen=[]
    for x,y in zip(xx,yy):
        coords=np.array([x,y])+radii[:,None,None]*unit[None,:,:]
        col=sample(coords[...,0],coords[...,1]);brightness=col.min(2)
        center=sample(np.array(x),np.array(y));cut=min(.897,center.min()-.070)
        hit=brightness<cut
        observed=hit.any(0)
        if observed.sum()<9:continue
        first=np.argmax(hit,axis=0);cross=np.where(observed,radii[first],radii[-1]*1.32)
        rad=float(np.quantile(cross,.5))
        if not max(1.05,radius*.055)<rad<radius*.275:continue
        balance=np.quantile(cross,.22)/max(1.,np.quantile(cross,.80))
        opposite=np.count_nonzero(observed[:8]&observed[8:])
        if balance<.40 or opposite<3:continue
        pos=np.array([x,y])+(rad*1.24)*unit
        surround=sample(pos[:,0],pos[:,1]);tonal=surround.min(axis=1)
        contrast=max(0.,float(center.min()-np.quantile(tonal,.31)))
        cool=np.mean(surround[:,2]>surround[:,0]+.022)
        if contrast<.102 or cool<.07:continue
        alignment=np.median(np.abs(cross-rad))/rad
        score=rad**.75*balance**1.5*contrast*(.4+cool)/(1+alignment)
        seen.append((score,x,y,rad,np.median(col[0],axis=0),surround))
    saved=[];rows=[]
    for score,x,y,rad,ink,rim in sorted(seen,key=lambda a:-a[0]):
        if any(math.hypot(x-xx,y-yy)<(rad+rr)*1.12 for xx,yy,rr in saved):continue
        # Pale water along the iris has a cool meniscus. Read its colour
        # from the ring itself and place the white reflection inside it.
        blue=(rim[:,2]>rim[:,0]+.018)&(rim[:,1]>.45)
        if blue.sum()>=3:
            tint=np.quantile(rim[blue],.60,axis=0)
            rows.append(painted("ellipse",(x,y+rad*.12),rad*1.21,rad*1.14,0,(w,h),tint))
        rows.append(painted("ellipse",(x,y),rad*.95,rad*.98,0,(w,h),ink))
        saved.append((x,y,rad))
        if len(saved)>=4:break
    return rows


def water_layers(target, eye):
    """Collect highlights in the same lower reflection and measure its supporting paint."""
    from flat_seed import components
    from low_count import shape_row
    h, w = target.shape[:2]
    dims = (w, h)
    cx, cy, width, height, _ = eye
    cx, cy, width, height = cx*w, cy*h, width*w, height*h
    base = [row for row in glints(target, eye) if min(row["color"][:3]) > .9]
    if len(base) < 3:
        return []
    rgb = target[..., :3]
    marks = []
    for row in base:
        x, y = row["pos"][0]*w, (1-row["pos"][1])*h
        radius = row["size"][0]*w*.5
        if abs(x-cx) > width*.525:
            continue
        size = int(np.ceil(radius*1.68))
        lx, ty = max(0, int(x)-size), max(0, int(y)-size)
        patch = rgb[ty:min(h, int(y)+size+1), lx:min(w, int(x)+size+1)]
        yy, xx = np.indices(patch.shape[:2]); xx=xx+.5+lx; yy=yy+.5+ty
        distance = np.hypot(xx-x, yy-y)
        mask = (patch.min(2) > .926) & (np.ptp(patch, axis=2) < .095) & (distance < radius*1.53)
        blobs = components(mask, 4)
        if not blobs:
            continue
        by, bx = min(blobs, key=lambda z: distance[z].min())
        if distance[by, bx].min() > radius*.45:
            continue
        pts = np.column_stack((xx[by,bx], yy[by,bx]))
        mid = pts.mean(0); diff=pts-mid
        val,vec=np.linalg.eigh(diff.T@diff/len(pts))
        if np.linalg.norm(mid-[x,y]) > .52*radius:
            continue
        axes=np.maximum(.80, 2*np.sqrt(np.maximum(0.,val)))
        axis=vec[:,1]
        bright=painted("ellipse", mid, min(axes[1],radius*1.32), min(axes[0],radius*1.17),
                       -math.atan2(axis[1],axis[0]), dims, np.quantile(patch[by,bx],.65,axis=0))
        marks.append((mid[0],mid[1],radius,bright))
    marks.sort(key=lambda a:a[0])
    if len(marks)<2:
        return []
    positions=np.array([a[0] for a in marks]);split=np.argmax(np.diff(positions))+1
    if positions[split]-positions[split-1]<.18*width:
        return []
    results=[]
    for half in (marks[:split],marks[split:]):
        points=np.array([v[:2] for v in half])
        radius=np.median([a[2] for a in half])
        if radius<1.2:continue
        center=points.mean(0)
        left=max(0,int(points[:,0].min()-2.15*radius));right=min(w,int(points[:,0].max()+2.15*radius)+1)
        top=max(0,int(points[:,1].min()-2.15*radius));bottom=min(h,int(points[:,1].max()+2.40*radius)+1)
        patch=rgb[top:bottom,left:right];yy,xx=np.indices(patch.shape[:2])
        xx=xx+.5+left; yy=yy+.5+top
        if min(patch.shape[:2])<5:continue
        # Round highlights alone form a necklace. Locate the cool pigmented
        # water beside them and let it set the tilt and the size of the body.
        near=np.min([np.hypot(xx-x,yy-y)/max(1.,r) for x,y,r,_ in half],axis=0)
        red,green,blue=patch.transpose(2,0,1)
        pool=(blue-red>.037)&(blue-green>.06)&(red>.43)&(green>.43)&(blue>.66)&(near<2.28)
        pool &= yy>np.interp(xx,points[:,0],points[:,1])-.95*radius
        if pool.sum()<radius**2*.39:continue
        lower=(near<1.32)&(patch.min(2)>.91)
        shape=pool|lower
        xy=np.column_stack((xx[shape],yy[shape]))
        mid=xy.mean(0); dv=xy-mid
        val,vec=np.linalg.eigh(dv.T@dv/len(xy))
        direction=vec[:,1];angle=-math.atan2(direction[1],direction[0])
        ex,ey=max(radius*1.15,2.07*np.sqrt(val[1])),max(radius*.88,2.07*np.sqrt(val[0]))
        if ex > .44*width:continue
        pool_rgb=patch[pool]
        outer_ink=np.quantile(pool_rgb,.80,axis=0)
        # A single continuous light body keeps the glints on the same surface.
        # A short soft patch restores the violet above the lower waterline.
        lower_ink=.56*outer_ink+.44*np.quantile(patch[shape],.82,axis=0)
        low=painted("ellipse",mid,ex,ey,angle,dims,lower_ink)
        dark=pool&(patch.mean(2)<np.quantile(pool_rgb.mean(1),.54))
        dxy=np.column_stack((xx[dark],yy[dark]))
        wash=[]
        if len(dxy)>5:
            dm=dxy.mean(0); dd=dxy-dm;value,basis=np.linalg.eigh(dd.T@dd/len(dd));uv=basis[:,1]
            brush=shape_row((*dm,max(2.,2.50*np.sqrt(value[1])),max(1.,2.45*np.sqrt(value[0])),
                            -math.atan2(uv[1],uv[0]),.96),dims)
            wash=[{**brush,"color":[*np.quantile(patch[dark],.40,axis=0),1.]}]
        highlights=[row for _,_,_,row in half]
        results.append(((left,top,right,bottom), [[low,*wash,*highlights], [low,*highlights], highlights]))
    return results


def retain_water(model, source, pair, cap):
    from illustration_fit import compose, quantize, reference, remove_costs, visible, weights
    from illustration_focus import focal_weight
    from illustration_surfaces import material_cost, material_fields
    if len(pair)!=2 or cap<55 or source.getchannel("A").getextrema()!=(255,255):
        return model,[]
    target=reference(source,420);h,w=target.shape[:2];dims=(w,h)
    priority=weights(target)*np.sqrt(focal_weight(target,pair))
    flat=material_fields(target);records=[]
    for j,eye in enumerate(pair):
        for (l,t,r,b),choices in water_layers(target,eye):
            local=np.s_[t:b,l:r]
            before=compose(model,*dims);real=target[local]
            score=material_cost(real,before[local],flat[local],priority[local])
            best=None
            for trial in choices:
                group=[{**row,"region_fit":"measured reflection"} for row in trial]
                candidate=quantize({**model,"splats":[*model["splats"],*group]})
                raw_frame=compose(candidate,*dims)
                if material_cost(real,raw_frame[local],flat[local],priority[local])>score*.991:
                    continue
                rows=candidate["splats"]
                for _ in range(max(0,len(rows)-cap)):
                    frame,changes=visible(candidate,dims)
                    costs=remove_costs(target,priority,frame,changes)
                    for i,row in enumerate(rows[:-len(group)]):
                        if row.get("feature") or row.get("ink_group") or row.get("region_fit") in ("open coat","measured reflection"):
                            costs[i]=np.inf
                    del rows[int(np.argmin(costs[:-len(group)]))]
                after=compose(candidate,*dims)
                local_score=material_cost(real,after[local],flat[local],priority[local])
                drift=np.mean(abs(target[...,:3]-after[...,:3]))-np.mean(abs(target[...,:3]-before[...,:3]))
                rank=local_score/score+42*drift
                if local_score<score*.989 and drift<.00018 and (best is None or rank<best[0]):
                    best=rank,candidate,len(group),local_score/score
            if best:
                model=best[1];records.append({"eye":j,"bounds":[l/w,t/h,r/w,b/h],"controls":best[2],"local_cost_ratio":round(best[3],4)})
    return model,records
