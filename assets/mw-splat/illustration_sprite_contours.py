# SPDX-License-Identifier: MPL-2.0
"""Re-fit visible sprite contours in their actual layer order at a fixed budget."""
import math
import numpy as np

from illustration_contours import traces
from illustration_fit import compose, precise_patch, reference, refine, search_row, visible
from illustration_hybrid import protected
from illustration_regions import full_row
from illustration_small_accents import accuracy
from low_count import pack_rows, unpack_row
from material_fidelity import erode
from native_layers import quantize, solid_row
from ramp_refine import encode


def choose_layers(model, target):
    dims = target.shape[1::-1]
    frame, changes = visible(model, dims)
    outline = abs(frame[..., 3] - target[..., 3])
    color_error = np.max(abs(frame[..., :3] - target[..., :3]), axis=2)
    edges, marks = [], []
    for index, (row, change) in enumerate(zip(model["splats"], changes)):
        if protected(row) or change is None:
            continue
        area, delta = change
        h, w = delta.shape[:2]
        if min(h, w) < 4 or w*h > .28*target.shape[0]*target.shape[1]:
            continue
        da = abs(delta[..., 3])
        compact = max(h,w)<.095*max(dims)
        if compact and row.get("kind")=="triangle" and np.max(da)<.15:
            continue
        influence = da > .05
        # Weight with a short halo so a shape is also responsible for the
        # source coverage it should have painted just outside its current tip.
        halo = ~erode(~influence, 2)
        edge = float((outline[area] * halo).sum())
        if edge > 2.5 and influence.sum() > 5:
            edges.append((edge, index))
        pigment = np.max(abs(delta[..., :3]), axis=2)
        vivid = (pigment > .20) & (da < .18) & (target[area][..., 3] > .94)
        if 5 <= vivid.sum() <= max(25, .01*target.shape[0]*target.shape[1]):
            band = ~erode(~vivid, 3)
            ex,ey = np.asarray(row["size"])*row["scale"]*np.array(dims)
            slender = min(10,max(ex,ey)/max(1,min(ex,ey)))
            merit = float((color_error[area] * band).sum() * np.quantile(pigment[vivid], .7)**2
                          * slender/math.sqrt(max(1,band.sum())))
            if merit > .05:
                marks.append((merit, index))
    outline_order = [i for _, i in sorted(edges, reverse=True)[:9]]
    detail_order = [i for _, i in sorted(marks, reverse=True)[:4]]
    return list(dict.fromkeys(detail_order[:1]+outline_order[:1]+detail_order[1:]+outline_order[1:]))


def layer_fields(model, index, box, dims):
    l, t, r, b = box
    shape = (b-t, r-l, 4)
    under = np.broadcast_to(model["background"], shape).astype(np.float32).copy()
    over = np.zeros(shape, np.float32)
    for j, row in enumerate(model["splats"]):
        if j == index:
            continue
        patch = precise_patch(row, dims)
        if patch is None:
            continue
        (ys, xs), coverage = patch
        y0, y1 = max(t, ys.start), min(b, ys.stop)
        x0, x1 = max(l, xs.start), min(r, xs.stop)
        if x0 >= x1 or y0 >= y1:
            continue
        part = (under if j < index else over)[y0-t:y1-t, x0-l:x1-l]
        ink = np.asarray(row["color"], np.float32)
        mask = coverage[y0-ys.start:y1-ys.start, x0-xs.start:x1-xs.start]
        part += mask[..., None]*(ink-ink[3]*part)
    return under, over


