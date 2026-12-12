# SPDX-License-Identifier: MPL-2.0
"""Repair the actual visible ends of strokes at source size and both Lua draw sizes."""
import math

import numpy as np
from PIL import ImageFilter

from flat_seed import components
from island_fit import local_shapes
from local_projection import ProjectionFit, grey_matte
from low_count import pack_rows, removal_order, resize_field, unpack_row
from micro_detail import scaled_view
from native_layers import compose, native_report, precise_patch, quantize, required_fidelity, solid_row
from outline_refine import BURR_THRESHOLD, filtered
from ramp_refine import TEXTURE_OFFSET
from strict_native import matte_error, rounded


def sampled_coverage(params, kinds, x, y, scale):
    """Area samples for solid brushes and the actual nine-slice response for soft ones."""
    p = params.astype(np.float32)
    sx, sy = scale
    ex, ey = (np.exp(p[:, 2:4]) * (sx, sy)).T.astype(np.float32)
    xx = x[None, :] + .5 - p[:, 0, None]*sx
    yy = p[:, 1, None]*sy - y[None, :] - .5
    c, s = np.cos(p[:, 4, None]), np.sin(p[:, 4, None])
    u, v = c*xx + s*yy, -s*xx + c*yy
    out = np.zeros(u.shape, np.float32)
    for kind in np.unique(kinds):
        ids = np.flatnonzero(kinds == kind)
        a, b, h, k = u[ids], v[ids], ex[ids, None], ey[ids, None]
        if kind == "splat":
            rx = h*np.minimum(1., np.exp(p[ids, 5, None])*sy/sx)
            ry = k*np.minimum(1., np.exp(p[ids, 6, None]))
            ua = np.sign(a)*np.maximum(0., abs(a)-h+rx)/rx - TEXTURE_OFFSET
            vb = np.sign(b)*np.maximum(0., abs(b)-k+ry)/ry + TEXTURE_OFFSET
            z = np.maximum(0., 1-np.hypot(ua,vb))
            out[ids] = z*(.5+z*(1.5-z))*(abs(a)<=h)*(abs(b)<=k)
        else:
            cs, sn = c[ids], s[ids]
            coverage = np.zeros_like(a)
            for dx in (-.375,-.125,.125,.375):
                for dy in (-.375,-.125,.125,.375):
                    qa, qb = (a+dx*cs+dy*sn)/h, (b-dx*sn+dy*cs)/k
                    if kind == "ellipse":
                        coverage += qa*qa+qb*qb<=1
                    elif kind == "rectangle":
                        coverage += (abs(qa)<=1)&(abs(qb)<=1)
                    else:
                        coverage += (qb>=-1)&(2*abs(qa)<=1-qb)
            out[ids] = coverage/16
    return out


def alternatives(p, kind, unit):
    variants = []
    kinds = []
    def add(changes=(), brush=kind):
        q=p.copy()
        for j,delta in changes:
            q[j]+=delta
        q[5:7]=np.clip(q[5:7],-5.5,0)
        q[10]=np.clip(np.rint(255*q[10]),1,255)/255
        variants.append(q)
        kinds.append(brush)
    a=p[4]; c,s=math.cos(a),math.sin(a)
    extent=np.exp(p[2:4])
    for step in (.12,.32,.70,1.15):
        for dx,dy in ((1,0),(-1,0),(0,1),(0,-1),(.71,.71),(-.71,.71),(.71,-.71),(-.71,-.71)):
            add(((0,dx*step*unit),(1,dy*step*unit)))
    for axis,(dx,dy) in enumerate(((c,-s),(s,c))):
        for step in (-.85,-.40,-.16,.16,.40,.85):
            dh=step*unit
            if extent[axis]+dh <= .20:
                continue
            size=(2+axis,math.log1p(dh/extent[axis]))
            for anchor in (-1,0,1):
                add((size,(0,anchor*dx*dh),(1,anchor*dy*dh)))
        if kind=="splat":
            for step in (-.72,-.32,.32,.72):
                add(((5+axis,step),))
    for step in (-1.25,-.6,-.22,.22,.6,1.25):
        add(((4,step*unit/max(extent.max(),unit*2)),))
    for step in (-.12,-.05,-.018,.018,.05,.12,1-p[10]):
        add(((10,step),))
    for brush in ("splat","rectangle","ellipse"):
        if brush==kind:
            continue
        for factor in (.88,1.,1.12):
            for feather in ((.18,.55,.91) if brush=="splat" else (1.,)):
                add(((2,math.log(factor)),(3,math.log(factor)),
                     (5,math.log(feather)-p[5]),(6,math.log(feather)-p[6])),brush)
    return np.stack(variants), np.asarray(kinds)


