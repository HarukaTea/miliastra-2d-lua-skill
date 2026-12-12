# SPDX-License-Identifier: MPL-2.0
"""Seat neighbouring native triangle corners on the same source colour boundary."""
import math

import numpy as np

from illustration_fit import compose, reference, visible
from illustration_hybrid import protected
from illustration_small_accents import accuracy
from illustration_regions import full_row
from illustration_sprite_contours import layer_fields, contour_cost, connected_corner, corner_bank
from low_count import unpack_row, pack_rows
from material_fidelity import erode
from native_layers import precise_patch, quantize, solid_row


def vertices(row,dims):
    x,y,lx,ly,angle,*_ = unpack_row(row,*dims)
    u = np.array([math.cos(angle),-math.sin(angle)])
    v = np.array([-math.sin(angle),-math.cos(angle)])
    base = np.array([x,y])-v*math.exp(ly)
    return np.array([base+2*v*math.exp(ly),base+u*math.exp(lx),base-u*math.exp(lx)])


def seam_pairs(rows,dims):
    tris = [(j,vertices(r,dims)) for j,r in enumerate(rows)
            if r.get("kind")=="triangle" and r["color"][3]>.85 and not protected(r)]
    pairs = []
    for n,(i,a) in enumerate(tris):
        for j,b in tris[n+1:]:
            inks = [np.asarray(rows[k]["color"][:3])/rows[k]["color"][3] for k in (i,j)]
            if np.max(abs(inks[0]-inks[1]))>.11:
                continue
            for A in a[1:]:
                for B in b[1:]:
                    u,v = a[0]-A,b[0]-B
                    span = min(np.linalg.norm(u),np.linalg.norm(v))
                    if (span>=6 and np.linalg.norm(A-B)<=min(16.,span*.32) and
                            u@v<-.78*np.linalg.norm(u)*np.linalg.norm(v)):
                        pairs.append((span,i,j,A,B))
    return sorted(pairs,key=lambda z:-z[0])[:4]


def with_corner(row,dims,apex,corner,angle):
    dx,dy = corner-apex
    c,s = math.cos(angle),math.sin(angle)
    hx = abs(c*dx-s*dy)
    hy = .5*(s*dx+c*dy)
    if min(hx,hy)<.45:
        return None
    center = apex+hy*np.array([s,c])
    return {**row,**solid_row("triangle",*center,hx,hy,angle,dims)}


def local_mask(row,box,dims):
    l,t,r,b = box
    mask = np.zeros((b-t,r-l),np.float32)
    patch = precise_patch(row,dims)
    if patch is not None:
        (ys,xs),k = patch
        x0,x1 = max(l,xs.start),min(r,xs.stop)
        y0,y1 = max(t,ys.start),min(b,ys.stop)
        if x0<x1 and y0<y1:
            mask[y0-t:y1-t,x0-l:x1-l] = k[y0-ys.start:y1-ys.start,x0-xs.start:x1-xs.start]
    return mask


def paint(canvas,row,mask):
    ink = np.asarray(row["color"],np.float32)
    return canvas+mask[...,None]*(ink-ink[3]*canvas)


def edge_field(delta):
    return np.dstack([delta[...,:3]-.5*delta[...,3:],delta[...,3]*.82])


def seam_error(frame,target,weight):
    diff = edge_field(frame-target)
    # Derivatives across several pixels distinguish a protruding corner from
    # the normal pixel stair-step of a correctly antialiased diagonal.
    total = (abs(diff).mean(axis=2)*weight).sum()
    for step in (1,3):
        dx = diff[:,step:]-diff[:,:-step]
        dy = diff[step:]-diff[:-step]
        total += .55*((abs(dx).mean(axis=2)*weight[:,step:]).sum()+
                      (abs(dy).mean(axis=2)*weight[step:]).sum())
    return float(total)


def junction_box(points,dims,pad):
    low = np.maximum(0,np.floor(points.min(axis=0)-pad).astype(int))
    high = np.minimum(dims,np.ceil(points.max(axis=0)+pad).astype(int))
    return (*map(int,low),*map(int,high))