def contour_seeds(row, dims):
    yield [row]
    x,y,lx,ly,angle,*_ = unpack_row(row,*dims)
    hx,hy = math.exp(lx), math.exp(ly)
    if hx < hy:
        hx,hy,angle = hy,hx,angle+math.pi/2
    unit = np.array([math.cos(angle),-math.sin(angle)])
    center = np.array([x,y])
    def shape(kind, shift, ex, ey):
        return {**solid_row(kind,*(center+unit*shift),ex,ey,angle,dims),"color":row["color"]}
    yield [shape("ellipse",0,hx,hy)]
    if row.get("kind")=="triangle":
        yield [row,shape("ellipse",0,hx*.66,hy*.64)]
    else:
        for sign in (-1.,1.):
            yield [shape("rectangle",-sign*hx*.18,hx*.82,hy*.96),
                   shape("ellipse",sign*hx*.58,hx*.45,hy)]


def corner_bank(truth,row,work):
    """Native isosceles triangles with their apex on a measured pigment corner."""
    alpha = truth[...,3]
    pigment = np.array(row["color"][:3])/row["color"][3]
    distance = np.max(abs(truth[...,:3]-alpha[...,None]*pigment),axis=2)
    fields = (np.minimum(alpha-.6,.13-distance),np.minimum(alpha-.8,distance-.15))
    bank = []
    for field,arc,closed in ((f,a,c) for f in fields for a,c in traces(f,0.)):
        if len(arc)<15:
            continue
        for step in (5,11):
            if len(arc)<=2*step:
                continue
            for i in range(0 if closed else step,len(arc) if closed else len(arc)-step,2):
                tip = arc[i]
                u,v = arc[(i-step)%len(arc)]-tip,arc[(i+step)%len(arc)]-tip
                u,v = u/max(.01,np.linalg.norm(u)),v/max(.01,np.linalg.norm(v))
                cosine = float(u@v)
                if not -.65<cosine<.97:
                    continue
                bisector = u+v
                bisector /= np.linalg.norm(bisector)
                x,y = np.clip((tip+bisector*3).astype(int),[0,0],np.array(alpha.shape[::-1])-1)
                if field[y,x]<=0:
                    continue
                slope = math.sqrt((1-cosine)/(1+cosine))
                angle = math.atan2(bisector[0],bisector[1])
                for length in (step*2.,step*4.,step*7.,step*10.):
                    mid = tip+bisector*(length*.5)
                    bank.append((2,*mid,length*slope,length*.5,angle,1.))
    path = work/"pigment-corners.txt"
    np.savetxt(path,bank,fmt="%.7g")
    return path


def local_options(model, index, target, work):
    dims = target.shape[1::-1]
    row = model["splats"][index]
    (ys, xs), _ = precise_patch(row, dims)
    geometry = unpack_row(row,*dims)
    radii = np.exp(geometry[2:4])
    try_corner = (radii.max()>2.1*radii.min() and radii.max()>10 and row["color"][3]>.8)
    pad = max(5, round((.34 if try_corner else .14)*max(ys.stop-ys.start, xs.stop-xs.start)))
    box = (max(0, xs.start-pad), max(0, ys.start-pad),
           min(dims[0], xs.stop+pad), min(dims[1], ys.stop+pad))
    l, t, r, b = box
    # Very broad coats are fitted earlier. Bound the native search work here.
    if (r-l)*(b-t)>54000:
        return
    local_dims = r-l,b-t
    truth = target[t:b, l:r]
    under, over = layer_fields(model, index, box, dims)
    transit = 1-over[..., 3]
    # Final pixel = fixed overpaint + transmittance * adjustable layers.
    # Undo that affine transform and weight by transmittance squared so
    # hidden portions of an outline do not drag its visible end away.
    desired = (truth-over)/np.maximum(transit[...,None],.005)
    source = encode(np.clip(desired,0,1))
    priority = np.ascontiguousarray(transit**2)
    params = np.asarray(unpack_row(row,*dims))
    params[:2] -= (l,t)
    local_row = pack_rows({"splats":[row]},params[None,:],*local_dims)["splats"][0]
    movement = np.array([8,8,.60,.60,.55,4.,4.,.11,.11,.11,.05])
    if try_corner and r-l<220 and b-t<190:
        bank = corner_bank(truth,row,work)
        blank = over+transit[...,None]*under
        result = search_row(under,truth-blank,transit,np.ones_like(transit),work,
                            2501,420,bank,contained=True,allowed=4)
        if result is not None:
            first = result[1]
            yield [full_row(first,box,dims)]
            canvas = under.copy()
            a,k = precise_patch(first,local_dims)
            color = np.array(first["color"],np.float32)
            canvas[a] += k[...,None]*(color-color[3]*canvas[a])
            second = search_row(canvas,truth-over-transit[...,None]*canvas,transit,
                                np.ones_like(transit),work,3727,320,bank,contained=True,allowed=6)
            if second is not None:
                yield [full_row(q,box,dims) for q in (first,second[1])]
    for group in contour_seeds(local_row,local_dims):
        local = {"background":[0.,0.,0.,0.],"splats":group}
        revised = refine(local,source,max(local_dims),85,work,rate=.79,aa=1.8,edge=.32,
                         underpaint=under,priority=priority,movement=movement)
        yield [full_row(q,box,dims) for q in revised["splats"]]


