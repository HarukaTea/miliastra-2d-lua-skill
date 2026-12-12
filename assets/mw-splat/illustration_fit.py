# SPDX-License-Identifier: MPL-2.0
"""Fit an unmarked illustration with a budget of native Miliastra controls."""
import math
import struct
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

from low_count import pack_rows, shape_row, unpack_row
from native_layers import compose, precise_patch, quantize, solid_row

ROOT = Path(__file__).resolve().parent
KINDS = ("rectangle", "ellipse", "triangle", "splat")


def resized(source, side):
    ratio = min(side / max(source.size), 1.)
    size = tuple(max(1, round(v * ratio)) for v in source.size)
    return source.resize(size, Image.Resampling.LANCZOS)


def reference(source, side):
    pixels = np.asarray(resized(source, side), dtype=np.float32) / 255
    pixels[..., :3] *= pixels[..., 3:]
    return pixels


def blurred(values, radius):
    image = Image.fromarray(np.uint8(np.clip(values, 0, 1) * 255 + .5))
    return np.asarray(image.filter(ImageFilter.GaussianBlur(radius)), dtype=np.float32) / 255


def weights(target):
    # Broad islands of unusual colour, fine internal boundaries and line work
    # compete with large areas. All quantities are measured in the source.
    rgb = target[..., :3] + .5 * (1 - target[..., 3:])
    short = min(rgb.shape[:2])
    smooth = blurred(rgb, max(1, short * .012))
    broad = blurred(rgb, max(2, short * .044))
    detail = np.max(np.abs(rgb - smooth), axis=2)
    local = np.max(np.abs(rgb - broad), axis=2)
    bins = np.minimum(7, (rgb * 8).astype(int))
    labels = bins[:, :, 0] * 64 + bins[:, :, 1] * 8 + bins[:, :, 2]
    frequency = np.bincount(labels.ravel(), minlength=512)[labels] / labels.size
    rare = np.clip(-np.log(np.maximum(frequency, .0008)) / 5 - .30, 0, 1)
    return (1 + 1.05 * rare + 1.15 * np.minimum(1, detail * 7)
            + 1.15 * np.minimum(1, local * 5)).astype(np.float32)


def helper(name):
    path = ROOT / "win64" / (name + ".exe")
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def refine(model, source, side, iterations, work, *, rate=1., aa=1.7, edge=.29, ties=None, pair=(), underpaint=None, priority=None, fixed_shapes=(), frozen_rows=(), movement=None, clean_weight=0., opaque_rows=()):
    from illustration_focus import focal_weight
    target = reference(source, side)
    h, w = target.shape[:2]
    rows = model["splats"]
    if not rows:
        return model
    owners={}
    ties=dict(ties or {})
    fixed_shapes=set(fixed_shapes)
    frozen_rows=set(frozen_rows)
    opaque_rows=set(opaque_rows)
    for i,row in enumerate(rows):
        key=row.get("ink_group")
        if key is not None:ties[i]=owners.setdefault(key,i)
    inp, out = work / "fit.bin", work / "result.bin"
    low = np.array([-3*w, -3*h, -1.7, -1.7, -1000, -13, -13, 0, 0, 0, .55/255])
    high = np.array([4*w, 4*h, math.log(8*w), math.log(8*h), 1000, 0, 0, 1, 1, 1, 1])
    with inp.open("wb") as f:
        f.write(struct.pack("<5i4f", 0x4e465431, w, h, len(rows), iterations, aa, .88, rate, edge))
        f.write(np.asarray(model["background"], "<f4").tobytes())
        f.write(target.astype("<f4").tobytes())
        field=weights(target)*focal_weight(target,pair) if priority is None else priority
        f.write(np.asarray(field,"<f4").tobytes())
        for i, row in enumerate(rows):
            p = np.array(unpack_row(row, w, h))
            f.write(struct.pack("<2i", KINDS.index(row.get("kind", "splat")), (ties or {}).get(i, -1)))
            # Some clipped ellipses legitimately extend far beyond the canvas.
            lower,upper=np.minimum(p,low),np.maximum(p,high)
            if underpaint is not None:
                room=np.array([8.,8.,.60,.60,.55,5.,5.,1.,1.,1.,1.])
                lower,upper=np.maximum(lower,p-room),np.minimum(upper,p+room)
            if i in fixed_shapes:
                lower[:7]=p[:7];upper[:7]=p[:7]
            if movement is not None:
                lower=np.maximum(lower,p-movement)
                upper=np.minimum(upper,p+movement)
            if i in frozen_rows:
                lower=p;upper=p
            elif i in opaque_rows:
                p[10]=lower[10]=upper[10]=1.
            f.write(np.asarray([p,lower,upper], "<f4").tobytes())
        if underpaint is not None:
            if underpaint.shape!=target.shape:raise ValueError("The local underpaint must match the source crop.")
            f.write(struct.pack("<I",0x42415345));f.write(np.asarray(underpaint,"<f4").tobytes())
        if clean_weight:
            f.write(struct.pack("<If",0x434c454e,clean_weight))
    subprocess.run([helper("illustration_refine"), inp.name, out.name], cwd=work, check=True, stdout=subprocess.PIPE)
    parameters = np.fromfile(out, "<f4").astype(float)
    if len(parameters) != 4 + 11 * len(rows) or not np.isfinite(parameters).all():
        raise ValueError("Invalid fitted drawing")
    return quantize(pack_rows({**model, "background": parameters[:4].tolist()},
                              parameters[4:].reshape(-1, 11), w, h))


