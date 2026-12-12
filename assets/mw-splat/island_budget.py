# SPDX-License-Identifier: MPL-2.0
"""Fit disconnected opaque fragments independently and allocate their native layers by measured error."""
import math
from types import SimpleNamespace

import numpy as np

from contour_exchange import sampled_coverage
from flat_seed import components
from low_count import shape_row, unpack_row
from material_fidelity import erode
from micro_detail import scaled_view
from native_layers import precise_patch,solid_row


class FragmentLayout:
    def __init__(self,source,width,regions):
        h,w=source.shape[:2]
        self.regions=regions
        self.views=[]
        for sw in dict.fromkeys((w,width or w,2*(width or w))):
            frame=source if sw==w else scaled_view(source,sw)
            groups=regions if sw==w else list(components(frame[...,3]>.5,2))
            self.views.append((sw,frame.shape[0],groups))

    @classmethod
    def detect(cls,source,width):
        alpha=source[...,3]
        solid=alpha>.5
        if not solid.any() or solid.mean()>.40 or np.count_nonzero((alpha>.02)&(alpha<.98))>.035*solid.sum():
            return None
        regions=sorted(components(solid,1),key=lambda pair:(-len(pair[0]),int(pair[0].min()),int(pair[1].min())))
        if not 2<=len(regions)<=24 or any(len(y)<2 for y,x in regions):
            return None
        return cls(source,width,regions)

    def measure(self,model):
        from display_polish import at_display_size
        results=[]
        for width,height,expected in self.views:
            screen=at_display_size(model,width,height)
            actual=list(components(screen[...,3]>.5,2))
            drawn=np.zeros(screen.shape[:2],np.int32)
            for i,coords in enumerate(actual,1):
                drawn[coords]=i
            matched=[];overlaps=[]
            for region in expected:
                votes=np.bincount(drawn[region],minlength=len(actual)+1)[1:]
                if not len(votes):
                    overlaps.append(0.)
                    continue
                j=int(votes.argmax())
                overlaps.append(float(votes[j])/len(region[0]))
                if overlaps[-1]>=.5:
                    matched.append(j)
            verified=len(set(matched))
            results.append({"width":width,"source":len(expected),"drawn":len(actual),"matched":verified,
                            "minimum_coverage":min(overlaps,default=1.),
                            "passed":verified==len(expected)==len(actual)})
        return {"passed":all(v["passed"] for v in results),"views":results}


def mask_groups(ys, xs, source):
    xy=np.column_stack((xs,ys)).astype(float)
    centred=xy-xy.mean(axis=0)
    _,axes=np.linalg.eigh(centred.T@centred)
    groups=[np.ones(len(xs),bool)]
    for axis in (centred@axes[:,1],centred@axes[:,0],xs,ys):
        lo,mid,hi=np.quantile(axis,(.33,.5,.67))
        groups.extend([axis<=lo,axis>=hi,axis<=mid,axis>=mid])
    rgb=source[ys,xs,:3]
    for field in (rgb@np.array([.22,.66,.12]),rgb[:,0]-rgb[:,1]):
        if np.ptp(field)>.045:
            lo,hi=np.quantile(field,(.33,.67))
            groups.extend([field<=lo,field>=hi])
    seen=set()
    for mask in groups:
        key=np.packbits(mask).tobytes()
        if key not in seen and mask.sum()>=2:
            seen.add(key)
            yield ys[mask],xs[mask]


