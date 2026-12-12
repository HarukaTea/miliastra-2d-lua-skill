# SPDX-License-Identifier: MPL-2.0
"""Fit the painted planes of a disconnected opaque component with its existing layer count."""
import math
import numpy as np

from contour_exchange import sampled_coverage
from island_budget import FragmentLayout
from low_count import unpack_row
from micro_detail import scaled_view
from native_layers import solid_row, quantize


def planes(ys, xs, source):
    """Separate two genuinely different paints along the dominant RGB direction."""
    rgb=source[ys,xs,:3]/source[ys,xs,3:]
    _,axes=np.linalg.eigh(np.cov(rgb.T))
    projection=rgb@axes[:,-1]
    a,b=np.quantile(projection,[.12,.88])
    if b-a<.065:return []
    for _ in range(6):
        half=projection>(a+b)*.5
        if min(half.sum(),(~half).sum())<3:return []
        a,b=projection[~half].mean(),projection[half].mean()
    if np.linalg.norm(rgb[half].mean(axis=0)-rgb[~half].mean(axis=0))<.085:return []
    return [(ys,xs),(ys[half],xs[half]),(ys[~half],xs[~half])]


def geometries(regions,dims,seed):
    """Propose solids and paired native triangles spanning a painted ridge."""
    rows=[];known={};pairs=[]
    def add(row):
        signature=(row.get("kind","splat"),*(round(float(v),6) for v in
                       (*row["pos"],*row["size"],*row["scale"],row["rot"],row["color"][3])))
        if signature not in known:
            known[signature]=len(rows);rows.append(row)
        return known[signature]
    initial=tuple(add(row) for row in seed)
    for y,x in regions:
        xy=np.column_stack((x+.5,y+.5))
        center=xy-xy.mean(axis=0);_,axes=np.linalg.eigh(center.T@center)
        pca=math.atan2(axes[1,1],axes[0,1])
        angles=[0.,math.pi/2,pca,pca+math.pi/2]
        for theta in tuple(angles):
            u=xy@np.array([math.cos(theta),math.sin(theta)])
            left,right=np.quantile(u,[.10,.90])
            chord=xy[u>=right].mean(axis=0)-xy[u<=left].mean(axis=0)
            if np.linalg.norm(chord)>2:angles.append(math.atan2(chord[1],chord[0]))
        for phi in dict.fromkeys(round((z+math.pi/2)%math.pi-math.pi/2,3) for z in angles):
            co,si=math.cos(phi),math.sin(phi)
            u=xy@np.array([co,si]);v=xy@np.array([-si,co])
            pad=.43*(abs(co)+abs(si))
            l,r=u.min()-pad,u.max()+pad;t,b=v.min()-pad,v.max()+pad
            mid=.5*(l+r)
            def shape(kind,uc,vc,ex,ey,angle):
                return add({**solid_row(kind,uc*co-vc*si,uc*si+vc*co,ex,ey,angle,dims),"color":[.5,.5,.5,1.]})
            for shrink in (.88,1.):
                for kind in ("ellipse","rectangle","triangle"):
                    shape(kind,mid,(t+b)*.5,(r-l)*.5*shrink,(b-t)*.5*shrink,-phi)
                shape("triangle",mid,(t+b)*.5,(r-l)*.5*shrink,(b-t)*.5*shrink,math.pi-phi)
            left=u<=np.quantile(u,.09);right=u>=np.quantile(u,.91)
            ridge=.5*(v[left].mean()+v[right].mean())
            if min(ridge-t,b-ridge)<.60:continue
            for overlap in (.12,.52):
                upper=shape("triangle",mid,(t+ridge+overlap)*.5,(r-l)*.50,(ridge+overlap-t)*.5,-phi)
                lower=shape("triangle",mid,(b+ridge-overlap)*.5,(r-l)*.50,(b-ridge+overlap)*.5,math.pi-phi)
                pairs.append((upper,lower))
    return rows,initial,list(dict.fromkeys(pairs))


