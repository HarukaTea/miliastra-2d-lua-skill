# SPDX-License-Identifier: MPL-2.0
"""Recover adjacent pointed silhouettes and the open notch between them."""
import math
import numpy as np

from illustration_contours import traces
from illustration_fit import compose, reference, refine, visible
from illustration_hybrid import protected
from illustration_regions import full_row
from illustration_seam_cleanup import junction_box, local_mask
from illustration_small_accents import accuracy
from illustration_sprite_contours import contour_cost, layer_fields
from low_count import pack_rows, unpack_row
from material_fidelity import erode
from native_layers import precise_patch, solid_row
from ramp_refine import encode


def sample(alpha,xy):
    x,y = np.moveaxis(np.asarray(xy)-.5,-1,0)
    ix,iy = np.floor(x).astype(int),np.floor(y).astype(int)
    wx,wy = x-ix,y-iy
    def at(x,y):
        return alpha[np.clip(y,0,alpha.shape[0]-1),np.clip(x,0,alpha.shape[1]-1)]
    return ((1-wx)*(1-wy)*at(ix,iy)+wx*(1-wy)*at(ix+1,iy)
            +(1-wx)*wy*at(ix,iy+1)+wx*wy*at(ix+1,iy+1))


def silhouette_pairs(alpha):
    groups = []
    for path,closed in traces(alpha,.50):
        if len(path)<30:
            continue
        if closed:
            path=np.vstack([path,path[0]])
        distance=np.r_[0,np.cumsum(np.linalg.norm(np.diff(path,axis=0),axis=1))]
        steps=np.arange(0,distance[-1],1.)
        if len(steps)<32:
            continue
        arc=np.column_stack([np.interp(steps,distance,axis) for axis in path.T])
        points=np.arange(len(arc))
        left=arc[(points-9)%len(arc)]-arc
        right=arc[(points+9)%len(arc)]-arc
        left/=np.maximum(.01,np.linalg.norm(left,axis=1))[:,None]
        right/=np.maximum(.01,np.linalg.norm(right,axis=1))[:,None]
        bend=(left*right).sum(axis=1)
        inward=left+right
        inward/=np.maximum(.01,np.linalg.norm(inward,axis=1))[:,None]
        contrast=sample(alpha,arc+inward*3)-sample(alpha,arc-inward*3)
        sharp=(bend>.03)&(abs(contrast)>.62)
        if not closed:
            sharp[:10]=sharp[-10:]=False
        peaks=[]
        blocked=np.zeros(len(arc),bool)
        for i in np.flatnonzero(sharp)[np.argsort(-bend[sharp])]:
            if blocked[i]:
                continue
            peaks.append(int(i))
            if closed:
                blocked[(i+np.arange(-9,10))%len(arc)]=True
            else:
                blocked[max(0,i-9):i+10]=True
        peaks.sort()
        for j,k in enumerate(peaks):
            if contrast[k]>=0 or len(peaks)<3 or (not closed and j in (0,len(peaks)-1)):
                continue
            a,b=peaks[j-1],peaks[(j+1)%len(peaks)]
            if min(contrast[a],contrast[b])<=0 or inward[a]@inward[b]<.48:
                continue
            lens=np.array([(k-a)%len(arc),(b-k)%len(arc)])
            if lens.min()<8 or lens.max()>min(115,.48*max(alpha.shape)) or lens.max()>4.8*lens.min():
                continue
            tips=[(arc[i],left[i],right[i]) for i in (a,b)]
            groups.append((tips,arc[k],lens))
    return groups


def missing_depth(alpha,tip,span):
    apex,u,v=tip
    inward=(u+v)/np.linalg.norm(u+v)
    distances=np.arange(0,min(32,span*.65)+.5,.5)
    hit=np.flatnonzero(sample(alpha,apex+distances[:,None]*inward)>.5)
    return float(distances[hit[0]] if len(hit) else distances[-1])


