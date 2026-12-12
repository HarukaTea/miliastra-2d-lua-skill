# SPDX-License-Identifier: MPL-2.0
"""Fit flat native UI shapes alongside soft splats. One row is one image control."""
import math

import numpy as np

from joint_refine import fitted_colors
from low_count import (ink_patch, paint_structure, removal_order, resize_field, shape_row,
                       train_stack, unpack_row, without)
from material_fidelity import EdgeCheck, MaterialCheck, material_regions
from micro_detail import edge_strength
from ramp_refine import encode


IDS = {"rectangle":100001, "ellipse":100002, "triangle":100003, "splat":106057}


def solid_row(kind, x, y, ex, ey, angle, dims):
    w,h = dims
    return {"kind":kind, "pos":[x/w,1-y/h], "size":[2*ex/w,2*ey/h], "scale":[1.,1.],
            "rot":float(angle)}


def native_options(geometry,dims):
    x,y,ex,ey,a,soft = geometry
    yield solid_row("ellipse",x,y,ex,ey,a,dims)
    yield solid_row("rectangle",x,y,ex*.91,ey*.91,a,dims)
    yield solid_row("triangle",x,y,ey*1.21,ex,a-math.pi/2,dims)
    yield solid_row("triangle",x,y,ey*1.21,ex,a+math.pi/2,dims)
    # The same bank can retain a soft edge or an original wash.
    yield shape_row(geometry,dims)


def precise_patch(row,dims):
    patch = ink_patch(row,dims)
    kind = row.get("kind","splat")
    if patch is None or kind=="splat":
        return patch
    area,approx = patch
    ys,xs = area
    w,h = dims
    hx,hy = np.array(row["size"])*row["scale"]*np.array(dims)*.5
    xx = np.arange(xs.start,xs.stop,dtype=np.float32)[None,:]+.5-row["pos"][0]*w
    yy = (1-row["pos"][1])*h-np.arange(ys.start,ys.stop,dtype=np.float32)[:,None]-.5
    co,si = math.cos(row["rot"]),math.sin(row["rot"])
    u,v = co*xx+si*yy,-si*xx+co*yy
    covered = np.zeros(approx.shape,dtype=np.float32)
    for x in (-.375,-.125,.125,.375):
        for y in (-.375,-.125,.125,.375):
            a,b = (u+x*co+y*si)/hx,(v-x*si+y*co)/hy
            if kind=="rectangle":
                covered += (np.abs(a)<=1)&(np.abs(b)<=1)
            elif kind=="ellipse":
                covered += a*a+b*b<=1
            else:
                covered += (b>=-1)&(2*np.abs(a)<=1-b)
    return area,covered/16


def byte_color(premult):
    color = np.asarray(premult)
    alpha = float(color[3])
    return np.rint(255*np.clip([*(color[:3]/max(1.e-9,alpha)),alpha],0,1)).astype(int)


def quantize(ir):
    def tint(values):
        c = byte_color(values)/255
        return [*(c[:3]*c[3]),c[3]]
    return {**ir,"background":tint(ir["background"]),
            "splats":[{**r,"color":tint(r["color"])} for r in ir["splats"] if byte_color(r["color"])[3]]}


def compose(ir,width,height):
    canvas = np.empty((height,width,4),dtype=np.float32)
    canvas[:] = ir["background"]
    for row in ir["splats"]:
        patch = precise_patch(row,(width,height))
        if patch is None:
            continue
        area,k = patch
        color=np.array(row["color"],dtype=np.float32)
        canvas[area] += k[...,None]*(color-color[3]*canvas[area])
    return canvas