class PlaneFit:
    def __init__(self,source,width,region,rows,aspect):
        h,w=source.shape[:2];y,x=region
        target=np.zeros_like(source);target[y,x]=source[y,x]
        self.rows=rows
        params=np.asarray([unpack_row(r,w,h) for r in rows])
        kinds=np.array([r.get("kind","splat") for r in rows])
        masks=[];refs=[];weights=[];front=[];back=[];edge_weights=[]
        offset=0
        for sw in dict.fromkeys((w,width,2*width)):
            view=target if sw==w else scaled_view(target,sw)
            scale=sw/w
            l=max(0,math.floor((x.min()-4)*scale)-2);r=min(sw,math.ceil((x.max()+5)*scale)+2)
            t=max(0,math.floor((y.min()-4)*scale)-2);b=min(view.shape[0],math.ceil((y.max()+5)*scale)+2)
            yy,xx=np.mgrid[t:b,l:r]
            k=sampled_coverage(params,kinds,xx.ravel(),yy.ravel(),(scale,sw/aspect/h))
            masks.append(k*params[:,10,None].astype(np.float32))
            ref=view[t:b,l:r].copy();alpha=ref[...,3]
            wt=(1.2+.55*(alpha>.10)+1.5*(alpha>.97))/(scale*scale)
            ref[...,:3]-=.5*alpha[...,None];refs.append(ref.reshape(-1,4));weights.append(wt.ravel())
            ids=np.arange((b-t)*(r-l)).reshape(alpha.shape)+offset;offset+=ids.size
            for stride in (1,2):
                for axis in (0,1):
                    hi=[slice(None)]*2;lo=hi.copy();hi[axis]=slice(stride,None);lo[axis]=slice(None,-stride)
                    hi,lo=tuple(hi),tuple(lo)
                    jump=np.max(abs(ref[hi][...,:3]-ref[lo][...,:3]),axis=2)
                    inside=(np.minimum(alpha[hi],alpha[lo])>.94)&(jump>.045)
                    if inside.any():
                        front.extend(ids[hi][inside]);back.extend(ids[lo][inside])
                        edge_weights.extend((1.8+3.5*jump[inside])/(scale*scale))
        self.k=np.concatenate(masks,axis=1)
        ref=np.concatenate(refs)
        self.alpha=ref[:,3];self.weight=np.concatenate(weights).astype(np.float32)
        self.front=np.asarray(front,dtype=int);self.back=np.asarray(back,dtype=int)
        delta=ref[self.front,:3]-ref[self.back,:3]
        self.rgb=np.concatenate((ref[:,:3],delta))
        self.weights=np.r_[self.weight,np.asarray(edge_weights,np.float32)]
        self.rgb_weighted=self.rgb*self.weights[:,None]
        rgb=source[y,x,:3]/source[y,x,3:]
        self.tint_min=np.maximum(-.5,rgb.min(axis=0)-.51)
        self.tint_max=np.minimum(.5,rgb.max(axis=0)-.49)
        self.cache={}
        self.coverage_change={}

    def evaluate(self,order):
        if order in self.cache:return self.cache[order]
        k=self.k[list(order)]
        basis=k.copy();tr=np.ones_like(self.alpha)
        for i in range(len(k)-1,-1,-1):
            basis[i]*=tr
            tr*=1-k[i]
        a=1-tr
        diff=a-self.alpha
        # The two sides of an internal colour break are both opaque; slightly
        # darker paint cannot conceal a missing base or a transparent crack.
        core=np.maximum(0.,.955-a)*(self.alpha>=.985)
        loss=np.sum(self.weight*(1.55*diff*diff+4.5*core*core))
        self.coverage_change[order]=float(np.sum(self.weight*(a-self.base_alpha)**2))
        design=np.concatenate((basis,basis[:,self.front]-basis[:,self.back]),axis=1)
        gram=(design*self.weights)@design.T
        rhs=design@self.rgb_weighted
        gram.flat[::len(k)+1]+=.001
        pigment=np.clip(np.linalg.solve(gram,rhs),self.tint_min,self.tint_max)
        # Resolve the few bounded variables without allowing invisible layers
        # to generate extreme compensating colours.
        if len(k)>1:
            for j in range(len(k)):
                pigment[j]=np.clip(pigment[j]+(rhs[j]-gram[j]@pigment)/gram[j,j],self.tint_min,self.tint_max)
        loss+=np.sum(pigment*(gram@pigment-2*rhs))
        answer=float(loss),pigment+.5
        self.cache[order]=answer
        return answer

    def candidate_stacks(self,initial,pairs):
        def score(order):return self.evaluate(order)[0]
        self.base_alpha=1-np.prod(1-self.k[list(initial)],axis=0)
        n=len(initial);seeds={initial}
        # Paired triangles are evaluated together since either half alone can
        # lose to the solid ellipse that currently occupies the whole facet.
        if n>=2:
            for pair in pairs:
                for j in range(n-1):seeds.add((*initial[:j],*pair,*initial[j+2:]))
        top=sorted(seeds,key=score)[:2]
        seeds.update(top)
        singles=range(len(self.rows))
        for _ in range(2):
            changed=False
            for i in range(n):
                options={(*order[:i],j,*order[i+1:]) for order in top for j in singles if j not in order or order[i]==j}
                improved=sorted(options,key=score)[:2]
                if score(improved[0])<score(top[0])-.0001:changed=True
                top=improved
                seeds.update(top)
            if not changed:break
        # Geometry that looks best only in isolation can close a gap next to
        # another fragment. Also keep fine changes near the accepted silhouette.
        choices=list(self.cache)
        ranked={}
        for price in (0.,2.,9.,36.,140.):
            best=sorted(choices,key=lambda s:score(s)+price*self.coverage_change[s])
            distinct=set()
            for stack in best:
                colors=self.evaluate(stack)[1]
                stamp=(round(score(stack),2),round(self.coverage_change[stack],2),
                       tuple(np.round(colors.mean(axis=0)*128).astype(int)))
                if stamp in distinct:continue
                distinct.add(stamp)
                ranked.setdefault(stack,len(distinct))
                if len(distinct)>=15:break
        return sorted(ranked,key=lambda s:(ranked[s],score(s)))+[initial]

    def paint(self,order,part):
        _,colors=self.evaluate(order)
        result=[]
        for i,c in zip(order,colors):
            row=self.rows[i];alpha=row["color"][3]
            result.append({**row,"part":part,"color":[*(np.round(c*255)/255*alpha),alpha]})
        return result