def triangle_bank(tip,root,alpha,dims):
    apex,u,v=tip
    inward=(u+v)/np.linalg.norm(u+v)
    lateral=np.array([-inward[1],inward[0]])
    depth=np.linalg.norm(root-apex)
    # Measure both flanks where the protrusion is still separate from its
    # neighbour; extend the base under existing paint when the root is hidden.
    for push in (-1.4,0.,.7):
        for shift in (-.65,0.,.65):
            start=apex+push*inward+shift*lateral
            for frac in (.32,.60,.83):
                radius=max(4.,depth*frac)
                angles=np.linspace(-1.28,1.28,129)
                rays=np.cos(angles)[:,None]*inward+np.sin(angles)[:,None]*lateral
                coverage=sample(alpha,start+radius*rays)
                mid=len(angles)//2
                if coverage[mid]<.55:
                    continue
                low=np.flatnonzero(coverage[:mid]<.5)
                high=np.flatnonzero(coverage[mid+1:]<.5)
                if not len(low) or not len(high):
                    continue
                def halfway(a,b):
                    return angles[a]+(angles[b]-angles[a])*(.5-coverage[a])/(coverage[b]-coverage[a])
                left=halfway(low[-1],low[-1]+1)
                right=halfway(mid+high[0],mid+high[0]+1)
                bearing=(left+right)*.5
                direction=math.cos(bearing)*inward+math.sin(bearing)*lateral
                for scale in (.83,1.,1.16,1.35,1.58,1.85):
                    length=depth*scale
                    center=start+direction*length*.5
                    yield solid_row("triangle",*center,length*math.tan((right-left)*.5),length*.5,
                                    math.atan2(direction[0],direction[1]),dims)


def row_candidates(model,target,tip,root,box):
    dims=target.shape[1::-1]
    _,changes=visible(model,dims)
    l,t,r,b=box
    apex,u,v=tip
    inward=(u+v)/np.linalg.norm(u+v)
    depth=np.linalg.norm(apex-root)
    yy,xx=np.ogrid[t:b,l:r]
    dx,dy=xx+.5-apex[0],yy+.5-apex[1]
    along=dx*inward[0]+dy*inward[1]
    side=abs(dx*inward[1]-dy*inward[0])
    zone=(along>=-2)&(along<1.15*depth)&(side<3+.85*np.maximum(along,0))
    weight=zone*np.exp(-np.maximum(along,0)/(.55*depth))
    ranked=[]
    for i,(row,change) in enumerate(zip(model["splats"],changes)):
        if change is None or protected(row):
            continue
        (ys,xs),delta=change
        a,c=max(l,xs.start),max(t,ys.start)
        e,f=min(r,xs.stop),min(b,ys.stop)
        if a>=e or c>=f:
            continue
        part=abs(delta[c-ys.start:f-ys.start,a-xs.start:e-xs.start,3])
        merit=float((part*weight[c-t:f-t,a-l:e-l]).sum())
        if merit>1 and part.sum()>.85*abs(delta[...,3]).sum():
            ranked.append((merit,i))
    return [i for _,i in sorted(ranked,reverse=True)[:3]]


def fit_tip(model,target,tip,root,box,indices):
    dims=target.shape[1::-1]
    l,t,r,b=box
    truth=target[t:b,l:r]
    apex,u,v=tip
    yy,xx=np.ogrid[t:b,l:r]
    depth=np.linalg.norm(root-apex)
    weight=(1+3*np.exp(-((xx+.5-apex[0])**2+(yy+.5-apex[1])**2)/(2*(depth*.26)**2))
             +1.5*np.exp(-((xx+.5-root[0])**2+(yy+.5-root[1])**2)/(2*(depth*.19)**2)))
    def loss(frame):
        return float((weight*(accuracy(frame,truth)+.8*abs(frame[...,3]-truth[...,3]))).sum())
    choices=list(triangle_bank(tip,root,target[...,3],dims))
    if not choices:
        return model
    masks=[local_mask(shape,box,dims) for shape in choices]
    best,score=model,loss(compose(model,*dims)[t:b,l:r])
    for i in indices:
        under,over=layer_fields(model,i,box,dims)
        blank=over+(1-over[...,3:])*under
        delta=truth-blank
        trans=1-over[...,3]
        for shape,k in zip(choices,masks):
            coeff=k*trans
            mass=(weight*coeff**2).sum()
            if mass<1:
                continue
            # Solve the pigment against the original pixels and real overpaint.
            tint=np.einsum("ij,ijk->k",weight*coeff,delta[...,:3]+coeff[...,None]*under[...,:3])/mass
            tint=np.rint(255*np.clip(tint,0,1))/255
            ink=np.array([*tint,1.],np.float32)
            frame=blank+coeff[...,None]*(ink-under)
            value=loss(frame)
            if value+.025>=score:
                continue
            rows=model["splats"].copy()
            rows[i]={**shape,"color":ink.tolist()}
            best,score={**model,"splats":rows},value
    return best