def visible_stack(params, kinds, x, y, scale, colors, background):
    masks=sampled_coverage(params,kinds,x,y,scale)
    prefix=np.empty((len(params),len(x),4),np.float32)
    prefix[0]=background
    for i in range(len(params)-1):
        prefix[i+1]=prefix[i]+masks[i,:,None]*(colors[i]-colors[i,3]*prefix[i])
    through=np.ones(masks.shape,np.float32)
    for i in reversed(range(len(params)-1)):
        through[i]=through[i+1]*(1-masks[i+1]*colors[i+1,3])
    return masks,prefix,through


def corner_stencils(fit, model, params, kinds, state):
    _, images, saved, direct, _=state
    colors=np.asarray([row["color"] for row in model["splats"]],np.float32)
    stencils=[]
    for level,(width,refs) in enumerate(fit.contour.views):
        # A seven-pixel neighbourhood supplies both stages of the 3x3
        # morphological opening and the 3x3 centre on which we judge a tip.
        heat=np.maximum(direct[level],.8*saved[level]).copy()
        centres=[]
        h,w=heat.shape
        for _ in range(6):
            y,x=np.unravel_index(heat.argmax(),heat.shape)
            if heat[y,x]<.113:
                break
            centres.append((y,x))
            heat[max(0,y-3):y+4,max(0,x-3):x+4]=0.
        if not centres:
            continue
        ys,xs=np.indices((7,7))
        y=np.clip(np.stack([cy+ys-3 for cy,cx in centres]),0,h-1).ravel()
        x=np.clip(np.stack([cx+xs-3 for cy,cx in centres]),0,w-1).ravel()
        yy=y.reshape(-1,7,7)[:,2:-2,2:-2]
        xx=x.reshape(-1,7,7)[:,2:-2,2:-2]
        target=[(ref[yy,xx],tip[yy,xx],near[yy,xx],importance) for ref,tip,near,_,importance in refs]
        scale=(w/fit.w,w/model["aspect_ratio"]/fit.h)
        stack=visible_stack(params,kinds,x,y,scale,colors,model["background"])
        current=images[(w,h)][y,x]
        before=stencil_error(current[None,...],target)
        stencils.append((x,y,scale,*stack,current,target,before))
    return stencils


def stencil_error(values, target):
    alpha=values[...,3]
    grey=values[...,:3]@np.array([.22,.66,.12],np.float32)+.5*(1-alpha)
    heat=0.
    for field,(ref,tip,near,importance) in zip((alpha,1-alpha,grey,1-grey),target):
        field=field.reshape(len(values),-1,7,7)
        raw=np.rint(255*field.clip(0,1)).astype(np.uint8)
        small=np.minimum.reduce([raw[:,:,dy:dy+5,dx:dx+5] for dy in range(3) for dx in range(3)])
        opening=np.maximum.reduce([small[:,:,dy:dy+3,dx:dx+3] for dy in range(3) for dx in range(3)])
        centre=field[:,:,2:5,2:5]
        excess=np.minimum(np.maximum(0.,centre-opening.astype(np.float32)/255-.57*near-.43*tip-.035),
                          np.maximum(0.,centre-ref-.045))*importance
        heat=np.maximum(heat,excess)
    return (np.maximum(0.,heat-.127)**2).sum(axis=(2,3))+.10*np.maximum(0.,heat.max(axis=(2,3))-.120)**2