def donor_choices(model, index, target):
    dims = target.shape[1::-1]
    frame, changes = visible(model,dims)
    costs = []
    for j,(row,change) in enumerate(zip(model["splats"],changes)):
        if j==index or protected(row):
            continue
        if change is None:
            cost = 0.
        else:
            a,d = change
            # Do not trade away a distinct pigment or uncover a solid patch.
            remaining = frame[a]-d
            contrast = abs(d[...,:3]-.5*d[...,3:]).max(axis=2)
            loss_change = accuracy(remaining,target[a])-accuracy(frame[a],target[a])
            if np.any((target[a][...,3]>.97) & (((contrast>.15)&(loss_change>.14)) |
                      ((frame[a][...,3]>=.90) & (remaining[...,3]<.78)))):
                continue
            cost = float((accuracy(frame[a]-d,target[a])-accuracy(frame[a],target[a])).sum())
        costs.append((cost,j))
    return [j for _,j in sorted(costs)[:4]]


def contour_cost(frame,target,core,outside):
    error = accuracy(frame,target)
    alpha = frame[...,3]
    return (float(error.sum()),int(np.sum(core & (alpha<.90))),
            int(np.sum(outside & (alpha>.10))),float(np.abs(alpha-target[...,3]).sum()))


def connected_corner(canvas,truth,edge,bank):
    """Close a missing colour notch by extending the adjoining solid pigment."""
    h,w = edge.shape
    if not bank.stat().st_size:
        return None
    seeds = np.unique(np.round(np.loadtxt(bank,ndmin=2),3),axis=0)
    if len(seeds)>1600:
        seeds = seeds[np.linspace(0,len(seeds)-1,1600,dtype=int)]
    best,gain = None,.2
    for _,cx,cy,hx,hy,angle,_ in seeds:
        tip_axis = np.array([-math.sin(angle),-math.cos(angle)])
        sample = np.array([cx,cy])+tip_axis*(hy-min(5.,hy*.55))
        x,y = np.clip(sample.astype(int),[0,0],[w-1,h-1])
        if truth[y,x,3]<.97:
            continue
        rgb = truth[y,x,:3]/truth[y,x,3]
        row = {**solid_row("triangle",cx,cy,hx,hy,angle,(w,h)),"color":[*rgb,1.]}
        patch = precise_patch(row,(w,h))
        if patch is None:
            continue
        a,k = patch
        old,tar = canvas[a],truth[a]
        painted = k>.5
        similar = abs(tar[...,:3]-rgb).max(axis=2)<.075
        matches = abs(old[...,:3]-rgb).max(axis=2)<.075
        added = (painted & similar & ~matches).sum()
        joined = (painted & similar & matches).sum()
        if (added<3 or joined<max(3,.28*added) or
                np.any(painted & (tar[...,3]<.9))):
            continue
        trial = old+k[...,None]*(np.asarray(row["color"],np.float32)-old)
        benefit = float(((accuracy(old,tar)-accuracy(trial,tar))*(1+2.5*edge[a])).sum())
        # An edge cutting through a flat source is visible even when the
        # triangle has a good mean colour. Measure also across its boundary.
        flat = 1-edge[a]
        for axis in (0,1):
            src = np.diff(tar[...,:3],axis=axis)
            before = abs(np.diff(old[...,:3],axis=axis)-src).mean(axis=2)
            after = abs(np.diff(trial[...,:3],axis=axis)-src).mean(axis=2)
            benefit += 2.4*float(((before-after)*np.take(flat,range(1,flat.shape[axis]),axis=axis)).sum())
        if benefit>gain:
            best,gain = row,benefit
    return best