def polish_row(model,target,i,box,points,radius,spot_weight=None):
    """Seat a supporting layer beneath the notch in its true composite."""
    dims=target.shape[1::-1]
    row=model["splats"][i]
    patch=precise_patch(row,dims)
    if patch is None:
        return model
    (ys,xs),_=patch
    field=(max(0,xs.start-13),max(0,ys.start-13),min(dims[0],xs.stop+13),min(dims[1],ys.stop+13))
    l,t,r,b=field
    if (r-l)*(b-t)>48000:
        return model
    truth=target[t:b,l:r]
    under,over=layer_fields(model,i,field,dims)
    trans=1-over[...,3]
    blank=over+trans[...,None]*under
    original=blank+(trans*local_mask(row,field,dims))[...,None]*(row["color"]-row["color"][3]*under)
    yy,xx=np.ogrid[t:b,l:r]
    root,first,second=points
    at_root=np.exp(-((xx+.5-root[0])**2+(yy+.5-root[1])**2)/(2*radius**2))
    at_tips=np.maximum.reduce([np.exp(-((xx+.5-x)**2+(yy+.5-y)**2)/(2*radius**2)) for x,y in (first,second)])
    focus=1+3*at_tips+9*at_root
    opaque_band=(truth[...,3]>.96).astype(np.float32)
    if spot_weight is not None:
        focus=focus+spot_weight[t:b,l:r]
    quiet=(xx<box[0])|(xx>=box[2])|(yy<box[1])|(yy>=box[3])
    def objective(frame):
        da=abs(frame[...,3]-truth[...,3])
        error=accuracy(frame,truth)+da*(.60+.7*opaque_band)
        return float((focus*error).sum()+5*(quiet*accuracy(frame,original)).sum())
    best,score=row,objective(original)
    p=np.array(unpack_row(row,*dims))
    is_brush=row.get("kind","splat")=="splat"
    seeds=[row]
    if is_brush and not quiet.any():
        seeds.append({**solid_row("ellipse",*p[:2],*np.exp(p[2:4]),p[4],dims),"color":row["color"]})
    for seed in seeds:
        params=np.array(unpack_row(seed,*dims))
        ink=np.array(seed["color"],np.float32)
        def assess(offer):
            coeff=trans*local_mask(offer,field,dims)
            return objective(blank+coeff[...,None]*(ink-ink[3]*under))
        cost=assess(seed)
        current=seed
        for step in (2.,.85,.35):
            radii=np.exp(params[2:4])
            scale=[step,step,step/radii[0],step/radii[1],step/max(radii)]
            if seed.get("kind","splat")=="splat":
                scale.extend((step*.35,step*.35))
            # Also contract an end while keeping the far edge stationary.
            vectors=list(np.diag(scale))
            a=params[4]
            for axis,unit in enumerate(((math.cos(a),-math.sin(a)),(-math.sin(a),-math.cos(a)))):
                for sign in (-1.,1.):
                    vector=np.zeros(len(scale))
                    vector[:2]=np.asarray(unit)*sign*step
                    vector[2+axis]=step/radii[axis]
                    vectors.append(vector)
            for vector in vectors:
                previous=params.copy()
                for sign in (-1.,1.):
                    trial=previous.copy()
                    trial[:len(vector)]+=sign*vector
                    if min(np.exp(trial[2:4]))<.45 or max(trial[5:7])>1.e-8:
                        continue
                    offer=pack_rows({"splats":[seed]},trial[None,:],*dims)["splats"][0]
                    value=assess(offer)
                    if value+.002<cost:
                        cost,current,params=value,offer,trial
        if cost+.005<score:
            best,score=current,cost
    if best is row:
        return model
    rows=model["splats"].copy()
    rows[i]=best
    return {**model,"splats":rows}