def visible(model, dims):
    """For each row, retain just the patch it contributes after all later layers."""
    w, h = dims
    rows = model["splats"]
    patches = [precise_patch(row, dims) for row in rows]
    trans = np.ones((h, w), np.float32)
    tails = [None] * len(rows)
    for i in reversed(range(len(rows))):
        if patches[i] is None:
            continue
        area, k = patches[i]
        tails[i] = trans[area].copy()
        trans[area] *= 1 - rows[i]["color"][3] * k
    canvas = np.broadcast_to(model["background"], (h, w, 4)).astype(np.float32).copy()
    changes = []
    for i, (row, patch) in enumerate(zip(rows, patches)):
        if patch is None:
            changes.append(None)
            continue
        area, k = patch
        ink = np.asarray(row["color"], np.float32)
        put = k[..., None] * (ink - ink[3] * canvas[area])
        changes.append((area, tails[i][..., None] * put))
        canvas[area] += put
    return canvas, changes


def remove_costs(target, importance, canvas, changes):
    diff = target - canvas
    costs = []
    for item in changes:
        if item is None:
            costs.append(0.)
            continue
        area, delta = item
        costs.append(float(np.sum(importance[area][..., None] * delta * (2 * diff[area] + delta))))
    return costs


def prune(model, source, count, side=158, pair=(), replace_focus=False, keep_last=0):
    from illustration_focus import focal_weight
    target = reference(source, side)
    dims = target.shape[1::-1]
    focus = focal_weight(target, pair)
    importance = weights(target) * (1/focus**2 if replace_focus else focus)
    rows = list(model["splats"])
    while len(rows) > count:
        canvas, changes = visible({**model, "splats": rows}, dims)
        costs=remove_costs(target, importance, canvas, changes)
        eligible=len(costs)-keep_last
        if eligible<=0:raise ValueError("Protected group exceeds the native budget")
        free=[i for i in range(eligible) if "region_fit" not in rows[i] and rows[i].get("feature")!="traced_line"]
        cut=min(free,key=lambda i:costs[i]) if free else int(np.argmin(costs[:eligible]))
        del rows[cut]
    return {**model, "splats": rows}