def refit_colors(ir,reference,focus):
    """Solve all visible ink colours together, including flat-region gradient errors."""
    h,w = reference.shape[:2]
    scale = min(1.,168/max(h,w))
    dims = max(2,round(w*scale)),max(2,round(h*scale))
    target = resize_field(reference,dims)
    priority = resize_field(focus[...,None],dims)[...,0]
    height,width = target.shape[:2]
    rows = ir["splats"]
    basis = np.zeros((height,width,len(rows)),dtype=np.float32)
    transit = np.ones((height,width),dtype=np.float32)
    for i in reversed(range(len(rows))):
        row=rows[i]
        patch=precise_patch(row,dims)
        if patch is None:
            continue
        area,kernel=patch
        a = row["color"][3]*kernel
        basis[area+(i,)] = a*transit[area]
        transit[area] *= 1-a
    bg=np.array(ir["background"])
    alpha=1-transit*(1-bg[3])
    desired=(target[...,:3]+.5*(alpha-target[...,3])[...,None]-transit[...,None]*bg[:3]).astype(np.float32)
    solid,flat,_ = material_regions(target)
    weights=(1+2*priority)*(.6+.9*solid+2.8*flat+1.25*np.minimum(1,edge_strength(target)*4))
    # Scale the normal equations, then use box-constrained coordinate descent
    # to prevent impossible or out-of-gamut inks on partly occluded strokes.
    n=len(rows)
    def equations(matrix,wanted,wt):
        a=matrix.reshape(-1,n)
        weighted=a*wt.reshape(-1,1)
        return weighted.T@a, weighted.T@wanted.reshape(-1,3)
    matrix,rhs=equations(basis,desired,weights)
    for axis in (0,1):
        pair=(flat[:-1]&flat[1:]) if axis==0 else (flat[:,:-1]&flat[:,1:])
        g,b=equations(np.diff(basis,axis=axis),np.diff(desired,axis=axis),.7+5.*pair)
        matrix+=g
        rhs+=b
    original=np.array([np.array(r["color"][:3])/max(r["color"][3],1.e-8) for r in rows])
    ridge=1.e-5*(1+np.diag(matrix))
    matrix=matrix.astype(np.float64)+np.diag(ridge)
    rhs=rhs+ridge[:,None]*original
    colors=np.clip(np.linalg.solve(matrix,rhs),0,1)
    for _ in range(14):
        move=0.
        for i in range(n):
            candidate=np.clip(colors[i]+(rhs[i]-matrix[i]@colors)/matrix[i,i],0,1)
            move=max(move,float(np.abs(colors[i]-candidate).max()))
            colors[i]=candidate
        if move<1.e-5:
            break
    return {**ir,"splats":[{**row,"color":[*(rgb*row["color"][3]),row["color"][3]]}
                            for row,rgb in zip(rows,colors)]}


def replace_brushes(ir,reference,focus):
    """Try a flat silhouette or point for each footprint while respecting draw order."""
    h,w=reference.shape[:2]
    scale=min(1.,132/max(w,h))
    dims=max(2,round(w*scale)),max(2,round(h*scale))
    target=resize_field(reference,dims)
    priority=resize_field(focus[...,None],dims)[...,0]
    solid,flat,_=material_regions(target)
    weight=(1+2*priority)*(1+2.2*np.minimum(1,edge_strength(target)*5)+1.9*flat)
    rows=list(ir["splats"])
    canvas=compose(ir,*dims)
    prefix=np.empty_like(target)
    prefix[:]=ir["background"]
    transit=np.ones(target.shape[:2],dtype=np.float32)
    tails=[None]*len(rows)
    for i in reversed(range(len(rows))):
        tails[i]=transit.copy()
        patch=precise_patch(rows[i],dims)
        if patch is not None:
            area,k=patch
            transit[area]*=1-rows[i]["color"][3]*k
    for i,row in enumerate(rows):
        p=unpack_row(row,*dims)
        ex,ey=np.exp(p[2:4])
        sx,sy=np.exp(p[5:7])
        ex,ey=ex*(1-.39*sx),ey*(1-.39*sy)
        choices=[row]
        for factor in (.91,1.10):
            g=(p[0],p[1],ex*factor,ey*factor,p[4],.35)
            choices.extend(list(native_options(g,dims))[:4])
            choices.extend([solid_row("triangle",p[0],p[1],ex*factor,ey*factor*1.17,
                                      p[4]+turn,dims) for turn in (0,math.pi)])
        patches=[precise_patch(option,dims) for option in choices]
        bounds=[a for a in patches if a is not None]
        if not bounds:
            continue
        t=min(q[0][0].start for q in bounds); b=max(q[0][0].stop for q in bounds)
        l=min(q[0][1].start for q in bounds); r=max(q[0][1].stop for q in bounds)
        roi=np.s_[t:b,l:r]
        def kernel(patch):
            values=np.zeros((b-t,r-l),dtype=np.float32)
            if patch is not None:
                (yy,xx),sub=patch
                values[yy.start-t:yy.stop-t,xx.start-l:xx.stop-l]=sub
            return values
        old=np.array(row["color"],dtype=np.float32)
        under=prefix[roi]
        tail=tails[i][roi]
        initial=kernel(patches[0])
        base=canvas[roi]-tail[...,None]*initial[...,None]*(old-old[3]*under)
        desired=target[roi]-base
        ww=weight[roi]
        def cost(pixels):
            diff=pixels-target[roi]
            return np.sum(ww*(np.square(diff[...,:3]).sum(axis=2)+(2.2+solid[roi])*diff[...,3]**2))
        best_value=cost(canvas[roi])
        best_row,best_mask,best_color=row,initial,old
        for option,patch in zip(choices,patches):
            if patch is None:
                continue
            mask=kernel(patch)
            through=tail*mask
            for color in fitted_colors(through,under,desired,ww,old):
                pixels=base+through[...,None]*(color-color[3]*under)
                value=cost(pixels)
                if value<best_value:
                    best_value,best_row,best_mask,best_color=value,option,mask,color
        rows[i]={**best_row,"color":best_color.tolist()}
        contribution=best_mask[...,None]*(best_color-best_color[3]*under)
        canvas[roi]=base+tail[...,None]*contribution
        under+=contribution
    return {**ir,"splats":rows}