def settle_material(model,target,box,active):
    """Fit the visible pigment and repair foreign paint showing through a root."""
    dims=target.shape[1::-1]
    l,t,r,b=box
    truth=target[t:b,l:r]
    inside=erode(truth[...,3]>.97,2)
    baseline=compose(model,*dims)
    frame=baseline[t:b,l:r]
    flat=np.ones(inside.shape,np.float32)
    for axis in (0,1):
        jump=np.diff(truth[...,:3],axis=axis,prepend=np.take(truth[...,:3],[0],axis=axis))
        flat*=np.clip(1-9*abs(jump).max(axis=2),0,1)
    flat*=inside
    def material_error(pred):
        delta=pred[...,:3]-truth[...,:3]-.5*(pred[...,3:]-truth[...,3:])
        value=abs(delta).mean(axis=2).sum()
        for axis in (0,1):
            grad=np.diff(delta,axis=axis)
            adjacent=np.minimum(np.take(flat,range(flat.shape[axis]-1),axis=axis),
                                np.take(flat,range(1,flat.shape[axis]),axis=axis))
            value+=3*(adjacent*abs(grad).mean(axis=2)).sum()
        return float(value)
    best=material_error(frame)
    for i in reversed(active):
        row=model["splats"][i]
        patch=precise_patch(row,dims)
        if patch is None:
            continue
        (ys,xs),_=patch
        if xs.start<l or xs.stop>r or ys.start<t or ys.stop>b:
            continue
        _,over=layer_fields(model,i,box,dims)
        k=(1-over[...,3])*local_mask(row,box,dims)
        residual=truth[...,:3]-frame[...,:3]-.5*(truth[...,3:]-frame[...,3:])
        rhs=np.einsum("ij,ijk->k",k,residual)
        denom=float((k*k).sum())
        for axis in (0,1):
            dk=np.diff(k,axis=axis)
            weight=np.take(flat,range(1,flat.shape[axis]),axis=axis)
            rhs+=3*np.einsum("ij,ijk->k",weight*dk,np.diff(residual,axis=axis))
            denom+=3*float((weight*dk*dk).sum())
        alpha=row["color"][3]
        ink=np.array(row["color"][:3])
        rgb=np.rint(255*np.clip((ink+rhs/max(.001,denom))/alpha,0,1))*alpha/255
        offer=frame.copy()
        offer[...,:3]+=k[...,None]*(rgb-ink)
        score=material_error(offer)
        if score+.01<best:
            rows=model["splats"].copy()
            rows[i]={**row,"color":[*rgb,alpha]}
            model={**model,"splats":rows}
            best,frame=score,offer
    return model


def supporting_rows(model,target,points,box):
    dims=target.shape[1::-1]
    frame,changes=visible(model,dims)
    l,t,r,b=box
    yy,xx=np.ogrid[t:b,l:r]
    distances=[(xx+.5-x)**2+(yy+.5-y)**2 for x,y in points]
    near=np.minimum.reduce(distances)<max(10.,min(28.,np.linalg.norm(points[1]-points[2])*.55))**2
    difference=abs(frame[t:b,l:r,3]-target[t:b,l:r,3])*near
    offers=[]
    for i,(row,ch) in enumerate(zip(model["splats"],changes)):
        if ch is None or protected(row):
            continue
        (sy,sx),d=ch
        x,y=max(l,sx.start),max(t,sy.start)
        x1,y1=min(r,sx.stop),min(b,sy.stop)
        if x>=x1 or y>=y1:
            continue
        support=abs(d[y-sy.start:y1-sy.start,x-sx.start:x1-sx.start,3])
        merit=float((difference[y-t:y1-t,x-l:x1-l]*(support>.02)).sum())
        if merit>1.:
            offers.append((merit,i))
    return [i for _,i in sorted(offers,reverse=True)[:6]]