def boundary_track(truth,start,end):
    tangent = end-start
    length = np.linalg.norm(tangent)
    if length<7:
        return None
    tangent /= length
    normal = np.array([-tangent[1],tangent[0]])
    centers = start+np.arange(-3,length+4)[:,None]*tangent
    offsets = np.linspace(-4,4,17)
    points = centers[:,None]+offsets[None,:,None]*normal-.5
    x,y = points[...,0],points[...,1]
    ix,iy = np.floor(x).astype(int),np.floor(y).astype(int)
    if ix.min()<0 or iy.min()<0 or ix.max()+1>=truth.shape[1] or iy.max()+1>=truth.shape[0]:
        return None
    wx,wy = (x-ix).astype(np.float32),(y-iy).astype(np.float32)
    samples = [(iy,ix,(1-wx)*(1-wy)),(iy,ix+1,wx*(1-wy)),
               (iy+1,ix,(1-wx)*wy),(iy+1,ix+1,wx*wy)]
    def scan(image):
        return sum(image[a,b,:3]*w[...,None] for a,b,w in samples)
    source = scan(truth)
    low,high = source[:,:3].mean(axis=1),source[:,-3:].mean(axis=1)
    direction = high-low
    magnitude = (direction**2).sum(axis=1)
    use = (magnitude>.026) & np.all(truth[iy,ix,3]>.9,axis=1)
    if use.sum()<4:
        return None
    direction /= np.maximum(magnitude[:,None],.0001)
    def crossing(signal,level):
        value = signal-level
        rising = (value[:,:-1]<=0)&(value[:,1:]>0)
        k = np.argmin(np.where(rising,abs(offsets[:-1]+.25),100),axis=1)
        j = np.arange(len(k))
        loc = offsets[k]-.5*value[j,k]/np.maximum(.0001,value[j,k+1]-value[j,k])
        return np.clip(loc,-4,4),rising.any(axis=1)
    source_signal = ((source-low[:,None])*direction[:,None]).sum(axis=2)
    expected,exists = crossing(source_signal,.5)
    lo,ok_lo = crossing(source_signal,.2)
    hi,ok_hi = crossing(source_signal,.8)
    sharp = use & ok_lo & ok_hi & (hi-lo<2.8) & (hi>lo)
    use &= exists & (abs(expected)<3)
    connected = use[1:]&use[:-1]&(abs(np.diff(expected))<.8)
    def loss(image):
        signal = ((scan(image)-low[:,None])*direction[:,None]).sum(axis=2)
        actual,exists = crossing(signal,.5)
        a,oa = crossing(signal,.2)
        b,ob = crossing(signal,.8)
        delta = actual-expected
        return float(np.minimum(abs(delta[use]),3.).sum()
                     +1.8*abs(np.diff(delta)[connected]).sum()+3*(use&~exists).sum()
                     +1.4*abs((b-a)-(hi-lo))[sharp&oa&ob].sum()+2*(sharp&~(oa&ob)).sum())
    return loss