def search_row(under, residual, transit, weight, work, seed, trials, bank=None, contained=False, allowed=15, width_limit=0.):
    h, w = weight.shape
    field = np.dstack((under[..., :3], residual[..., :3], transit, weight,
                       under[..., 3], residual[..., 3])).astype("<f4")
    path = work / "search.bin"
    with path.open("wb") as f:
        f.write(struct.pack("<ii", w, h))
        f.write(field.tobytes())
    args = [helper("illustration_search"), path.name, str(seed), str(trials)]
    if bank is not None or contained or allowed != 15 or width_limit:
        sides=15 if contained is True else int(contained)
        args.extend([bank.name if bank is not None else "-", "1.0", str(sides)])
        if allowed != 15 or width_limit:
            args.extend([str(allowed),str(width_limit)])
    run = subprocess.run(args, cwd=work, capture_output=True, text=True)
    if run.returncode == 5:
        return None
    run.check_returncode()
    kind, x, y, hx, hy, angle, soft, r, g, b, a, gain = map(float, run.stdout.split())
    dims = (w, h)
    row = (shape_row((x, y, hx, hy, angle, soft), dims) if int(kind) == 3
           else solid_row(KINDS[int(kind)], x, y, hx, hy, angle, dims))
    return gain, {**row, "color": [r, g, b, a]}


def render_in_order(model, dims, levels):
    w, h = dims
    canvas = np.broadcast_to(model["background"], (h, w, 4)).astype(np.float32).copy()
    rows = model["splats"]
    under, after = {}, {}
    patches = [precise_patch(row, dims) for row in rows]
    for i, (row, patch) in enumerate(zip(rows, patches)):
        if i in levels:
            under[i] = canvas.copy()
        if patch is not None:
            area, k = patch
            ink = np.array(row["color"], np.float32)
            canvas[area] += k[..., None] * (ink - ink[3] * canvas[area])
    under[len(rows)] = canvas
    through = np.ones((h, w), np.float32)
    after[len(rows)] = through.copy()
    for i in reversed(range(len(rows))):
        patch = patches[i]
        if patch is not None:
            area, k = patch
            through[area] *= 1 - k * rows[i]["color"][3]
        if i in levels:
            after[i] = through.copy()
    return under, after, canvas


def best_insert(model, target, weight, levels, work, seed, trials, bank=None):
    n = len(model["splats"])
    levels = sorted({max(0, min(n, v)) for v in levels})
    under, after, canvas = render_in_order(model, target.shape[1::-1], levels)
    residual = target - canvas
    best = None
    for j, level in enumerate(levels):
        candidate = search_row(under[level], residual, after[level], weight, work,
                               seed + j * 6811, trials, bank)
        if candidate is not None and (best is None or candidate[0] > best[0]):
            best = candidate[0], level, candidate[1]
    if best is None:
        return model
    _, level, row = best
    return {**model, "splats": [*model["splats"][:level], row, *model["splats"][level:]]}


def new_drawing(source):
    target = reference(source, 128)
    if np.all(target[..., 3] > .999):
        # Start with a prevalent paint, including background when it touches the frame.
        small = resized(source, 128).convert("RGB").quantize(12)
        hist = np.asarray(small)
        primary = int(np.argmax(np.bincount(hist.ravel(), minlength=12)))
        rgb = np.median(target[..., :3][hist == primary], axis=0)
        background = [*rgb, 1.]
    else:
        background = [0., 0., 0., 0.]
    return {"aspect_ratio": source.width / source.height, "background": background, "splats": []}


def construct(source, budget, work, seed, bank_builder=None, progress=None, pair=()):
    from illustration_focus import focal_weight
    model = new_drawing(source)
    cap = budget - int(model["background"][3] > 0)
    for side, milestone in [(112, .20), (158, .58), (216, 1.)]:
        target = reference(source, side)
        weight = weights(target) * focal_weight(target,pair)
        bank = bank_builder(source, side, work) if bank_builder else None
        end = round(cap * milestone)
        for i in range(len(model["splats"]), end):
            n = len(model["splats"])
            # Reuse occluding paint when a curve continues behind another contour.
            levels = [n]
            if n > 7 and i % 3 == 1:
                levels.append(round(n * (.43 if i % 2 else .74)))
            old = model
            model = best_insert(model, target, weight, levels, work, seed + i * 107, 850, bank)
            if model is old:
                break
        model = refine(model, source, side, 160, work, aa=1.7, edge=.42, pair=pair)
        if progress:
            progress(model, side)
    return model