def smooth_colour_spots(model,target,tips,root,box,active):
    dims=target.shape[1::-1]
    l,t,r,b=box
    truth=target[t:b,l:r]
    ink=[]
    for apex,u,v in tips:
        pos=apex+.42*np.linalg.norm(apex-root)*(u+v)/np.linalg.norm(u+v)
        x,y=np.clip(pos.astype(int),[0,0],np.array(dims)-1)
        px=target[y,x]
        if px[3]>.95:
            ink.append(px[:3]/px[3])
    if not ink:
        return model
    flat=erode(truth[...,3]>.97,2)
    flat &= np.minimum.reduce([abs(truth[...,:3]-p).max(axis=2) for p in ink])<.055
    for axis in (0,1):
        jump=np.diff(truth[...,:3],axis=axis,prepend=np.take(truth[...,:3],[0],axis=axis))
        flat &= abs(jump).max(axis=2)<.025
    frame,changes=visible(model,dims)
    baseline=accuracy(frame,target)
    residual=abs(frame[t:b,l:r,:3]-truth[...,:3]).max(axis=2)
    spots=flat&(residual>.033)
    if not spots.any():
        return model
    weight=np.zeros(target.shape[:2],np.float32)
    weight[t:b,l:r]=flat*(~erode(~spots,1))*np.minimum(36.,650*residual)
    original_spot=float(baseline[t:b,l:r][spots].sum())
    score=original_spot
    radius=max(4.,min(10.,np.linalg.norm(tips[0][0]-tips[1][0])*.16))
    best=model
    foreign=[]
    for i,(row,ch) in enumerate(zip(model["splats"],changes)):
        if ch is None or protected(row) or row.get("kind","splat")!="splat" or i in active:
            continue
        (sy,sx),delta=ch
        merit=float((weight[sy,sx]*abs(delta[...,:3]).max(axis=2)).sum())
        if merit>.3:
            foreign.append((merit,i))
    indices=[i for _,i in sorted(foreign,reverse=True)[:2]]+active
    old_mask=frame[...,3]>.5
    source_mask=target[...,3]>.5
    for i in indices:
        row=model["splats"][i]
        if row.get("kind","splat")!="splat":
            continue
        trial=polish_row(model,target,i,box,[root,tips[0][0],tips[1][0]],radius,spot_weight=weight)
        if trial is model:
            continue
        drawn=compose(trial,*dims)
        error=accuracy(drawn,target)
        local=float(error[t:b,l:r][spots].sum())
        if (local<score and error.sum()<=baseline.sum() and
                np.count_nonzero((drawn[...,3]>.5)!=source_mask)<=np.count_nonzero(old_mask!=source_mask)):
            best,score=trial,local
    return best


def refine_notch(model,target,points,box,active,work,limits,prior):
    """Jointly align the two flanks and the broad controls visible beneath them."""
    dims=target.shape[1::-1]
    src_rows=model["splats"]
    focus_box=box
    l,t,r,b=box
    for i in active:
        (ys,xs),_=precise_patch(src_rows[i],dims)
        l,t,r,b=min(l,xs.start),min(t,ys.start),max(r,xs.stop),max(b,ys.stop)
    if (r-l)*(b-t)>80000 or not active:
        return model
    box=(l,t,r,b)
    local_dims=r-l,b-t
    rows,indices=[],[]
    for i,row in enumerate(src_rows):
        patch=precise_patch(row,dims)
        if patch is None:
            continue
        (ys,xs),_=patch
        if xs.stop<=l or xs.start>=r or ys.stop<=t or ys.start>=b:
            continue
        params=np.array(unpack_row(row,*dims))
        params[:2]-=(l,t)
        rows.append(pack_rows({"splats":[row]},params[None,:],*local_dims)["splats"][0])
        indices.append(i)
    fixed={j for j,i in enumerate(indices) if i not in active}
    truth=target[t:b,l:r]
    yy,xx=np.ogrid[t:b,l:r]
    separation=np.linalg.norm(points[1]-points[2])
    sigma=max(4.,min(12.,separation*.16))
    hot=[np.exp(-((xx+.5-x)**2+(yy+.5-y)**2)/(2*sigma**2)) for x,y in points]
    priority=(1+22*hot[0]+3*(hot[1]+hot[2])).astype(np.float32)
    fl,ft,fr,fb=focus_box
    far=(xx<fl)|(xx>=fr)|(yy<ft)|(yy>=fb)
    alpha=target[...,3]
    core,outside=erode(alpha>=.98,2),erode(alpha<.012,2)
    prev=compose(model,*dims)
    def cost(frame):
        local=frame[t:b,l:r]
        return float(((~far)*priority*(accuracy(local,truth)+abs(local[...,3]-truth[...,3]))).sum()
                     +3*(far*accuracy(local,prior[t:b,l:r])).sum())
    best,score=model,cost(prev)
    initial=contour_cost(prev,target,core,outside)
    seeds={"splats":rows,"background":model["background"]}
    bg=np.broadcast_to(model["background"],truth.shape).astype(np.float32).copy()
    # Large supporting shapes can also draw a different part of the sprite.
    # Pin their exposed pixels there to the pre-edit composition.
    training=truth.copy()
    training[far]=prior[t:b,l:r][far]
    priority[far]=5.
    offered=refine(seeds,encode(training),max(local_dims),185,work,rate=.84,aa=1.6,edge=.46,
                   priority=priority,frozen_rows=fixed,underpaint=bg,
                   movement=np.array([6.,6.,.32,.32,.29,2.2,2.2,.075,.075,.075,.08]))
    if len(offered["splats"])!=len(rows):
        return model
    offers={i:full_row(offered["splats"][j],box,dims) for j,i in enumerate(indices) if j not in fixed}
    remote=[]
    for i in offers:
        (ys,xs),_=precise_patch(src_rows[i],dims)
        if xs.start<fl or xs.stop>fr or ys.start<ft or ys.stop>fb:
            remote.append(i)
            offers[i]["color"]=src_rows[i]["color"]
    prior_error=accuracy(prior[t:b,l:r],truth)
    choices=[(tuple(offers),factor) for factor in (1.,.75,.50,.25)]
    choices.extend(((i,),1.) for i in active)
    for group,factor in choices:
        trial=best["splats"].copy()
        for i in group:
            trial[i]=offers[i]
            if i in remote and factor<1:
                p=np.asarray(unpack_row(src_rows[i],*dims))
                d=np.asarray(unpack_row(offers[i],*dims))-p
                trial[i]=pack_rows({"splats":[src_rows[i]]},(p+factor*d)[None,:],*dims)["splats"][0]
        candidate={**model,"splats":trial}
        frame=compose(candidate,*dims)
        stats=contour_cost(frame,target,core,outside)
        loss=cost(frame)
        outside_increase=accuracy(frame[t:b,l:r],truth)-prior_error
        if (loss<score and stats[0]<initial[0]+.001 and stats[1]<=limits[1]
                and stats[2]<=limits[2] and not np.any(far&(outside_increase>.085))):
            best,score=candidate,loss
    return best