def observations(fit, model, params, kinds, state, iteration):
    _, images, saved, direct, stats = state
    observations=[]
    influence=np.zeros(len(params))
    colors=np.column_stack((params[:,7:10]*params[:,10,None],params[:,10])).astype(np.float32)
    for dims, target, base, solid, flat, wash, thin, gaps in fit.views:
        image=images[dims]
        hot=np.maximum.reduce([resize_field(a[...,None],dims)[...,0] for a in saved])
        if dims in fit.sizes:
            hot=np.maximum(hot,direct[fit.sizes.index(dims)])
        halo=filtered(hot,ImageFilter.MaxFilter(3))
        error=grey_matte(target-image)
        focus=2800*np.maximum(0.,hot-.09)**1.18 + 110*np.maximum(0.,halo-.09)
        if stats["holes_below_90pct"]>.008:
            focus+=solid*180*np.maximum(0.,.985-image[...,3])
        if stats["thin_coverage"]<.84:
            focus+=55*thin*np.maximum(0.,error[...,3])
        if stats["flat_color_error"]>.044:
            focus+=42*flat*np.max(abs(error[...,:3]),axis=2)
        rng=np.random.default_rng(iteration+617)
        ids=np.flatnonzero(focus.ravel()>.02)
        if len(ids)>480:
            mass=focus.ravel()[ids]
            top=ids[np.argpartition(mass,-220)[-220:]]
            ids=np.union1d(top,rng.choice(ids,260,replace=False,p=mass/mass.sum()))
        local=rng.choice(focus.size,min(230,focus.size),replace=False,
                         p=((.22+target[...,3]+base)/(.22+target[...,3]+base).sum()).ravel())
        ids=np.union1d(ids,local)
        y,x=np.divmod(ids,dims[0])
        scale=(dims[0]/fit.w, (dims[0]/model["aspect_ratio"]/fit.h) if dims in fit.sizes else dims[1]/fit.h)
        k,prefix,through=visible_stack(params,kinds,x,y,scale,colors,model["background"])
        diff=error[y,x]
        priority=focus[y,x]
        weight=.30+.24*base[y,x]+priority
        channel=np.array([1.,1.,1.,2.4],np.float32)
        weights=weight[:,None]*channel
        effect=grey_matte(colors[:,None,:]-colors[:,3,None,None]*prefix)
        influence+=np.sum((k*through)*np.max(abs(effect),axis=2)*(priority[None,:]+.005)**1.3,axis=1)
        observations.append((x,y,scale,k,prefix,through,diff,weights))
    return observations,influence


def propose(fit, model, state, iteration):
    source=model["splats"]
    params=np.asarray([unpack_row(r,fit.w,fit.h) for r in source])
    kinds=np.asarray([r.get("kind","splat") for r in source])
    samples,influence=observations(fit,model,params,kinds,state,iteration)
    stencils=corner_stencils(fit,model,params,kinds,state)
    requests=[]
    for i in np.argsort(-influence)[:min(11,len(source))]:
        if influence[i]<1.e-8:
            continue
        variants,brushes=alternatives(params[i],kinds[i],fit.w/fit.width)
        alpha=variants[:,10].astype(np.float32)
        ink=np.column_stack((variants[:,7:10]*alpha[:,None],alpha)).astype(np.float32)
        old=np.array(source[i]["color"],np.float32)
        gains=np.zeros(len(variants))
        for x,y,scale,ks,prefix,through,diff,weights in samples:
            k=sampled_coverage(variants,brushes,x,y,scale)
            old_effect=ks[i,:,None]*(old-old[3]*prefix[i])
            new_effect=k[...,None]*(ink[:,None,:]-alpha[:,None,None]*prefix[i])
            delta=(new_effect-old_effect)*through[i,:,None]
            delta[...,:3]-=.5*delta[...,3:]
            gains+=np.einsum("nsc,nsc,sc->n",delta,2*diff-delta,weights,optimize=False)
        # Include runners-up with different geometric responses: hard sampled
        # coverage changes in steps, so the best fit of sampled pixels may tie.
        tips=[]
        for x,y,scale,ks,prefix,through,screen,target,old_score in stencils:
            k=sampled_coverage(variants,brushes,x,y,scale)
            previous=ks[i,:,None]*(old-old[3]*prefix[i])
            updated=k[...,None]*(ink[:,None,:]-alpha[:,None,None]*prefix[i])
            tips.append(old_score-stencil_error(screen+(updated-previous)*through[i,:,None],target))
        ratings=[gains]
        if tips:
            gains_by_region=np.concatenate(tips,axis=1)
            total=gains_by_region.sum(axis=1)
            ratings=[total+.00002*gains,gains]
            # One large defect must not conceal two smaller defects on
            # disjoint strokes. Nominate a proposal for each visible location.
            ratings.extend(gains_by_region[:,j]+.12*total+.00001*gains for j in range(gains_by_region.shape[1]))
        chosen=[]
        for group,rating in enumerate(ratings):
            for j in np.argsort(-rating,kind="stable")[:(3 if group<2 else 1)]:
                if rating[j]<=0 or j in chosen:
                    continue
                chosen.append(j)
        for j in chosen:
            old_row={**source[i],"kind":str(brushes[j])}
            sub=pack_rows({"splats":[old_row]},variants[j:j+1],fit.w,fit.h)
            requests.append((float(gains[j]),float(ratings[0][j]),i,sub["splats"][0]))
    # Interleave nominees from physical colour/alpha and true contour loss.
    buckets=[sorted(range(len(requests)),key=lambda j:-requests[j][key]) for key in (1,0)]
    order=dict.fromkeys(idx for pair in zip(*buckets) for idx in pair)
    return [requests[j] for j in order]