def region_bank(ys, xs, source, dims):
    rows=[];origin=[];seen=set()
    for group,(y,x) in enumerate(mask_groups(ys,xs,source)):
        dx,dy=x-x.mean(),y-y.mean()
        pca=.5*math.atan2(2*np.sum(dx*dy),np.sum(dx*dx-dy*dy))
        angles=(0,pca,-math.pi/4,math.pi/4,pca+.21,pca-.21) if group==0 else (0,pca)
        rgb=source[y,x,:3]/np.maximum(source[y,x,3:],.001)
        color=[*np.mean(rgb,axis=0).clip(0,1),1.]
        for angle in sorted(set(round(a,5) for a in angles)):
            c,s=math.cos(angle),math.sin(angle)
            u,v=(x+.5)*c+(y+.5)*s,-(x+.5)*s+(y+.5)*c
            margin=.45*(abs(c)+abs(s))
            ex,ey=np.ptp(u)*.5+margin,np.ptp(v)*.5+margin
            uc,vc=(u.min()+u.max())*.5,(v.min()+v.max())*.5
            cx,cy=uc*c-vc*s,uc*s+vc*c
            for factor in ((.84,1.,1.12) if not group else (.93,1.06)):
                a,b=ex*factor,ey*factor
                proposals=[solid_row("rectangle",cx,cy,a,b,-angle,dims),
                           solid_row("ellipse",cx,cy,a,b,-angle,dims),
                           shape_row((cx,cy,a,b,-angle,.53),dims)]
                for turn in (0.,math.pi,.5*math.pi,-.5*math.pi):
                    major,minor=(b,a) if abs(abs(turn)-.5*math.pi)<.001 else (a,b)
                    proposals.append(solid_row("triangle",cx,cy,major*1.07,minor*1.07,-angle+turn,dims))
                for row in proposals:
                    signature=(row.get("kind","splat"),*(round(float(v),5) for v in
                               [*row["pos"],*row["size"],*row["scale"],row["rot"],*color[:3]]))
                    if signature in seen:
                        continue
                    seen.add(signature);origin.append(group);rows.append({**row,"color":color})
    return rows,np.array(origin)


def curves(ys,xs,source,display,budget,aspect,warm,gaps,foreground):
    h,w=source.shape[:2]
    rows,groups=region_bank(ys,xs,source,(w,h))
    first_warm=len(rows)
    for r in warm:
        rows.append(r)
    groups=np.r_[groups,np.repeat(1000,len(warm))]
    target=np.zeros_like(source);target[ys,xs]=source[ys,xs]
    params=np.asarray([unpack_row(r,w,h) for r in rows])
    kinds=np.asarray([r.get("kind","splat") for r in rows])
    pigments=np.asarray([r["color"] for r in rows],np.float32)
    pigments[:,:3]-=.5*pigments[:,3:]
    colours=np.array([1.,1.,1.,3.8],np.float32)
    kernels=[];weights=[];fields=[]
    for width,importance in ((w,1.05),(display,1.4),(2*display,1.)):
        frame=target if width==w else scaled_view(target,width)
        height=frame.shape[0]
        scale=width/w
        x0,x1=max(0,math.floor((xs.min()-6)*scale)-3),min(width,math.ceil((xs.max()+7)*scale)+3)
        y0,y1=max(0,math.floor((ys.min()-6)*scale)-3),min(height,math.ceil((ys.max()+7)*scale)+3)
        y,x=np.mgrid[y0:y1,x0:x1];x=x.ravel();y=y.ravel()
        k=sampled_coverage(params,kinds,x,y,(scale,width/aspect/h))
        ref=frame[y,x].copy();a=ref[:,3]
        core=erode(frame[...,3]>=.98)[y,x]
        wt=((.85+3.*(a>.04)+1.2*a+13*gaps[width][y,x]) if foreground else
            (1.+2.5*(a<.008)))+4.3*core
        wt*=importance/(scale*scale)
        ref[:,:3]-=.5*a[:,None]
        kernels.append(k);weights.append(wt);fields.append(ref)
    k=np.concatenate(kernels,axis=1)
    weight=np.concatenate(weights).astype(np.float32)
    ref=np.concatenate(fields)
    k2=k*k
    pigment_power=np.square(pigments)@colours
    energy=(k2@weight)*pigment_power
    initial=float(np.sum(ref*ref*weight[:,None]*colours))
    solo=2*((k@(ref*(weight[:,None]*colours)))*pigments).sum(axis=1)-energy
    # Keep alternative strokes within every subregion, including the small
    # highlights whose gain cannot compete with a first whole-island fill.
    ids=[]
    for group in np.unique(groups):
        opts=np.flatnonzero(groups==group)
        ids.extend(opts if group==1000 else opts[np.argsort(-solo[opts])[:(32 if group==0 else 12)]])
    ids=np.asarray(ids)
    k,k2,pigments,pigment_power,energy=k[ids],k2[ids],pigments[ids],pigment_power[ids],energy[ids]
    alphas=pigments[:,3]
    warmids=np.flatnonzero(ids>=first_warm)
    empty=np.zeros_like(ref)
    beam=[(initial,(),empty)]
    best=[]
    for count in range(1,budget+1):
        nominees=[]
        for cost,stack,canvas in beam:
            residual=(ref-canvas)*(weight[:,None]*colours)
            gap=1-canvas[:,3]
            over=(2*((k@residual)*pigments).sum(axis=1)-2*alphas*(k@np.sum(residual*canvas,axis=1))-energy
                  +2*alphas*((k2@(canvas*(weight[:,None]*colours)))*pigments).sum(axis=1)
                  -alphas**2*(k2@(weight*np.sum(np.square(canvas)*colours,axis=1))))
            under=2*((k@(residual*gap[:,None]))*pigments).sum(axis=1)-(k2@(weight*gap*gap))*pigment_power
            for gains,below in ((over,False),(under,True)):
                if stack:
                    gains[list(stack)]=-np.inf
                for index in np.argsort(-gains)[:5]:
                    gain=float(gains[index])
                    if gain<=1.e-5:
                        break
                    order=(index,*stack) if below else (*stack,index)
                    nominees.append((cost-gain,order,canvas,index,below))
        if not nominees:
            break
        beam=[];seen=set()
        for cost,stack,previous,i,below in sorted(nominees,key=lambda entry:entry[0]):
            signature=(round(cost,5),tuple(sorted(stack)))
            if signature in seen:
                continue
            seen.add(signature)
            stroke=pigments[i]*(1-previous[:,3:]) if below else pigments[i]-alphas[i]*previous
            frame=previous+k[i,:,None]*stroke
            beam.append((cost,stack,frame))
            if len(beam)==4:
                break
        if count<=len(warmids):
            order=tuple(warmids[:count])
            frame=empty.copy()
            for i in order:
                frame+=k[i,:,None]*(pigments[i]-alphas[i]*frame)
            cost=float(np.sum((ref-frame)**2*weight[:,None]*colours))
            beam.append((cost,order,frame))
            beam.sort(key=lambda item:item[0])
        cost,stack,_=beam[0]
        best.append((cost,[rows[ids[i]] for i in stack]))
    return best