def polish_facets(model,state,review,layout=None):
    layout=layout or FragmentLayout.detect(review.target,review.width)
    if layout is None:return model,state,0
    start=state;moves=0
    for part,(ys,xs) in enumerate(layout.regions,1):
        slots=[i for i,r in enumerate(model["splats"]) if r.get("part")==part]
        if not (1<=len(slots)<=5) or len(xs)<9:continue
        regions=planes(ys,xs,review.target)
        if not regions:continue
        rows,initial,pairs=geometries(regions,(review.w,review.h),[model["splats"][i] for i in slots])
        fit=PlaneFit(review.target,review.width,(ys,xs),rows,model["aspect_ratio"])
        for stack in fit.candidate_stacks(initial,pairs):
            copy=list(model["splats"])
            for slot,row in zip(slots,fit.paint(stack,part)):copy[slot]=row
            candidate=quantize({**model,"splats":copy})
            check=review.inspect(candidate)
            if not review.comparable(check,start) or not layout.measure(candidate)["passed"]:continue
            if np.sum(check["mattes"])>=np.sum(state["mattes"])-.00001:continue
            model,state=candidate,check;moves+=1
            break
    return model,state,moves


def paint_distance(ref,img):
    """RGB jump error across opaque source boundaries, ignoring the outer silhouette."""
    target=ref[...,:3]-.5*ref[...,3:];drawn=img[...,:3]-.5*img[...,3:]
    alpha=ref[...,3];total=0.;count=0
    for stride in (1,2):
        for axis in (0,1):
            hi=[slice(None)]*2;lo=hi.copy();hi[axis]=slice(stride,None);lo[axis]=slice(None,-stride)
            hi,lo=tuple(hi),tuple(lo);jump=target[hi]-target[lo]
            ok=(np.minimum(alpha[hi],alpha[lo])>.97)&(np.max(abs(jump),axis=2)>.08)
            if ok.any():
                total+=float(np.abs((drawn[hi]-drawn[lo]-jump)[ok]).sum())
                count+=3*int(ok.sum())
    return total/max(1,count)