def restore_paired_tips(model,source,budget,work):
    if budget>256 or source.getchannel("A").getextrema()[0]>=3:
        return model,{}
    target=reference(source,min(900,max(source.size)))
    dims=target.shape[1::-1]
    alpha=target[...,3]
    frame=compose(model,*dims)
    core,outside=erode(alpha>=.98,2),erode(alpha<.012,2)
    initial=score=contour_cost(frame,target,core,outside)
    accepted=[]
    for tips,root,lengths in silhouette_pairs(alpha):
        lost=[missing_depth(frame[...,3],tip,length) for tip,length in zip(tips,lengths)]
        separation=np.linalg.norm(tips[0][0]-tips[1][0])
        if max(lost)<max(3.,.13*separation):
            continue
        points=np.array([root,tips[0][0],tips[1][0]])
        box=junction_box(points,dims,min(70,max(8,lengths.max()*.60)))
        l,t,r,b=box
        if (r-l)*(b-t)>54000:
            continue
        proposal=model
        for j in np.argsort(lost)[::-1]:
            indices=row_candidates(proposal,target,tips[j],root,box)
            if indices:
                proposal=fit_tip(proposal,target,tips[j],root,box,indices)
        if proposal is model:
            continue
        active=supporting_rows(proposal,target,points,box)
        for i in active:
            proposal=polish_row(proposal,target,i,box,points,max(4.,min(10.,separation*.16)))
        proposal=refine_notch(proposal,target,points,box,active,work,initial,frame)
        proposal=settle_material(proposal,target,box,active)
        proposal=smooth_colour_spots(proposal,target,tips,root,box,active)
        drawn=compose(proposal,*dims)
        after=[missing_depth(drawn[...,3],tip,length) for tip,length in zip(tips,lengths)]
        stats=contour_cost(drawn,target,core,outside)
        if (max(after)<max(lost)*.60 and max(np.subtract(after,lost))<=1. and
                stats[0]<score[0] and stats[1]<=initial[1] and stats[2]<=initial[2]):
            model,score,frame=proposal,stats,drawn
            accepted.append({"box":list(box),"missing_before":lost,"missing_after":after})
    return model,{"size":list(dims),"accepted":accepted}