def fit_fragments(template,source,display,cap,layout=None,*,foreground=False):
    a=source[...,3];body=a>.5
    layout=layout or FragmentLayout.detect(source,display)
    if layout is None:
        return None
    regions=layout.regions
    if len(regions)>cap:
        return None
    display=display or source.shape[1]
    largest_scale=max(1.,(2*display/source.shape[1])**2)
    if any((np.ptp(y)+13)*(np.ptp(x)+13)*largest_scale>6500 for y,x in regions):
        return None
    # Each cost is measured in whole-image pixel units, so that increments
    # on two independent regions can be compared directly at the same size.
    local_cap=min(14,cap-len(regions)+1,3+2*cap//len(regions))
    h,w=body.shape
    labels=np.zeros(body.shape,np.int32)
    for i,coord in enumerate(regions,1):
        labels[coord]=i
    warm=[[] for _ in regions]
    for row in template["splats"] if foreground else ():
        patch=precise_patch(row,(w,h))
        if patch is None:
            continue
        area,k=patch
        coverage=np.bincount(labels[area].ravel(),weights=k.ravel(),minlength=len(regions)+1)
        owner=int(coverage[1:].argmax())
        if coverage[owner+1]>.23*k.sum():
            warm[owner].append(row)
    gaps={}
    from outline_refine import filtered
    from PIL import ImageFilter
    for sw in {w,display,2*display}:
        full=source if w==sw else scaled_view(source,sw)
        alpha=full[...,3];neighbours=np.zeros(alpha.shape,np.int16)
        for y,x in components(alpha>.5,2):
            on=np.zeros_like(alpha);on[y,x]=1.
            neighbours+=filtered(on,ImageFilter.MaxFilter(5))>0
        gaps[sw]=(neighbours>1)&(alpha<.47)
    tables=[curves(y,x,source,display,local_cap,template["aspect_ratio"],prior,gaps,foreground)
            for (y,x),prior in zip(regions,warm)]
    plans={0:(0.,[])}
    for table in tables:
        options={}
        for used,(cost,counts) in plans.items():
            for count,(increment,_) in enumerate(table,1):
                n=used+count
                if n<=cap and (n not in options or cost+increment<options[n][0]):
                    options[n]=(cost+increment,[*counts,count])
        plans=options
    if not plans:
        return None
    _,allocation=min(plans.values(),key=lambda entry:entry[0])
    rows=[];regions_info=[]
    for i,((y,x),count,table) in enumerate(zip(regions,allocation,tables),1):
        start=len(rows)+1
        labels[y,x]=i
        rows.extend({**row,"part":i} for row in table[count-1][1])
        regions_info.append({"id":i,"pixels":len(y),"bounds":[int(x.min()),int(y.min()),int(x.max()+1),int(y.max()+1)],
                             "controls":count,"tested_control_counts":len(table),
                             "draw_indices":list(range(start,len(rows)+1))})
    return {**template,"background":[0.,0.,0.,0.],"splats":rows},regions_info,labels


def fragment_candidate(model, pixels, stats, target, focus, width, preserve, measure, cap, display,layout,*,foreground=False):
    from contour_exchange import exchange_contours
    from display_polish import at_display_size
    from export_contour import exported_contour
    from material_fidelity import EdgeCheck, MaterialCheck
    from native_layers import assess_native, native_report, required_fidelity
    from strict_native import matte_error, rounded
    fit=fit_fragments(model,target,width,cap,layout,foreground=foreground)
    if fit is None:
        return None
    ir,regions,labels=fit
    h,w=target.shape[:2]
    mats=MaterialCheck(target);edges=EdgeCheck(target,width)
    ir,frame,metrics=assess_native(ir,w,h,mats,edges,measure)
    seed=native_report(ir,metrics,stats["before"],mats.support(),"fragment_budget")
    seed["outline"]={"after":exported_contour(target,rounded(frame),width)}
    ir,frame,result=exchange_contours(ir,frame,seed,target,focus,width,preserve,measure,budget=cap,
                                      parts=SimpleNamespace(labels=labels,dims=(w,h)))
    after=result["after"]
    saved=exported_contour(target,rounded(frame),width)
    direct=display.measure(ir)
    marks=[v[k] for v in (saved,direct) for k in ("burr_regions","burr_regions_2x")]
    ref=scaled_view(target,edges.width)
    old_mae=matte_error(ref,scaled_view(rounded(pixels),edges.width))
    mae=matte_error(ref,scaled_view(rounded(frame),edges.width))
    def display_error(candidate):
        values=[]
        for sw in (width or w,2*(width or w)):
            reference=scaled_view(target,sw)
            values.append(matte_error(reference,at_display_size(candidate,sw,reference.shape[0])))
        return float(np.mean(values))
    direct_mae=display_error(ir)
    previous_mae=display_error(model)
    eligible=(not any(marks) and not required_fidelity(result["review"],preserve) and
              direct_mae<=previous_mae+max(.008,.17*previous_mae) and
              after["contour_f1"]>=min(.97,stats["after"]["contour_f1"]-.022))
    if not eligible or not layout.measure(ir)["passed"]:
        return None
    for part in regions:
        part["draw_indices"]=[i+1 for i,row in enumerate(ir["splats"]) if row.get("part")==part["id"]]
        part["controls"]=len(part["draw_indices"])
        part.update(retained=0,awarded=part["controls"])
    shared=[i+1 for i,row in enumerate(ir["splats"]) if not row.get("part")]
    regions.insert(0,{"id":0,"pixels":0,"bounds":None,"controls":len(shared),"draw_indices":shared,
                      "retained":0,"awarded":len(shared)})
    before=[v[k] for v in (exported_contour(target,rounded(pixels),width),display.measure(model))
            for k in ("burr_regions","burr_regions_2x")]
    if (not any(before) and not required_fidelity(stats["review"],preserve)
        and (result["controls"]>stats["controls"] or mae>old_mae
             or after["score"]>stats["after"]["score"])):
        return None
    result={**result,"method":"fragment_budget","outline":{"before":stats["outline"]["after"],"after":saved,"changed":1}}
    info={"backend":"opaque_components","working_size":[w,h],"region_count":len(regions)-1,"ceiling":cap,
          "selected":True,"parts":regions,"candidate":{"burr_regions":marks,"issues":[],"two_matte_mae":mae,
          "score":after["score"],"controls":result["controls"],"seam_error":0.,"direct_two_matte_mae":direct_mae},
          "before":{"burr_regions":before,"issues":required_fidelity(stats["review"],preserve),"two_matte_mae":old_mae,
                    "score":stats["after"]["score"],"controls":stats["controls"],"seam_error":0.,"direct_two_matte_mae":previous_mae}}
    return ir,frame,result,info