def polish_junction(model,source,target,anchor,work,core,outside,limits,close_corner=True):
    """Align adjoining paints at one junction, keeping the remaining stack fixed."""
    dims = target.shape[1::-1]
    x,y,lx,ly,*_ = unpack_row(anchor,*dims)
    radius = math.exp(max(lx,ly))
    if radius<7 or radius>95:
        return model
    box = (max(0,int(x-radius*1.55)),max(0,int(y-radius*1.28)),
           min(dims[0],math.ceil(x+radius*1.55)),min(dims[1],math.ceil(y+radius*1.28)))
    l,t,r,b = box
    local_dims = r-l,b-t
    truth = target[t:b,l:r]
    rgb = truth[...,:3]
    gradient = np.zeros(truth.shape[:2],np.float32)
    for axis in (0,1):
        diff = np.diff(rgb,axis=axis,prepend=np.take(rgb,[0],axis=axis))
        gradient = np.maximum(gradient,abs(diff).max(axis=2))
    interior = erode(truth[...,3]>.96,2)
    edge = (~erode(~((gradient>.065)&interior),2)).astype(np.float32)
    if edge.sum()<14:
        return model
    frame,changes = visible(model,dims)
    context,indices,active = [],[],[]
    for i,(row,change) in enumerate(zip(model["splats"],changes)):
        if change is None:
            continue
        (ys,xs),delta = change
        u,v = max(l,xs.start),max(t,ys.start)
        right,bottom = min(r,xs.stop),min(b,ys.stop)
        if right<=u or bottom<=v:
            continue
        part = delta[v-ys.start:bottom-ys.start,u-xs.start:right-xs.start]
        score = float((abs(part[...,:3]).max(axis=2)*edge[v-t:bottom-t,u-l:right-l]).sum())
        params = np.asarray(unpack_row(row,*dims))
        params[:2] -= (l,t)
        if (not protected(row) and score>2 and
                abs(part).sum()>.32*abs(delta).sum()):
            active.append((score,len(context)))
        indices.append(i)
        context.append(pack_rows({"splats":[row]},params[None,:],*local_dims)["splats"][0])
    active = {i for _,i in sorted(active,reverse=True)[:8]}
    if len(active)<2:
        return model
    frozen = set(range(len(context)))-active
    bg = model["background"]
    base = np.broadcast_to(bg,truth.shape).astype(np.float32).copy()
    start = contour_cost(frame,target,core,outside)
    old_local = float((accuracy(frame[t:b,l:r],truth)*(1+1.8*edge)).sum())
    best,best_value = model,old_local
    source_crop = source.crop(box) if source.size==dims else encode(truth)
    for sharpen in (False,True):
        seeds = list(context)
        if sharpen:
            for i in active:
                row = seeds[i]
                if row.get("kind","splat")=="splat":
                    params = np.array(unpack_row(row,*local_dims))
                    params[5:7] -= 1.25
                    seeds[i] = pack_rows({"splats":[row]},params[None,:],*local_dims)["splats"][0]
        local = {"splats":seeds,"background":bg}
        tuned = refine(local,source_crop,max(local_dims),145,work,rate=.91,aa=1.7,edge=.55,
                       frozen_rows=frozen,underpaint=base,priority=1+3.2*edge)
        if len(tuned["splats"])!=len(context):
            continue
        offers = {indices[i]:full_row(tuned["splats"][i],box,dims) for i in active}
        # A large shape may also paint outside the crop. Keep the changes to
        # its neighbours when that one shape would worsen the complete sprite.
        for subset in [tuple(offers),*[(j,) for j in sorted(offers,reverse=True)]]:
            new_rows = best["splats"].copy()
            for j in subset:
                new_rows[j] = offers[j]
            candidate = {**model,"splats":new_rows}
            drawn = compose(candidate,*dims)
            score = contour_cost(drawn,target,core,outside)
            loss = float((accuracy(drawn[t:b,l:r],truth)*(1+1.8*edge)).sum())
            if (score[0]<start[0] and score[1]<=limits[1] and score[2]<=limits[2] and
                    score[3]<=limits[3] and loss<best_value):
                best,best_value = candidate,loss
    # Recover a remaining sharp corner in the real composite, including the
    # colours supplied by the layers above the original strip.
    if not close_corner:
        return best
    choices = donor_choices(best,-1,target)
    bank = corner_bank(truth,anchor,work)
    for cut in choices[:2]:
        old_rows = best["splats"]
        kept = {**best,"splats":old_rows[:cut]+old_rows[cut+1:]}
        canvas = compose(kept,*dims)[t:b,l:r]
        # The exterior has its own silhouette fit. Ask for a solid colour
        # corner inside the paint and score the actual unmasked export below.
        corner = connected_corner(canvas,truth,edge,bank)
        if corner is None:
            continue
        row = full_row(corner,box,dims)
        row = quantize({"background":[0.]*4,"splats":[row]})["splats"]
        if not row:
            continue
        candidate = {**kept,"splats":kept["splats"]+row}
        drawn = compose(candidate,*dims)
        score = contour_cost(drawn,target,core,outside)
        loss = float((accuracy(drawn[t:b,l:r],truth)*(1+1.8*edge)).sum())
        if (score[0]<start[0] and score[1]<=limits[1] and score[2]<=limits[2]
                and score[3]<=limits[3] and loss<best_value-.1):
            return polish_junction(candidate,source,target,anchor,work,core,outside,limits,False)
    return best