def flank_candidates(row,truth,origin,dims):
    """Sample both flanks at equal radii from the tip, forming native triangles."""
    tri = vertices(row,dims)
    apex = tri[0]-origin
    sides = tri[1:]-tri[0]
    length = np.linalg.norm(sides[0])
    axis = sides.mean(axis=0)
    rgb = np.array(row["color"][:3])/row["color"][3]
    h,w = truth.shape[:2]
    for factor in (.85,1.,1.1,1.22,1.36,1.53,1.7):
        rad = length*factor
        flank = []
        for side in sides:
            sign = np.sign(axis[0]*side[1]-axis[1]*side[0])
            span = min(.46,12/rad)
            angles = math.atan2(side[1],side[0])+sign*np.linspace(-span,span,51)
            loc = apex+rad*np.stack([np.cos(angles),np.sin(angles)],axis=1)-.5
            ix,iy = np.floor(loc).astype(int).T
            if min(ix)<0 or max(ix)+1>=w or min(iy)<0 or max(iy)+1>=h:
                break
            wx,wy = (loc-np.floor(loc)).T
            vals = sum(truth[iy+dy,ix+dx]*weight[:,None] for dx,dy,weight in
                       ((0,0,(1-wx)*(1-wy)),(1,0,wx*(1-wy)),(0,1,(1-wx)*wy),(1,1,wx*wy)))
            diff = abs(vals[:,:3]-vals[:,3:]*rgb).max(axis=1)
            jump = diff[4:]-diff[:-4]
            j = int(np.argmax(jump))
            if jump[j]<.055 or vals[j+2,3]<.9:
                break
            flank.append(angles[j+2])
        if len(flank)!=2:
            continue
        for bias in (-.65,0.,.65):
            u,v = flank[0]+bias/rad,flank[1]-bias/rad
            endpoints = rad*np.array([[math.cos(u),math.sin(u)],[math.cos(v),math.sin(v)]])
            mid = endpoints.mean(axis=0)
            angle = math.atan2(mid[0],mid[1])
            shape = solid_row("triangle",*(tri[0]+mid*.5),np.linalg.norm(endpoints[0]-mid),
                              np.linalg.norm(mid)*.5,angle,dims)
            yield {**row,**shape}


def align_pair(model,target,i,j,A,B):
    rows = model["splats"]
    dims = target.shape[1::-1]
    va,vb = vertices(rows[i],dims),vertices(rows[j],dims)
    box = junction_box(np.vstack([va,vb]),dims,23)
    l,t,r,b = box
    if min(r-l,b-t)<5 or (b-t)*(r-l)>36000:
        return model
    truth = target[t:b,l:r]
    under,_ = layer_fields(model,i,box,dims)
    _,over = layer_fields(model,j,box,dims)
    middle = np.zeros_like(under)
    for row in rows[i+1:j]:
        middle = paint(middle,row,local_mask(row,box,dims))
    after = 1-over[...,3:]
    trans = 1-middle[...,3:]
    def draw(ra,rb):
        base = middle+trans*paint(under,ra,local_mask(ra,box,dims))
        return over+after*paint(base,rb,local_mask(rb,box,dims))
    frame = draw(rows[i],rows[j])
    mid = (A+B)*.5
    yy,xx = np.ogrid[t:b,l:r]
    blend = np.exp(-((xx+.5-mid[0])**2+(yy+.5-mid[1])**2)/(2*7.**2))
    other_a = max(va[1:],key=lambda c:np.linalg.norm(c-A))
    other_b = max(vb[1:],key=lambda c:np.linalg.norm(c-B))
    mid2 = (other_a+other_b)*.5
    blend += np.exp(-((xx+.5-mid2[0])**2+(yy+.5-mid2[1])**2)/(2*5.**2))
    weight = 1+13*blend
    pigment = np.mean([np.array(rows[k]["color"][:3])/rows[k]["color"][3] for k in (i,j)],axis=0)
    continuous = (truth[...,3]>.97) & (abs(truth[...,:3]-pigment).max(axis=2)<.055)
    gap = np.clip((abs(frame[...,:3]-pigment).max(axis=2)-.06)/.12,0,1)
    weight += 60*continuous*gap*blend
    origin = np.array([l,t])
    tracks = [track for tri in (va,vb) for vertex in tri[1:]
              if (track:=boundary_track(truth,tri[0]-origin,vertex-origin)) is not None]
    axis = vb[0]-va[0]
    axis /= np.linalg.norm(axis)
    def cost(image):
        return seam_error(image,truth,weight)+.65*sum(track(image) for track in tracks)
    old = cost(frame)
    best,choice = old,None
    normal = np.array([-axis[1],axis[0]])
    # Keep the two real tips. Fit the position of their seam and allow a
    # subpixel overlap so the native edge coverage cannot open a pinhole.
    for along in (-5.,-2.,0.,2.,5.):
        for offset in (-1.5,-.75,0.,.75,1.5):
            join = mid+along*axis+offset*normal
            for overlap in (.4,1.8,3.2):
                ra = with_corner(rows[i],dims,va[0],join+overlap*axis,rows[i]["rot"])
                rb = with_corner(rows[j],dims,vb[0],join-overlap*axis,rows[j]["rot"])
                if ra is None or rb is None:
                    continue
                loss = cost(draw(ra,rb))
                if loss<best:
                    best,choice = loss,(ra,rb)
    if choice is None:
        choice = [rows[i],rows[j]]
    for which,index in enumerate((i,j)):
        for offer in flank_candidates(rows[index],truth,origin,dims):
            trial = list(choice)
            trial[which] = offer
            loss = cost(draw(*trial))
            if loss<best:
                best,choice = loss,trial
    # Overlapping triangles need not meet at one exact point. Following an
    # existing overlap in small steps also handles shallow, curved ridges.
    for step in (1.4,.7,.35,.16):
        for which,index in enumerate((i,j)):
            for move in ("normal","along","angle","tip_normal"):
                row = choice[which]
                corners = vertices(row,dims)
                corner = min(corners[1:],key=lambda c:np.linalg.norm(c-mid))
                for sign in (-1.,1.):
                    v = sign*step
                    endpoint = corner + (v*normal if move=="normal" else 2*v*axis if move=="along" else 0.)
                    apex = corners[0]+(v*normal if move=="tip_normal" else 0.)
                    angle = row["rot"]+(v*.028 if move=="angle" else 0.)
                    offer = with_corner(row,dims,apex,endpoint,angle)
                    if offer is None:
                        continue
                    trial = list(choice)
                    trial[which] = offer
                    loss = cost(draw(*trial))
                    if loss<best:
                        best,choice = loss,trial
    # Pivot about the retained tip and the common edge to seat the third
    # vertex. This avoids creating a barb on the opposite diagonal.
    for which,index in enumerate((i,j)):
        row = choice[which]
        corners = vertices(row,dims)
        corner = min(corners[1:],key=lambda c:np.linalg.norm(c-mid))
        for degrees in (-2.5,-1.3,-.65,.65,1.3,2.5):
            revised = with_corner(row,dims,corners[0],corner,row["rot"]+math.radians(degrees))
            if revised is None:
                continue
            trial = list(choice)
            trial[which] = revised
            loss = cost(draw(*trial))
            if loss<best:
                best,choice = loss,trial
    if best>=old:
        return model
    result = list(rows)
    result[i],result[j] = choice
    return {**model,"splats":result}