def assessment(model, source, pair, side=328):
    from illustration_focus import focal_weight
    target=reference(source,side)
    pixels=compose(model,*target.shape[1::-1])
    delta=target-pixels
    # Alpha and black/white mattes are both represented by the centred RGB error.
    e=np.concatenate((delta[...,:3]-.5*delta[...,3:],1.35*delta[...,3:]),axis=2)
    w=weights(target)*focal_weight(target,pair)
    primary=np.mean(abs(e),axis=2)
    colour=np.average(primary+.45*np.mean(e*e,axis=2),weights=w)
    edge_loss=0.
    for axis in (0,1):
        d=np.diff(e,axis=axis)
        if d.size:
            edge_loss+=float(np.mean(abs(d))+.60*np.mean(d*d))
    # A bad small region must not disappear inside a low whole-image mean.
    tiles=[float(a.mean()) for row in np.array_split(primary,min(8,len(primary)),axis=0)
           for a in np.array_split(row,min(8,primary.shape[1]),axis=1)]
    return float(colour+.76*edge_loss+.13*np.quantile(tiles,.85))


def learned_seed(source, budget, work, pair, iterations, fine):
    import json,os
    from illustration_focus import focal_weight
    solid=source.getchannel("A").getextrema()==(255,255)
    count=budget-int(solid)
    if count<1:
        return new_drawing(source)
    # The learner accepts a source-derived importance map, so small outlines
    # compete for geometry before any rows are pruned.
    train=resized(source,min(520,max(224,round(math.sqrt(budget)*28))))
    train.save(work/"input.png")
    target=reference(train,max(train.size))
    weight=weights(target)*focal_weight(target,pair)
    Image.fromarray(np.uint8(255*weight/weight.max())).save(work/"importance.png")
    args=[helper("learn"),"--input","input.png","--weights","importance.png","--output",".",
          "--splats",str(count),"--iters",str(iterations),"--refine",str(fine),"--seed","171"]
    subprocess.run(args,cwd=work,check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                   env={**os.environ,"RUST_LOG":"warn"})
    m=quantize(json.loads((work/"splats.json").read_text(encoding="utf8")))
    bg=np.asarray(m["background"],float)
    m["background"]=([*np.clip(bg[:3]/max(bg[3],1.e-8),0,1),1.] if solid else [0.,0.,0.,0.])
    m["aspect_ratio"]=source.width/source.height
    return m


def exchange(model, source, pair, count, work, seed, side, steps):
    from illustration_contours import contour_bank
    from illustration_focus import focal_weight
    target=reference(source,side)
    weight=weights(target)*focal_weight(target,pair)
    bank=contour_bank(source,side,work)
    reduced=prune(model,source,max(0,count-steps),min(side,190),pair)
    for j in range(count-len(reduced["splats"])):
        n=len(reduced["splats"])
        depth=round(n*(.40,.68,.86)[j%3])
        result=best_insert(reduced,target,weight,[n,depth],work,seed+j*139,1050,bank)
        if result is reduced:
            break
        reduced=result
    return refine(reduced,source,side+58,180,work,aa=1.35,edge=.45,pair=pair)


def apply_parts(model, source, pair, cap, work):
    from illustration_focus import eye_layers,mouth_layers
    if len(pair)!=2 or cap<32:
        return model,{}
    target=reference(source,512)
    eyes=[eye_layers(target,f) for f in pair]
    mouth,_=mouth_layers(target,pair)
    groups=[*eyes,mouth]
    # Count every component of a compound feature. Accents with no measurable
    # source support never enter this route.
    charged=sum(map(len,groups))
    if charged>cap*.56:
        return model,{}
    rows=[row for group in groups for row in group]
    if not rows:
        return model,{}
    candidate={**model,"splats":[*model["splats"],*rows]}
    candidate=prune(candidate,source,cap,202,pair,keep_last=len(rows))
    return refine(candidate,source,302,270,work,aa=1.45,edge=.52,pair=pair),{
        "paired_feature_proposals":list(map(len,eyes)),"line_proposals":len(mouth)}


