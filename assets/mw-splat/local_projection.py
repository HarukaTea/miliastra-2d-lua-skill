# SPDX-License-Identifier: MPL-2.0
"""Jointly correct the native layers visible at a bad contour, gap or material region."""
import math

import numpy as np
from PIL import ImageFilter

from low_count import pack_rows, resize_field, unpack_row
from material_fidelity import EdgeCheck, MaterialCheck, material_regions
from micro_detail import edge_strength, scaled_view
from native_layers import compose, quantize
from outline_refine import BURR_THRESHOLD, ContourCheck, filtered
from ramp_refine import TEXTURE_OFFSET
from strict_native import rounded


def kernel_at(p,kind,x,y,scale):
    sx,sy=scale
    hx,hy=np.exp(p[2:4])*scale
    xx=x+.5-p[0]*sx
    yy=p[1]*sy-y-.5
    co,si=math.cos(p[4]),math.sin(p[4])
    u,v=co*xx+si*yy,-si*xx+co*yy
    if kind=="splat":
        rx,ry=np.array([hx,hy])*np.minimum(1.,np.exp(p[5:7])*np.array([sy/sx,1.]))
        a=np.sign(u)*np.maximum(0.,np.abs(u)-hx+rx)/max(rx,1e-7)-TEXTURE_OFFSET
        b=np.sign(v)*np.maximum(0.,np.abs(v)-hy+ry)/max(ry,1e-7)+TEXTURE_OFFSET
        z=np.maximum(0.,1-np.hypot(a,b))
        return (z*(.5+z*(1.5-z))*(np.abs(u)<=hx)*(np.abs(v)<=hy)).astype(np.float32)
    coverage=np.zeros_like(u)
    for dx in (-.375,-.125,.125,.375):
        for dy in (-.375,-.125,.125,.375):
            a=(u+dx*co+dy*si)/hx
            b=(v-dx*si+dy*co)/hy
            if kind=="rectangle":inside=(np.abs(a)<=1)&(np.abs(b)<=1)
            elif kind=="ellipse":inside=a*a+b*b<=1
            else:inside=(b>=-1)&(2*np.abs(a)<=1-b)
            coverage+=inside
    return coverage/16


def grey_matte(values):
    result=values.copy()
    result[...,:3]-=.5*values[...,3:]
    return result