def adjacent_strokes(rows,skip,points,dims):
    result = []
    for i,row in enumerate(rows):
        if i in skip or protected(row) or row.get("kind","splat")!="splat":
            continue
        p = np.array(unpack_row(row,*dims))
        radii = np.exp(p[2:4])
        if radii.max()<2.3*radii.min() or radii.max()<4:
            continue
        angle = p[4] + (math.pi/2 if radii[1]>radii[0] else 0)
        u = np.array([math.cos(angle),-math.sin(angle)])
        ends = p[:2]+np.array([-1,1])[:,None]*radii.max()*u
        dist = np.linalg.norm(ends[:,None]-points[None,:],axis=2).min()
        if dist<min(13.,.26*radii.max()):
            result.append((dist,i))
    return [i for _,i in sorted(result)[:4]]


def follow_triangle(model,target,i):
    dims = target.shape[1::-1]
    row = model["splats"][i]
    corners = vertices(row,dims)
    box = junction_box(corners,dims,10)
    l,t,r,b = box
    if min(r-l,b-t)<5 or (r-l)*(b-t)>25000:
        return model
    truth = target[t:b,l:r]
    origin = np.array([l,t])
    tracks = [track for n in range(3)
              if (track:=boundary_track(truth,corners[n]-origin,corners[(n+1)%3]-origin)) is not None]
    if not tracks:
        return model
    under,over = layer_fields(model,i,box,dims)
    weight = np.ones(truth.shape[:2],np.float32)
    def cost(offer):
        canvas = over+(1-over[...,3:])*paint(under,offer,local_mask(offer,box,dims))
        return seam_error(canvas,truth,weight)+1.2*sum(fn(canvas) for fn in tracks)
    best = row
    best_score = cost(row)
    for step in (1.2,.55,.24):
        for k in range(5):
            p = np.array(unpack_row(best,*dims))
            radii = np.exp(p[2:4])
            size = (1.,1.,1/radii[0],1/radii[1],1/radii.max())[k]
            for sign in (-1.,1.):
                v = p.copy()
                v[k] += sign*step*size
                offer = pack_rows({"splats":[row]},v[None,:],*dims)["splats"][0]
                score = cost(offer)
                if score+.001<best_score:
                    best,best_score = offer,score
    if best is row:
        return model
    rows = model["splats"].copy()
    rows[i] = best
    return {**model,"splats":rows}