def automatic(source,budget,work,iterations=22000,fine=6300,progress=None):
    from illustration_contours import contour_bank
    from illustration_detail import details
    from illustration_focus import focal_pair
    from illustration_regions import exchange_curves, final_accents, finish_mouth, line_pass, local_pass
    from illustration_surfaces import join_focal_paint, material_pass, surface_score
    from illustration_ears import repair_ears, polish_junctions, silhouette_ears
    from illustration_parts import refit_parts
    from illustration_fringe import refit_fringe
    from illustration_skin import clean_skin
    from illustration_eye_aperture import fit_apertures
    pair=focal_pair(source)
    model=new_drawing(source)
    cap=budget-int(model["background"][3]>.5/255)
    routes=[]
    tags={}
    def consider(current,candidate,name):
        prev=assessment(current,source,pair)
        value=assessment(candidate,source,pair)
        selected=value<prev
        routes.append({"stage":name,"score":round(value,7),"selected":selected})
        if progress:progress(name,len(candidate["splats"]),value)
        return candidate if selected else current
    if cap<1 or source.getchannel("A").getextrema()[1]==0:
        return model,{"focal_regions":pair,"stages":routes}
    working=min(2500,max(budget,round(budget*1.36)))
    raw=learned_seed(source,working,work,pair,iterations,fine)
    base=prune(raw,source,cap,164,pair)
    model=refine(base,source,220,240,work,edge=.46,pair=pair)
    smooth=model
    if budget<=256:
        drawn=construct(source,budget,work,3361,bank_builder=contour_bank,pair=pair)
        model=consider(model,drawn,"source contours")
    first=model
    candidate,proposals=apply_parts(first,source,pair,cap,work)
    if proposals:
        model=consider(model,candidate,"paired features and traced line")
        tags.update(proposals)
    if cap>=10:
        slots=min(25,max(3,round(cap*.105)))
        # Test whole-image islands and strokes independently of the portrait prior.
        thinner=prune(model,source,cap-slots,190,pair)
        tighter=details(thinner,source,slots,side=315)
        tighter=refine(tighter,source,325,175,work,aa=1.30,edge=.47,pair=pair)
        model=consider(model,tighter,"paint islands and fine strokes")
        for j,side in enumerate((206,274)):
            slots=min(48,max(3,round(cap*(.15 if j==0 else .10))))
            candidate=exchange(model,source,pair,cap,work,1921+15203*j,side,slots)
            model=consider(model,candidate,"visible residual at "+str(side))
    model=consider(model,refine(model,source,440,180,work,aa=1.25,rate=.9,edge=.43,pair=pair),"fine resolution")
    if cap>=14:
        for _ in range(2):
            candidate,boxes=local_pass(model,source,pair,cap,work)
            best=consider(model,candidate,"regional detail and edge deficit")
            if best is model:break
            model=best
            tags["regional_refit"]=boxes
        candidate,lines=line_pass(model,source,pair,cap)
        best=consider(model,candidate,"continuous ink ridges")
        if best is candidate:tags.update(lines)
        model=best
        model,curve_count=exchange_curves(model,source,pair,cap)
        tags["accepted_curve_controls"]=curve_count
        if source.getchannel("A").getextrema()==(255,255):
            surfaced,count_changed=material_pass(model,source,pair,210)
            tags["material_brush_changes"]=count_changed
            if pair and 40<=cap<=255:
                joined=join_focal_paint(smooth,model,source,pair,cap,work)
                joined,jcount=material_pass(joined,source,pair,210)
                a,b=surface_score(surfaced,source,pair),surface_score(joined,source,pair)
                choose=b<a and assessment(joined,source,pair)<assessment(surfaced,source,pair)*1.055
                tags["region_composition"]={"retained":choose,"original_cost":a,"joined_cost":b}
                if choose:surfaced,count_changed=joined,jcount
            model=surfaced
        model,touches=final_accents(model,source,pair,cap)
        tags["final_detail_groups"]=touches
        model,part_decisions=refit_parts(model,source,pair,cap,work)
        tags["source_part_refits"]=part_decisions
        model,ears=repair_ears(model,source,pair,cap)
        tags["ear_occlusions"]=ears
        model,junctions=polish_junctions(model,source,pair,cap,work)
        tags["junction_refits"]=junctions
        model,paint=silhouette_ears(model,source,pair,cap)
        tags["junction_silhouettes"]=paint
        candidate,traced=finish_mouth(model,source,pair,cap)
        if traced and assessment(candidate,source,pair)<=assessment(model,source,pair)*1.027:
            model=candidate
            tags["retained_traced_line"]=True
        model,fringe=refit_fringe(model,source,pair,cap,work)
        if fringe:
            tags["fringe_outline"]=fringe
        model,skin=clean_skin(model,source,pair,cap)
        if skin:
            tags["skin_surface"]=skin
        model,eyelids=fit_apertures(model,source,pair,cap,work)
        if eyelids:
            tags["eye_apertures"]=eyelids
        from illustration_hair_highlights import paint_bands
        model,highlight_band=paint_bands(model,source,pair)
        if highlight_band:
            tags["strand_highlight"]=highlight_band
        from illustration_surface_finish import finish_visible_surface
        model,cleanup=finish_visible_surface(model,source,pair,work)
        if cleanup:
            tags["visible_surface_finish"]=cleanup
        if len(model["splats"])<cap and (part_decisions or paint):
            target=reference(source,250);priority=weights(target)
            for slot in range(cap-len(model["splats"])):
                extended=best_insert(model,target,priority,[len(model["splats"])],work,10667+slot*177,1800)
                if extended is model:break
                model=quantize(extended)
    if pair and 80 <= cap <= 255 and source.getchannel("A").getextrema() == (255,255):
        from illustration_collar_edges import align_folds
        from illustration_hair_flow import finish_hair
        model, folds = align_folds(model,source,pair,work)
        model, hair = finish_hair(model,source,pair)
        if folds:
            tags["collar_edges"] = folds
        if hair:
            tags["hair_flow"] = hair
    return model,{"focal_regions":pair,**tags,"stages":routes}