class ProjectionFit:
    def __init__(self, reference, focus, width, preserve_detail):
        self.reference=reference
        self.h,self.w=reference.shape[:2]
        self.width=width or self.w
        self.preserve=preserve_detail
        self.contour=ContourCheck(reference,self.width)
        self.sizes=[(sw,max(1,round(sw*self.h/self.w))) for sw,_ in self.contour.views]
        self.material=MaterialCheck(reference)
        self.edges=EdgeCheck(reference,self.width)
        self.views=[]
        bounded=min(1.,192/max(self.w,self.h))
        size=max(2,round(self.w*bounded)),max(2,round(self.h*bounded))
        for dims in [size,*self.sizes]:
            if any(v[0]==dims for v in self.views):
                continue
            target=resize_field(reference,dims)
            priority=resize_field(focus[...,None],dims)[...,0]
            solid,flat,wash=material_regions(target)
            edge=EdgeCheck(reference,dims[0])
            # The fit's capped work views are at most 320 pixels wide. EdgeCheck
            # has its own bound, so map those masks back to this canvas.
            thin=resize_field(edge.thin[...,None].astype(np.float32),dims)[...,0]
            gaps=resize_field(edge.gaps[...,None].astype(np.float32),dims)[...,0]
            self.views.append((dims,target,.65+priority+2*edge_strength(target),solid,flat,wash,thin,gaps))

    def inspect(self, model):
        from display_polish import at_display_size
        images={dims:at_display_size(model,*dims) if dims in self.sizes else compose(model,*dims) for dims,*_ in self.views}
        preview=images.get((self.w,self.h))
        if preview is None:
            preview=compose(model,self.w,self.h)
        p=rounded(preview)
        saved,hot_saved=self.contour.measure(p,maps=True)
        direct,hot_direct=self.contour.measure(None,maps=True,draw_at=lambda sw:images[(sw,max(1,round(sw*self.h/self.w)))])
        material=self.material.measure(p)
        e=self.edges.measure(p)
        m={**material,**e}
        physical=(4*max(0.,m["holes_below_90pct"]-.010) + 2*max(0.,m["translucent_alpha_error"]-.042)
                 +2*max(0.,m["flat_color_error"]-.045)+2*max(0.,m["flat_roughness"]-.020)
                 +2.5*max(0.,.948-m["contour_f1"]))
        if self.preserve:
            physical+=1.6*max(0.,.81-m["thin_coverage"])+1.2*max(0.,.715-m["inner_line_recall"])+2*max(0.,m["gap_fill"]-.064)
        contours=hot_saved+hot_direct
        excess=sum(float(np.square(np.maximum(0.,hot-.105)).sum()) for hot in contours)
        peak=max(float(t.max()) for t in contours)
        merit=(.72*math.sqrt(excess)+.62*max(0.,peak-.105)+physical
               +.85*float(np.abs(p-self.reference).mean())+.07*(1-m["inner_line_recall"]))
        return merit,images,hot_saved,hot_direct,m

    def derivative_rows(self,model,params,state,iteration):
        _,images,hot_saved,hot_direct,metrics=state
        kinds=[r.get("kind","splat") for r in model["splats"]]
        tables=[]; influence=np.zeros(len(kinds))
        for dims,target,base,solid,flat,wash,thin,gaps in self.views:
            image=images[dims]
            hot=maxmap(hot_saved,dims)
            if dims in self.sizes:
                hot=np.maximum(hot,hot_direct[self.sizes.index(dims)])
            halo=filtered(hot,ImageFilter.MaxFilter(3))
            diff=grey_matte(target-image)
            problem=32*hot+8*halo
            problem+=5*solid*np.maximum(0.,target[...,3]-image[...,3]-.055)
            problem+=3*wash*np.abs(diff[...,3])+4*gaps*np.maximum(0.,-diff[...,3])
            problem+=3*thin*np.maximum(0.,diff[...,3])+flat*np.abs(diff[...,:3]).max(axis=2)
            hollow=solid & (image[...,3]<.945)
            if metrics["holes_below_90pct"]>.009:
                problem+=hollow*(1+14*np.maximum(0.,.945-image[...,3]))
            priority=problem+.16*base*np.max(np.abs(diff),axis=2)
            generator=np.random.default_rng(911+iteration)
            all_ids=np.arange(priority.size)
            active=all_ids[priority.ravel()>.002]
            if len(active)>1050:
                top=active[np.argpartition(priority.ravel()[active],-440)[-440:]]
                chance=.03+priority.ravel()[active]**.7
                diverse=generator.choice(active,680,replace=False,p=chance/chance.sum())
                active=np.union1d(top,diverse)
            if not len(active):continue
            fixed=generator.choice(all_ids,min(250,len(all_ids)),replace=False)
            indices=np.union1d(active,fixed)
            starts=[];ends=[];pair_weights=[]
            for axis,stride in ((0,dims[0]),(1,1)):
                a=all_ids.reshape(target.shape[:2])
                p,q=(a[:-1],a[1:]) if axis==0 else (a[:,:-1],a[:,1:])
                p,q=p.ravel(),q.ravel()
                flat_target=target.reshape(-1,4)
                jump=(flat_target[p,:3]-flat_target[q,:3])
                edge=np.max(np.abs(jump),axis=1)
                mask=(np.minimum(flat_target[p,3],flat_target[q,3])>.82)&(edge>.065)
                bad=np.abs(diff.reshape(-1,4)[p,:3]-diff.reshape(-1,4)[q,:3]).max(axis=1)
                selected=np.flatnonzero(mask)
                if len(selected)>210:
                    merit=bad[selected]+.05*edge[selected]
                    selected=selected[np.argpartition(merit,-210)[-210:]]
                if len(selected):
                    starts.extend(p[selected]);ends.extend(q[selected])
                    intensity=28. if self.preserve and metrics["inner_line_recall"]<.73 else 5.
                    pair_weights.extend(np.sqrt(1.+intensity*np.minimum(1.,3*edge[selected])))
            indices=np.union1d(indices,np.asarray(starts+ends,dtype=int))
            pairs=(np.searchsorted(indices,starts),np.searchsorted(indices,ends),np.asarray(pair_weights,np.float32))
            y,x=np.divmod(indices,dims[0])
            xy=(x.astype(np.float32),y.astype(np.float32))
            # Lua uses its width/aspect for geometry; only its destination has
            # an integer scanline count. Predict and differentiate the same edge.
            height=dims[0]/model["aspect_ratio"] if dims in self.sizes else dims[1]
            scale=np.array([dims[0]/self.w,height/self.h])
            k=np.stack([kernel_at(p,kind,*xy,scale) for p,kind in zip(params,kinds)])
            prefix=np.empty((len(k),len(x),4),np.float32)
            prefix[0]=model["background"]
            transmission=np.ones(k.shape,np.float32)
            for index,(row,kernel) in enumerate(zip(model["splats"],k)):
                color=np.asarray(row["color"])
                if index+1<len(k):
                    prefix[index+1]=prefix[index]+kernel[:,None]*(color-color[3]*prefix[index])
            for i in reversed(range(len(k)-1)):
                transmission[i]=transmission[i+1]*(1-model["splats"][i+1]["color"][3]*k[i+1])
            colors=np.c_[params[:,7:10],np.ones(len(params))]
            effect=grey_matte(colors[:,None,:]-prefix)*transmission[...,None]
            visible=k*params[:,10,None]*np.max(np.abs(effect),axis=2)
            influence+=np.sum(visible*(problem[y,x]**2+.08*priority[y,x]),axis=1)
            common=base[y,x]+2*flat[y,x]+5*wash[y,x]
            rgb_w=common + 15*problem[y,x]
            alpha_w=1.2*common+28*problem[y,x]+4*solid[y,x]+12*wash[y,x]+18*(gaps[y,x]+thin[y,x])
            if metrics["holes_below_90pct"]>.009:
                alpha_w+=150*hollow[y,x]
            weights=np.sqrt(np.column_stack((rgb_w,rgb_w,rgb_w,alpha_w))).astype(np.float32)
            tables.append((xy,scale,k,transmission,effect,weights,diff[y,x],pairs))
        chosen=np.argsort(-influence)[:min(9,len(params))]
        return tables,chosen[influence[chosen]>1e-8],kinds

    def move(self,model,state,iteration):
        params=np.array([unpack_row(r,self.w,self.h) for r in model["splats"]])
        tables,active,kinds=self.derivative_rows(model,params,state,iteration)
        if not len(active):return
        unit=self.w/self.width
        columns=[]
        for i in active:
            extent=np.exp(params[i,2:4])
            scales=[.78*unit,.78*unit,min(.22,1.4*unit/extent[0]),min(.22,1.4*unit/extent[1]),
                    min(.15,1.0*unit/extent.max()),.27,.27,.065,.065,.065,.085]
            for j in range(11):
                if j in (5,6) and kinds[i]!="splat":continue
                columns.append((i,j,scales[j]))
        matrix=[];desired=[]
        for xy,scale,masks,transmission,effect,weights,residual,pairs in tables:
            vectors=np.empty((len(xy[0]),4,len(columns)),dtype=np.float32)
            for k,(i,j,amount) in enumerate(columns):
                if j<7:
                    epsilon=.36 if kinds[i]!="splat" else .25
                    up=params[i].copy();down=params[i].copy()
                    up[j]+=epsilon*amount;down[j]-=epsilon*amount
                    if j in (5,6):up[j]=min(0.,up[j]);down[j]=min(0.,down[j])
                    dk=(kernel_at(up,kinds[i],*xy,scale)-kernel_at(down,kinds[i],*xy,scale))/(2*epsilon)
                    vec=dk[:,None]*params[i,10]*effect[i]
                elif j<10:
                    vec=np.zeros_like(residual)
                    vec[:,j-7]=masks[i]*transmission[i]*params[i,10]*amount
                else:vec=masks[i,:,None]*effect[i]*amount
                vectors[:,:,k]=vec
            p,q,weights_pair=pairs
            if len(p):
                pair_jac=(vectors[p,:3]-vectors[q,:3])*weights_pair[:,None,None]
                matrix.append(pair_jac.reshape(-1,len(columns)))
                desired.append(((residual[p,:3]-residual[q,:3])*weights_pair[:,None]).ravel())
            matrix.append((vectors*weights[...,None]).reshape(-1,len(columns)))
            desired.append((residual*weights).ravel())
        jac=np.concatenate(matrix)
        target=np.concatenate(desired)
        gram=jac.T@jac
        damping=.04 if iteration<5 else .10
        gram.flat[::len(columns)+1]+=damping*np.diag(gram)+.035
        step=np.linalg.solve(gram,jac.T@target)
        change=np.zeros_like(params)
        for delta,(i,j,scale) in zip(np.clip(step,-1.5,1.5),columns):
            change[i,j]=delta*scale
        for fraction in (1.,.54,1.4,.26):
            moved=params+fraction*change
            moved[:,2:4]=np.clip(moved[:,2:4],math.log(.18),math.log(3*max(self.w,self.h)))
            moved[:,5:7]=np.clip(moved[:,5:7],math.log(.012),0.)
            moved[:,7:]=np.clip(moved[:,7:],0.,1.)
            yield quantize(pack_rows(model,moved,self.w,self.h))

    def refine(self,initial,steps=10):
        model=quantize(initial)
        if not model["splats"]:return
        current=self.inspect(model)
        stalls=0
        for step in range(steps):
            best=current;winner=None
            for proposal in self.move(model,current,step):
                state=self.inspect(proposal)
                if state[0]<best[0]-1.e-5:
                    best,winner=state,proposal
            if winner is None:
                stalls+=1
                if stalls>=3:break
            else:
                stalls=0;model,current=winner,best
                yield model
                if all(float(h.max())<=BURR_THRESHOLD for h in current[2]+current[3]) and current[0]<.035:
                    break


def maxmap(maps,dims):
    return np.maximum.reduce([resize_field(hot[...,None],dims)[...,0] for hot in maps])