def merge_underpaint(model,target,core,outside):
    """Replace two mostly concealed backing patches inside a continuous solid region."""
    dims = target.shape[1::-1]
    rows = model["splats"]
    frame,changes = visible(model,dims)
    initial = contour_cost(frame,target,core,outside)
    parts = []
    for i,(row,change) in enumerate(zip(rows[:12],changes)):
        if change is None or protected(row) or row["color"][3]<.8:
            continue
        (ys,xs),diff = change
        weight = abs(diff[...,3])
        # Visible colour detail disqualifies a backing, even if it is tiny.
        if abs(diff[...,:3]-.5*diff[...,3:]).sum() > 115:
            continue
        y,x = np.nonzero(weight>.018)
        if not len(x) or len(x)>min(650,target.shape[0]*target.shape[1]*.02):
            continue
        points = np.column_stack([x+xs.start+.5,y+ys.start+.5])
        parts.append((i,points))
    best, best_loss = None,initial[0]+min(18.,.00007*target.shape[0]*target.shape[1])
    for n,(i,a) in enumerate(parts):
        for j,b in parts[n+1:]:
            centers = b.mean(0)-a.mean(0)
            length = np.linalg.norm(centers)
            if length<.01 or length>max(dims)*.36:
                continue
            axis = centers/length
            normal = np.array([-axis[1],axis[0]])
            points = np.vstack([a,b])
            u,v = points@axis,points@normal
            center = .5*(u.min()+u.max())*axis + .5*(v.min()+v.max())*normal
            strip = solid_row("rectangle",*center,np.ptp(u)*.5+1.4,np.ptp(v)*.5+1.4,
                              -math.atan2(axis[1],axis[0]),dims)
            patch = precise_patch(strip,dims)
            if patch is None:
                continue
            area,k = patch
            if np.any((k>.05)&(target[area][...,3]<.35)):
                continue
            for ink in (rows[i]["color"],rows[j]["color"]):
                paint = {**strip,"color":[*(np.asarray(ink[:3])/ink[3]),1.]}
                kept = list(rows)
                kept[i] = paint
                del kept[j]
                candidate = {**model,"splats":kept}
                drawn = compose(candidate,*dims)
                stats = contour_cost(drawn,target,core,outside)
                change = abs(drawn-frame)
                if (stats[0]<best_loss and stats[1]<=initial[1] and stats[2]<=initial[2]
                        and not np.any((target[...,3]<.75)&(change[...,3]>.08))
                        and not np.any(core & (frame[...,3]>=.90) & (drawn[...,3]<.85))):
                    best,best_loss = candidate,stats[0]
    return best