def support_opacity(model, source, cap):
    from material_fidelity import erode
    from flat_seed import components
    if source.getchannel("A").getextrema()==(255,255) or cap<2:
        return model,{}
    target=reference(source,420);h,w=target.shape[:2]
    core=erode(target[...,3]>=.98,2)
    if not np.any(core):return model,{}
    dims=(w,h);priority=weights(target)
    def weak(alpha):
        return int(np.count_nonzero(core&(alpha<.90)))
    initial=weak(compose(model,*dims)[...,3]);count=initial
    for _ in range(7):
        if count==0:break
        frame=compose(model,*dims)
        patches=list(components(core&(frame[...,3]<.902),1))
        if not patches:break
        best=None
        for ys,xs in sorted(patches,key=lambda p:-len(p[0]))[:5]:
            cx,cy=xs.mean()+.5,ys.mean()+.5
            ex=max(1.5,np.max(abs(xs+.5-cx))+2);ey=max(1.5,np.max(abs(ys+.5-cy))+2)
            pigment=np.mean(target[ys,xs,:3]/np.maximum(.001,target[ys,xs,3:]),axis=0)
            backing={**solid_row("ellipse",cx,cy,ex,ey,0,dims),"color":[*pigment,1.]}
            a,k=precise_patch(backing,dims)
            if np.any((k>.015)&(target[a][...,3]<.92)):continue
            candidate={**model,"splats":[backing,*model["splats"]]}
            painted,changes=visible(candidate,dims)
            if len(candidate["splats"])<=cap:
                key=(weak(painted[...,3]),0.)
                if best is None or key<best[0]:best=(key,candidate)
                continue
            before=weak(painted[...,3])
            costs=remove_costs(target,priority,painted,changes)
            for j,change in enumerate(changes[1:],1):
                holes=before
                if change is not None:
                    region,delta=change;aa=painted[region][...,3];inside=core[region]
                    holes+=int(np.sum(inside&(aa-delta[...,3]<.90))-np.sum(inside&(aa<.90)))
                key=(holes,costs[j])
                if holes<count and (best is None or key<best[0]):
                    rows=candidate["splats"].copy();del rows[j]
                    best=(key,{**candidate,"splats":rows})
        if best is None or best[0][0]>=count:break
        candidate=quantize(best[1]);verified=weak(compose(candidate,*dims)[...,3])
        if verified>=count:break
        model,count=candidate,verified
    return model,{"source_core_pixels":int(np.count_nonzero(core)),
                  "source_core_below_90_before":initial,"source_core_below_90_after":count}