def paint_errors(review,state):
    return np.array([paint_distance(ref,state["frames"][sw]) for sw,ref in review.references.items()])


def allocate_facet(model,state,review,layout,ceiling):
    """Price removing one existing layer against adding an interior plane elsewhere."""
    owners=[row.get("part",0) for row in model["splats"]]
    spans=[owner for i,owner in enumerate(owners) if i==0 or owner!=owners[i-1]]
    if len(spans)!=len(set(spans)):return model,state,0
    original=state;before=paint_errors(review,state);moves=0
    for _ in range(3):
        donors=[];receivers=[]
        for part,(ys,xs) in enumerate(layout.regions,1):
            ids=[i for i,r in enumerate(model["splats"]) if r.get("part")==part]
            if not 1<=len(ids)<=5:continue
            sub=[model["splats"][i] for i in ids]
            regions=planes(ys,xs,review.target) if len(xs)>=9 else []
            rows,seed,_=geometries(regions,(review.w,review.h),sub)
            fit=PlaneFit(review.target,review.width,(ys,xs),rows,model["aspect_ratio"])
            fit.base_alpha=1-np.prod(1-fit.k[list(seed)],axis=0)
            cost=fit.evaluate(seed)[0]
            if len(seed)>1:
                for j in range(len(seed)):
                    short=seed[:j]+seed[j+1:]
                    penalty=fit.evaluate(short)[0]-cost+3*fit.coverage_change[short]
                    donors.append((penalty,part,fit.paint(short,part)))
            if not regions:continue
            options=[(*seed,j) for j in range(len(seed),len(rows))]
            for o in options:fit.evaluate(o)
            chosen=set()
            for price in (0.,5.,45.,240.):
                seen=set()
                for o in sorted(options,key=lambda s:fit.evaluate(s)[0]+price*fit.coverage_change[s]):
                    stamp=round(fit.evaluate(o)[0],2),round(fit.coverage_change[o],2)
                    if stamp in seen:continue
                    seen.add(stamp)
                    if o not in chosen:
                        chosen.add(o)
                        gain=cost-fit.evaluate(o)[0]-2*fit.coverage_change[o]
                        if gain>.02:receivers.append((gain,part,fit.paint(o,part)))
                    if len(seen)==3:break
        if len(model["splats"])<ceiling:donors=[(0,None,[])]
        else:donors=sorted(donors,key=lambda q:q[0])[:5]
        swaps=sorted(((g-loss,r,a,d,b) for g,r,a in receivers for loss,d,b in donors if d!=r and g>max(.02,loss)),
                     key=lambda q:-q[0])
        candidates=[];tracks={}
        for change in swaps:
            g,r,_,d,_=change;key=(r,d)
            if tracks.get(key,0)>=4:continue
            tracks[key]=tracks.get(key,0)+1;candidates.append(change)
        best=None
        for _,receiver,added,donor,reduced in candidates[:36]:
            replacements={receiver:added}
            if donor is not None:replacements[donor]=reduced
            rebuilt=[]
            for row in model["splats"]:
                owner=row.get("part",0)
                if owner in replacements:
                    rebuilt.extend(replacements[owner]);replacements[owner]=[]
                else:rebuilt.append(row)
            candidate=quantize({**model,"splats":rebuilt})
            check=review.inspect(candidate)
            if not review.comparable(check,original) or not layout.measure(candidate)["passed"]:continue
            errors=paint_errors(review,check)
            if np.any(errors>before+.001) or np.mean(errors)>=np.mean(before)-.0004:continue
            rank=float(np.mean(errors)+.6*np.mean(check["mattes"]))
            if best is None or rank<best[0]:best=rank,candidate,check,errors
        if best is None:break
        _,model,state,before=best;moves+=1
    return model,state,moves