def native_admissible(m,old,support):
    if (m["contour_f1"]+.006<old["contour_f1"] or m["inner_line_recall"]+.009<old["inner_line_recall"]
        or m["thin_coverage"]+.01<old["thin_coverage"]):
        return False
    for key,group,tolerance in (("opaque_shortfall","opaque_pixels",.0013),("holes_below_90pct","opaque_pixels",.002),
              ("flat_roughness","flat_pixels",.0012),("flat_color_error","flat_pixels",.0022),
              ("translucent_alpha_error","translucent_pixels",.0025)):
        if support[group] and (m[key]-old[key])*min(1,support[group]/32)>tolerance:
            return False
    return (m["edge_error"]<=old["edge_error"]+.001 and
            m["gap_fill"]<=old["gap_fill"]+.008 and m["alpha_spill"]<=old["alpha_spill"]+.0015)


def quality(m):
    return (m["score"]+.26*(1-m["contour_f1"])+.18*(1-m["inner_line_recall"])+.24*(1-m["thin_coverage"])+
            .28*m["gap_fill"]+.55*m["opaque_shortfall"]+.29*m["holes_below_90pct"]+
            .45*m["flat_roughness"]+.23*m["flat_color_error"])


def native_report(model,stats,first,support,method):
    bg_cost=int(byte_color(model["background"])[3]>0)
    types={kind:sum(row.get("kind","splat")==kind for row in model["splats"]) for kind in IDS}
    review=[]
    for key,minimum in (("contour_f1",.94),("inner_line_recall",.70),("thin_coverage",.80)):
        if stats[key]<minimum:
            review.append(key)
    for key,maximum,group in (("holes_below_90pct",.015,"opaque_pixels"),("flat_roughness",.025,"flat_pixels"),
                               ("flat_color_error",.055,"flat_pixels"),
                               ("translucent_alpha_error",.05,"translucent_pixels")):
        if support[group]>=16 and stats[key]>maximum:
            review.append(key)
    if stats["gap_fill"]>.075:
        review.append("gap_fill")
    return {"method":method,"controls":len(model["splats"])+bg_cost,"kinds":types,"background_controls":bg_cost,
            "before":first,"after":stats,"pixel_support":support,"review":review}


def required_fidelity(review, preserve_detail):
    required={"holes_below_90pct","flat_roughness","flat_color_error","translucent_alpha_error","contour_f1"}
    if preserve_detail:
        required.update(("thin_coverage","inner_line_recall","gap_fill"))
    return [flag for flag in review if flag in required]


def assess_native(model,w,h,materials,edges,measure):
    model=quantize(model)
    image=compose(model,w,h)
    encoded=np.asarray(encode(image),dtype=np.float32)/255
    encoded[...,:3]*=encoded[...,3:]
    return model,image,{**measure(encoded),**materials.measure(encoded),**edges.measure(encoded)}