def interior_support(trial, fit, focus, cap, parts):
    """When shortening a tip exposes a hole, place a small opaque core beneath it."""
    _, model, pixels, _, _=trial
    if model["background"][3] or not fit.material.solid.any():
        return []
    h,w=fit.h,fit.w
    solid=fit.material.solid
    thin=solid & (pixels[...,3]<.915)
    if not thin.any():
        return []
    shapes=[]
    for ys,xs in sorted(components(solid,1),key=lambda g:-int(thin[g].sum()))[:5]:
        bad=thin[ys,xs]
        if not bad.any():
            continue
        mask=np.zeros_like(solid);mask[ys[bad],xs[bad]]=True
        halo=filtered(mask.astype(np.float32),ImageFilter.MaxFilter(5))>0
        groups=[(ys[bad],xs[bad]),(ys[halo[ys,xs]],xs[halo[ys,xs]]),(ys,xs)]
        for yy,xx in groups:
            a,b,c,d=int(xx.min()),int(yy.min()),int(xx.max()+1),int(yy.max()+1)
            candidates=[solid_row(kind,.5*(a+c),.5*(b+d),.5*(c-a)+margin,.5*(d-b)+margin,0.,(w,h))
                        for kind in ("rectangle","ellipse") for margin in (0.,.48)]
            if len(xx)>=3:
                candidates+=local_shapes(yy,xx,(w,h))
            tint=[*np.median(fit.reference[yy,xx,:3]/fit.reference[yy,xx,3:],axis=0).clip(0,1),1.]
            extra={}
            if parts is not None:
                labels=parts.labels[yy*parts.dims[1]//h,xx*parts.dims[0]//w]
                extra["part"]=int(np.bincount(labels).argmax())
            for shape in candidates:
                patch=precise_patch(shape,(w,h))
                if patch is not None:
                    shapes.append(({**shape,**extra,"color":tint},*patch))
    drops=[None] if len(model["splats"])<cap else removal_order(model,fit.reference,focus)[:4]
    bank=[]
    for drop in drops:
        core=[row for i,row in enumerate(model["splats"]) if i!=drop]
        if not core:
            continue
        base=pixels if drop is None else compose({**model,"splats":core},w,h)
        hollow=np.maximum(0.,.955-base[...,3])*solid
        base_error=float(np.square(grey_matte(fit.reference-base)).sum()+6*np.square(hollow).sum())
        weighted=grey_matte(fit.reference-base)
        for row,area,k in shapes:
            delta=(k*(1-base[area][...,3]))[...,None]*np.array(row["color"],np.float32)
            applied=grey_matte(delta)
            dg=float(np.sum(applied*(2*weighted[area]-applied)))
            next_alpha=base[area][...,3]+delta[...,3]
            penalty=np.maximum(0.,.955-next_alpha)*solid[area]
            gain=dg+6*float(np.sum(hollow[area]**2-penalty**2))
            holes=int(np.count_nonzero(solid&(base[...,3]<.9))-np.count_nonzero(solid[area]&(base[area][...,3]<.9))
                      +np.count_nonzero(solid[area]&(next_alpha<.9)))
            bank.append((holes,base_error-gain,drop,row,core))
    ranked=sorted(bank,key=lambda entry:entry[:2])
    proposals=[];seen=set()
    for holes,quality,drop,row,core in ranked:
        key=(holes,round(quality,4),drop)
        if key in seen:
            continue
        seen.add(key)
        proposals.append({**model,"splats":[row,*core]})
        if len(proposals)>=22:
            break
    return proposals


def exchange_contours(model,preview,previous,reference,focus,width,preserve,measure,*,budget=None,parts=None,steps=20):
    fit=ProjectionFit(reference,focus,width,preserve)
    w,h=fit.w,fit.h
    base_view=scaled_view(reference,fit.edges.width)
    support=previous["pixel_support"]
    baseline=previous["after"]
    base_mae=matte_error(base_view,scaled_view(rounded(preview),fit.edges.width))
    def inspect(ir):
        state=fit.inspect(ir)
        _, images,saved,direct,material=state
        frame=images.get((w,h))
        if frame is None:
            frame=compose(ir,w,h)
        raw=rounded(frame)
        stats={**measure(raw),**material}
        report=native_report(ir,stats,previous["before"],support,"native_stroke_repair")
        issues=required_fidelity(report["review"],preserve)
        mae=matte_error(base_view,scaled_view(raw,fit.edges.width))
        stable=(mae<=base_mae+max(.004,base_mae*.06) and
                stats["contour_f1"]>=min(.97,baseline["contour_f1"]-.018) and
                (not preserve or (stats["inner_line_recall"]>=min(.95,baseline["inner_line_recall"]-.025)
                                 and stats["thin_coverage"]>=min(.965,baseline["thin_coverage"]-.022))))
        residual=np.concatenate([field.ravel() for field in [*saved,*direct]])
        peak=float(residual.max())
        passed=stable and not issues and peak<=BURR_THRESHOLD
        penalty=1.1*max(0.,.80-stats["thin_coverage"]) if preserve else 0.
        if support["opaque_pixels"]>=16:penalty+=4.*max(0.,stats["holes_below_90pct"]-.014)
        if support["flat_pixels"]>=16:penalty+=2.*max(0.,stats["flat_color_error"]-.053)
        if support["translucent_pixels"]>=16:penalty+=2.*max(0.,stats["translucent_alpha_error"]-.048)
        energy=float(np.sqrt(np.sum(np.maximum(0.,residual-(BURR_THRESHOLD-.012))**2)))
        loss=energy+.35*max(0.,peak-.12)+.07*float(np.linalg.norm(np.maximum(0.,residual-.085)))+penalty
        loss+=.18*mae+.04*stats["score"]+(.0 if stable else .40)
        return (not passed,loss),ir,frame,report,state
    current=inspect(quantize(model))
    start=current[0][1]
    if not current[0][0] or not model["splats"]:
        return model,preview,previous
    budget=budget or previous["controls"]
    moves=0
    supports=0
    bridges=[]
    for iteration in range(steps):
        proposals=propose(fit,current[1],current[4],iteration)
        best=current
        for _,_,i,row in proposals[:24]:
            rows=list(current[1]["splats"])
            rows[i]=row
            trial=inspect(quantize({**current[1],"splats":rows}))
            if trial[3]["after"]["holes_below_90pct"]>.014:
                peak=max(float(field.max()) for field in trial[4][2]+trial[4][3])
                if peak<=.19:
                    if not any(abs(peak-q[0])<1.e-6 and abs(trial[0][1]-q[1])<1.e-6 for q in bridges):
                        bridges.append((peak,trial[0][1],trial))
                        bridges.sort(key=lambda entry:entry[:2])
                        del bridges[3:]
            if trial[0]<best[0]:
                best=trial
            if not best[0][0]:
                break
        if best is current:
            nearby=sorted(bridges,key=lambda entry:entry[:2])
            bridges=[]
            for seed in [current,*[v[2] for v in nearby[:2]]]:
                for change in interior_support(seed,fit,focus,budget,parts):
                    trial=inspect(quantize(change))
                    if trial[0]<best[0]:
                        best=trial
                    if not best[0][0]:
                        break
                if not best[0][0]:
                    break
            if best is not current:
                supports+=1
        if best is current:
            if iteration>=2:
                break
            continue
        current=best
        moves+=1
        if not current[0][0]:
            break
    if not moves:
        return model,preview,previous
    _,ir,pixels,report,state=current
    saved=fit.contour.measure(rounded(pixels))
    output={**previous,**report,"outline":{**previous["outline"],"after":saved},
            "stroke_repair":{"changed_steps":moves,"core_repairs":supports,"initial_loss":start,"final_loss":current[0][1],
                             "passed":not current[0][0],"from_method":previous["method"]}}
    return ir,pixels,output