def main():
    import argparse,json,os,time
    from ramp_refine import encode
    from native_layers import lua_module
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--splats",type=int,required=True)
    parser.add_argument("--iters",type=int,default=22000)
    parser.add_argument("--refine",type=int,default=6300)
    parser.add_argument("--sprite-width",type=int,default=0)
    args=parser.parse_args()
    if not 1<=args.splats<=2500:parser.error("The illustration optimiser supports 1 to 2500 controls.")
    source_path=args.input.resolve()
    with Image.open(source_path) as opened:
        source=ImageOps.exif_transpose(opened).convert("RGBA")
    folder=args.output.resolve()
    folder.mkdir(parents=True,exist_ok=True)
    start=time.monotonic()
    def log(name,rows,value):
        print(f"{name} ({rows} foreground controls, score {value:.5f})",flush=True)
    # Inputs and experiments never overwrite each other. Export only the final drawing.
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        work=Path(tmp)
        from illustration_large import large_fit
        result=large_fit(source,args.splats,work,args.iters,args.refine)
        if result is None:
            model,report=automatic(source,args.splats,work,args.iters,args.refine,log)
            model,alpha_check=support_opacity(model,source,args.splats-int(model["background"][3]>=.5/255))
            report.update(alpha_check)
            from illustration_hybrid import fit_hybrid
            model,report["hybrid"]=fit_hybrid(model,source,args.splats,report["focal_regions"],
                                             work,args.iters,args.refine)
        else:
            model,report=result
        print("Hybrid selection:",report["hybrid"].get("status",report["hybrid"]["selected"]),flush=True)
        from illustration_small_accents import recover_accents
        from illustration_stroke_ends import trim_stroke_ends
        model,accents=recover_accents(quantize(model),source,args.splats,work)
        if accents:
            report["small_accents"]=accents
        from illustration_sprite_contours import fit_sprite_contours
        model,contours=fit_sprite_contours(model,source,args.splats,work)
        if contours:
            report["sprite_contours"]=contours
        model,edge_report=trim_stroke_ends(model,source)
        if edge_report:
            report["stroke_ends"]=edge_report
        from illustration_seam_cleanup import clean_triangle_seams
        model,seams=clean_triangle_seams(model,source,args.splats,work)
        if seams:
            report["triangle_seams"]=seams
        from illustration_paired_tips import restore_paired_tips
        model,tips=restore_paired_tips(model,source,args.splats,work)
        if tips:
            report["paired_silhouette_tips"]=tips
        from illustration_sprite_exchange import exchange_visible_controls
        model,sprite_exchange=exchange_visible_controls(model,source,args.splats,work)
        if sprite_exchange:
            report["sprite_control_exchange"]=sprite_exchange
        total=len(model["splats"])+int(model["background"][3]>=.5/255)
        if total>args.splats:raise RuntimeError("Native control budget exceeded")
        width=args.sprite_width or min(720,source.width)
        height=max(1,round(width/model["aspect_ratio"]))
        frame=compose(model,width,height)
        encode(frame).save(work/"native.png")
        report.update({"method":"automatic_illustration","input_size":list(source.size),
                       "budget":args.splats,"foreground_controls":len(model["splats"]),"controls":total,
                       "preview_size":[width,height],"preview_min_alpha":float(frame[...,3].min()),
                       "elapsed_seconds":round(time.monotonic()-start,2)})
        for name,data in (("native.json",model),("illustration-report.json",report)):
            (work/name).write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf8")
        (work/"native.lua").write_text(lua_module(model),encoding="utf8")
        for name in ("native.json","native.lua","native.png","illustration-report.json"):
            os.replace(work/name,folder/name)
    print(f"{total} native controls -> {folder}",flush=True)


if __name__=="__main__":
    main()