def make_native(ir,reference,focus,display_width,preserve_inner,measure,budget,*,edge_candidates=None):
    h,w=reference.shape[:2]
    materials=MaterialCheck(reference)
    edges=EdgeCheck(reference,display_width)
    bg_cost=int(byte_color(ir["background"])[3]>0)
    cap=budget-bg_cost
    if cap<0:
        raise ValueError("Background exceeds the native control budget")
    base=quantize(ir)
    if len(base["splats"])>cap:
        base=without(base,removal_order(base,reference,focus)[:len(base["splats"])-cap])
    def assess(model):
        return assess_native(model,w,h,materials,edges,measure)
    first=assess(base)
    if edge_candidates is not None:
        edge_candidates.append(("native_base",first[0]))
    best=(*first,"splat")
    alternatives=[]
    support=materials.support()
    def admissible(m,old):
        return native_admissible(m,old,support)
    def consider(model,name,compact=False):
        nonlocal best
        candidate,image,m=assess(model)
        n=len(candidate["splats"])
        if n>cap or not admissible(m,first[2]) or m["score"]>first[2]["score"]+.001:
            return
        if compact and (not admissible(m,unpruned[2]) or quality(m)>quality(unpruned[2])+.004):
            return
        if edge_candidates is not None:
            edge_candidates.append((name,candidate))
        if not compact:
            alternatives.append((candidate,m,name))
        if ((compact and n<len(best[0]["splats"])) or
            ((not compact or n==len(best[0]["splats"])) and quality(m)<quality(best[2]))):
            best=(candidate,image,m,name)
    def optimize(model,name,steps,compact=False):
        if not model["splats"]:
            return
        consider(model,name,compact)
        final=model
        for _,final in train_stack(model,reference,focus,display_width,preserve_inner,steps):
            consider(final,name,compact)
        consider(refit_colors(final,reference,focus),name,compact)
    if base["splats"] and cap<=64:
        from hollow_stroke import hollow_candidates
        for hollow in hollow_candidates(base,reference,display_width,cap):
            if edge_candidates is not None:
                edge_candidates.append(("hollow_strokes",hollow))
            consider(hollow,"hollow_strokes")
        optimize(replace_brushes(base,reference,focus),"mixed_refit",118)
        count=len(base["splats"])
        from flat_seed import region_seed
        flat=region_seed(base,reference,focus,count)
        if flat:
            optimize(flat,"flat_regions",110)
            # Preserve the inexpensive outline/fill structure and spend spare
            # layers on genuine detail that the component palette cannot express.
            retained=flat["splats"][:max(1,min(len(flat["splats"]),round(count*.64)))]
            if len(retained)<count:
                filled=paint_structure(base,reference,focus,count-len(retained),retained,native_options)
                optimize(filled,"flat_with_detail",112)
        if 2<=count<=32:
            fresh=paint_structure(base,reference,focus,count,shape_options=native_options)
            optimize(fresh,"mixed_structure",145)
        if count>=4:
            from stroke_seed import traced_seed
            traced=traced_seed(base,reference,focus,count)
            if traced is not None:
                optimize(traced,"traced_strokes",150)
        if count>=4:
            recycled=max(1,round(.26*count))
            initial=best[0]
            kept=without(initial,removal_order(initial,reference,focus)[:recycled])["splats"]
            mixed=paint_structure(initial,reference,focus,recycled,kept,native_options)
            optimize(mixed,"mixed_replacement",99)
        unpruned=best
        for model,m,name in alternatives:
            if (len(model["splats"])<len(best[0]["splats"]) and quality(m)<=quality(unpruned[2])+.004
                    and admissible(m,unpruned[2]) and m["score"]<=unpruned[2]["score"]+.002):
                best=(model,compose(model,w,h),m,name)
        compact_base=best[0]
        count=len(compact_base["splats"])
        if count>=2:
            order=removal_order(compact_base,reference,focus)
            for cut in sorted({1,max(1,round(count*.12)),max(1,round(count*.25))},reverse=True):
                compact=without(compact_base,order[:cut])
                optimize(compact,"compact_native",74,True)
                if len(best[0]["splats"])<count:
                    break
    model,image,stats,method=best
    return model,image,native_report(model,stats,first[2],support,method)


def lua_module(ir):
    # The same D.rect contract is used by the existing Miliastra drawing pool.
    # Positions below use a top-left origin. Uniform scale preserves rotation.
    rows=[]
    def emit(row):
        color="".join(f"{v:02X}" for v in byte_color(row["color"]))
        values=[IDS[row.get("kind","splat")],row["pos"][0],1-row["pos"][1],*row["size"],
                -math.degrees(row["rot"]),*row["scale"]]
        rows.append("    {"+",".join(format(v,".10g") for v in values)+', "#'+color+'"},')
    if byte_color(ir["background"])[3]:
        emit({"kind":"rectangle","pos":[.5,.5],"size":[1,1],"scale":[1,1],"rot":0,"color":ir["background"]})
    for row in ir["splats"]:
        emit(row)
    return "\n".join(["local layers = {",*rows,"}",f"local aspect = {ir['aspect_ratio']:.12g}",
        "return function(D, left, top, width)","    local height = width / aspect",
        "    for _, p in ipairs(layers) do",
        "        D.rect(left + p[2]*width, top + p[3]*height, p[4]*width, p[5]*height,",
        "               p[9], p[6], p[1], p[7], p[8], height)","    end","end",""])