def refit_end(model,target,i,points):
    dims = target.shape[1::-1]
    row = model["splats"][i]
    patch = precise_patch(row,dims)
    if patch is None:
        return model
    (ys,xs),_ = patch
    box = (max(0,xs.start-8),max(0,ys.start-8),min(dims[0],xs.stop+8),min(dims[1],ys.stop+8))
    l,t,r,b = box
    if (r-l)*(b-t)>30000 or min(b-t,r-l)<5:
        return model
    truth = target[t:b,l:r]
    under,over = layer_fields(model,i,box,dims)
    def drawn(offer):
        return over+(1-over[...,3:])*paint(under,offer,local_mask(offer,box,dims))
    old = drawn(row)
    outside = truth[...,3]<.13
    excess = np.maximum(0,old[...,3]-truth[...,3]) * outside
    if excess.max()<.12:
        return model
    yy,xx = np.indices(excess.shape)
    proximity = np.minimum.reduce([(xx+l+.5-x)**2+(yy+t+.5-y)**2 for x,y in points])
    mass = excess**4*np.exp(-proximity/(2*7.**2))
    if mass.sum()<1.e-5:
        return model
    cy,cx = (float((c*mass).sum()/mass.sum()) for c in (yy,xx))
    weight = 1+10*np.exp(-((xx-cx)**2+(yy-cy)**2)/(2*5.**2))
    old_loss = seam_error(old,truth,weight)
    best_loss = old_loss
    params = np.array(unpack_row(row,*dims))
    hx,hy = np.exp(params[2:4])
    ellipses = [{**solid_row("ellipse",*params[:2],hx,hy*fy,params[4]+da,dims),"color":row["color"]}
                for da in (-.08,-.04,0.,.04,.08) for fy in (.8,1.,1.3)]
    ellipse = min(ellipses,key=lambda s:seam_error(drawn(s),truth,weight))
    chosen = row
    for seed in (row,ellipse):
        p = np.array(unpack_row(seed,*dims))
        loss = seam_error(drawn(seed),truth,weight)
        winner = seed
        for step in (2.,1.,.5,.24):
            for _ in range(3):
                changed = False
                radii = np.exp(p[2:4])
                scale = [step,step,step/radii[0],step/radii[1],step/radii.max()]
                if seed is row:
                    scale.extend((.6*step,.6*step))
                for k,unit in enumerate(scale):
                    start = p.copy()
                    for sign in (-1.,1.):
                        v = start.copy()
                        v[k] += sign*unit
                        if max(v[5:7])>1.e-9 or min(np.exp(v[2:4]))<.4:
                            continue
                        trial = pack_rows({"splats":[seed]},v[None,:],*dims)["splats"][0]
                        cost = seam_error(drawn(trial),truth,weight)
                        if cost+.0001<loss:
                            p,loss,winner,changed = v,cost,trial,True
                if not changed:
                    break
        if loss<best_loss:
            best_loss,chosen = loss,winner
    if best_loss>=old_loss:
        return model
    rows = model["splats"].copy()
    rows[i] = chosen
    return {**model,"splats":rows}