def fit_sprite_contours(model,source,budget,work):
    if budget>256 or source.getchannel("A").getextrema()[0]>=3 or not model["splats"]:
        return model,{}
    target = reference(source,min(900,max(source.size)))
    dims = target.shape[1::-1]
    core = erode(target[...,3]>=.98,2)
    outside = erode(target[...,3]<.012,2)
    cap = budget-int(model["background"][3]>=.5/255)
    initial = contour_cost(compose(model,*dims),target,core,outside)
    original_model = model
    for _ in range(3):
        if len(model["splats"])<cap-2:
            break
        merged = merge_underpaint(model,target,core,outside)
        if merged is None:
            break
        model = merged
    released = len(original_model["splats"])-len(model["splats"])
    score = contour_cost(compose(model,*dims),target,core,outside)
    # Store references so replacing/removing rows cannot shift a pending index.
    queue = [model["splats"][i] for i in choose_layers(model,target)]
    junctions = [r for r in queue if np.ptp(unpack_row(r,*dims)[2:4])>math.log(2.4)]
    examined = len(queue)
    deferred = []
    accepted = 0
    for number, original in enumerate(queue):
        rows = model["splats"]
        index = next((j for j,r in enumerate(rows) if r is original),None)
        if index is None:
            continue
        choice, best = None,score
        # Use released controls first. Trade a visible control only after the
        # major junctions have had a chance to use the recovered capacity.
        for group in local_options(model,index,target,work):
            group = quantize({"background":[0.,0.,0.,0.],"splats":group})["splats"]
            if not group or len(rows)-1+len(group)>cap:
                continue
            candidate = {**model,"splats":rows[:index]+group+rows[index+1:]}
            stats = contour_cost(compose(candidate,*dims),target,core,outside)
            if (stats[0]+.03<best[0] and stats[1]<=initial[1] and stats[2]<=initial[2]
                    and stats[3]<=initial[3]+.01):
                choice,best = candidate,stats
        if choice is not None:
            model,score = choice,best
            accepted += 1
        elif number < examined:
            deferred.append(original)
        # Later corrections can restore opacity or make a backing redundant.
        # Revisit the highest-error skipped contours once under that new stack.
        if number+1==examined and accepted:
            queue.extend(deferred[:3])
    joint = 0
    for row in junctions[:2]:
        improved = polish_junction(model,source,target,row,work,core,outside,initial)
        if improved is not model:
            model = improved
            joint += 1
    score = contour_cost(compose(model,*dims),target,core,outside)
    if not (accepted or joint) or score[0]>=initial[0]:
        model,score,released,accepted = original_model,initial,0,0
        joint = 0
    return model,{"size":list(dims),"examined":examined,"accepted":accepted,
                  "junctions_refitted":joint,"released_backings":released,
                  "outside_before":initial[2],"outside_after":score[2],
                  "weak_core_before":initial[1],"weak_core_after":score[1]}
