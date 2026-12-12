# SPDX-License-Identifier: MPL-2.0
"""Recover long narrow silhouettes whose opaque center vanishes under erosion."""
import math
import numpy as np

from illustration_fit import compose, visible
from illustration_small_accents import accuracy
from illustration_strokes import capsule, chains, skeleton
from illustration_paired_tips import sample
from native_layers import precise_patch, quantize, solid_row


def stem_bank(target, path_mask, missing):
    alpha=target[...,3]
    dims=alpha.shape[::-1]
    options=[]
    for path in chains(path_mask):
        if len(path)<12:
            continue
        # Arc length gives the same segment lengths for horizontal and diagonal stems.
        dist=np.r_[0,np.cumsum(np.linalg.norm(np.diff(path,axis=0),axis=1))]
        arc=np.column_stack([np.interp(np.arange(0,dist[-1],1.5),dist,c) for c in path.T])
        if len(arc)<7:
            continue
        tang=np.gradient(arc,axis=0)
        tang/=np.maximum(.01,np.linalg.norm(tang,axis=1))[:,None]
        normal=np.column_stack((-tang[:,1],tang[:,0]))
        offsets=np.arange(.25,9.,.5)
        minus,plus=[.5*np.cumprod(sample(alpha,arc[:,None,:]+sign*normal[:,None,:]*offsets[None,:,None])>.5,axis=1).sum(axis=1)
                    for sign in (-1,1)]
        center=arc+normal*((plus-minus)*.5)[:,None]
        radius=np.maximum(.45,(plus+minus)*.5)
        ix=np.clip(arc[:,0].astype(int),0,dims[0]-1)
        iy=np.clip(arc[:,1].astype(int),0,dims[1]-1)
        for length in (9,15,23,36,54):
            if len(arc)<length:
                continue
            for start in sorted(set([*range(0,len(arc)-length+1,max(3,length//4)),len(arc)-length])):
                span=slice(start,start+length)
                hits=missing[iy[span],ix[span]].sum()
                if hits<3:
                    continue
                line=center[span]
                width=float(np.median(radius[span]))
                direction=line[-1]-line[0]
                size=np.linalg.norm(direction)
                if size<7 or size<5*width:
                    continue
                direction/=size
                perp=np.array([-direction[1],direction[0]])
                across=(line-line[0])@perp
                if np.ptp(across)>max(2.3,width*1.85):
                    continue
                offset=perp*np.median(across)
                a,b=line[0]+offset,line[-1]+offset
                xy=(a+b)*.5
                rgba=target[iy[span],ix[span]]
                ink=np.median(rgba[:,:3]/np.maximum(.01,rgba[:,3:]),axis=0)
                angle=-math.atan2(direction[1],direction[0])
                for factor in (.82,1.10):
                    r=max(.44,factor*width)
                    shape=capsule(a,b,r,ink,dims)
                    ellipse={**solid_row("ellipse",*xy,size*.55,r*1.18,angle,dims),"color":[*ink,1.]}
                    for offer in (shape,ellipse):
                        options.append((hits*math.sqrt(width),offer))
    options.sort(key=lambda item:-item[0])
    return [shape for _,shape in options[:550]]


def recover_stems(model,target,core,outside,view):
    alpha=target[...,3]
    dims=alpha.shape[::-1]
    if (alpha>.5).mean()>.44 or core.sum()>.30*max(1,(alpha>.5).sum()):
        return model,0
    path=skeleton(alpha>.5)
    if not path.any():
        return model,0
    base=compose(model,*dims)
    holes=int(np.sum(core&(base[...,3]<.90)))
    spill=int(np.sum(outside&(base[...,3]>.10)))
    previous=base
    small_dims=view.shape[1::-1]
    at_display=float(accuracy(compose(model,*small_dims),view).sum())
    accepted=0
    for _ in range(min(8,len(model["splats"])//2)):
        missing=path&(previous[...,3]<.55)
        if missing.sum()<max(8,.14*path.sum()):
            break
        pool=stem_bank(target,path,missing)
        if not pool:
            break
        bank=quantize({"background":[0.]*4,"splats":pool})["splats"]
        cached=[(row,patch) for row in bank if (patch:=precise_patch(row,dims)) is not None]
        _,changes=visible(model,dims)
        initial_error=accuracy(previous,target).sum()
        initial_xor=np.sum((previous[...,3]>.5)!=(alpha>.5))
        old_gap=np.sum(missing)
        choices=[]
        for i,change in enumerate(changes):
            blank=previous.copy()
            if change is not None:
                area,delta=change
                blank[area]-=delta
            coverage=blank[...,3]
            weak=core&(coverage<.90)
            # A proposed replacement must cover every hole left by taking this
            # layer out, up to the input drawing's measured allowance.
            weak_count=int(weak.sum())
            outline=(coverage>.5)!=(alpha>.5)
            cut_error=accuracy(blank,target)
            lost=cut_error.sum()-initial_error
            diff=outline.sum()-initial_xor
            empty=path&(coverage<.55)
            gap=empty.sum()-old_gap
            overflow=outside&(coverage>.10)
            excess=overflow.sum()-spill
            for row,(area,k) in cached:
                if weak_count-weak[area].sum()>holes:
                    continue
                new_alpha=coverage[area]+k*(1.-coverage[area])
                if (weak_count+np.count_nonzero(core[area]&(new_alpha<.90))-np.count_nonzero(weak[area])>holes or
                    excess+np.count_nonzero(outside[area]&(new_alpha>.10))-np.count_nonzero(overflow[area])>0):
                    continue
                closed=-gap+empty[area].sum()-np.count_nonzero(path[area]&(new_alpha<.55))
                if closed<3:
                    continue
                contour=-diff+outline[area].sum()-np.count_nonzero((new_alpha>.5)!=(alpha[area]>.5))
                if contour<0:
                    continue
                paint=blank[area]+k[...,None]*(np.asarray(row["color"],np.float32)-blank[area])
                gain=-lost+cut_error[area].sum()-accuracy(paint,target[area]).sum()
                if gain>0:
                    choices.append((float(gain+.40*closed+.10*contour),i,row))
        best=None
        for _,i,row in sorted(choices,key=lambda item:-item[0])[:30]:
            rows=model["splats"].copy()
            del rows[i]
            candidate={**model,"splats":rows+[row]}
            error=float(accuracy(compose(candidate,*small_dims),view).sum())
            if error<=at_display:
                best,at_display=candidate,error
                break
        if best is None:
            break
        model=best
        previous=compose(model,*dims)
        accepted+=1
    return model,accepted