def seat_neighbouring_corner(model,target,points,anchor,budget,work,core,outside):
    dims = target.shape[1::-1]
    box = junction_box(points,dims,min(32,max(6,np.ptp(points,axis=0).max()*.3)))
    l,t,r,b = box
    if min(r-l,b-t)<5 or (r-l)*(b-t)>50000:
        return model
    truth = target[t:b,l:r]
    frame,changes = visible(model,dims)
    base = contour_cost(frame,target,core,outside)
    rows = model["splats"]
    cuts = [(0.,None)] if len(rows)+int(model["background"][3]>=.5/255)<budget else []
    for k,(row,change) in enumerate(zip(rows,changes)):
        if protected(row) or change is None:
            continue
        a,delta = change
        bare = frame[a]-delta
        if np.any(core[a] & (frame[a][...,3]>=.90) & (bare[...,3]<.90)):
            continue
        diff = accuracy(bare,target[a])-accuracy(frame[a],target[a])
        if diff.max()>.14 or diff.sum()>min(8.,core.size*.00005):
            continue
        cuts.append((float(diff.sum()),k))
    if not cuts:
        return model
    gradient = np.zeros(truth.shape[:2],np.float32)
    for axis in (0,1):
        g = np.diff(truth[...,:3],axis=axis,prepend=np.take(truth[...,:3],[0],axis=axis))
        gradient = np.maximum(gradient,abs(g).max(axis=2))
    edge = ~erode(~((gradient>.065)&erode(truth[...,3]>.96,2)),2)
    bank = corner_bank(truth,anchor,work)
    best,best_cost = model,base[0]
    for _,cut in sorted(cuts,key=lambda offer:offer[0])[:2]:
        kept = list(rows)
        if cut is not None:
            del kept[cut]
        canvas = compose({**model,"splats":kept},*dims)[t:b,l:r]
        corner = connected_corner(canvas,truth,edge,bank)
        if corner is None:
            continue
        added = quantize({"splats":[full_row(corner,box,dims)],"background":[0.]*4})["splats"]
        trial = {**model,"splats":kept+added}
        score = contour_cost(compose(trial,*dims),target,core,outside)
        if score[0]+.03<best_cost and score[1]<=base[1] and score[2]<=base[2]:
            best,best_cost = trial,score[0]
    return best


def clean_triangle_seams(model,source,budget,work):
    if budget>256 or source.getchannel("A").getextrema()[0]>=3:
        return model,{}
    target = reference(source,min(900,max(source.size)))
    dims = target.shape[1::-1]
    pairs = seam_pairs(model["splats"],dims)
    if not pairs:
        return model,{}
    core = erode(target[...,3]>=.98,2)
    outside = erode(target[...,3]<.012,2)
    old = contour_cost(compose(model,*dims),target,core,outside)
    costs = old
    joined = tips = corners = 0
    for _,i,j,A,B in pairs:
        points = np.vstack([vertices(model["splats"][k],dims) for k in (i,j)])
        trial = align_pair(model,target,i,j,A,B)
        n_joined = int(trial is not model)
        n_tips = 0
        for k in adjacent_strokes(model["splats"],(i,j),points,dims):
            revised = refit_end(trial,target,k,points)
            n_tips += int(revised is not trial)
            trial = revised
        revised = seat_neighbouring_corner(trial,target,points,model["splats"][i],budget,work,core,outside)
        n_corners = int(revised is not trial)
        if n_joined or n_corners:
            for idx,r in reversed(list(enumerate(revised["splats"]))):
                if (r.get("kind")=="triangle" and not protected(r) and
                        np.linalg.norm(vertices(r,dims)[:,None]-points[None,:],axis=2).min()<12):
                    revised = follow_triangle(revised,target,idx)
        score = contour_cost(compose(revised,*dims),target,core,outside)
        if score[0]<=costs[0]+.001 and score[1]<=old[1] and score[2]<=old[2]:
            model,costs = revised,score
            joined += n_joined
            tips += n_tips
            corners += n_corners
            if n_corners:
                break  # A reclaimed row can shift the subsequent pair indices.
    return model,{"pairs":len(pairs),"joined":joined,"ends_adjusted":tips,"corners":corners,
                  "outside_before":old[2],"outside_after":costs[2]}
