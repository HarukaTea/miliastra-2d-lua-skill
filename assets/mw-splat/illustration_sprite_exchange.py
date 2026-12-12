# SPDX-License-Identifier: MPL-2.0
"""Spend low-budget sprite controls according to their contribution after overpaint."""
import numpy as np
from PIL import Image, ImageFilter

from illustration_contours import contour_bank
from illustration_fit import compose, quantize, reference, refine, render_in_order, search_row, visible, weights
from illustration_hybrid import protected
from illustration_small_accents import accuracy
from material_fidelity import erode
from low_count import pack_rows, unpack_row
from native_layers import refit_colors


def measures(frame, target, core, outside):
    alpha = frame[..., 3]
    delta = frame-target
    ink = delta[..., :3] - .5*delta[..., 3:]
    variation = sum(float(np.abs(np.diff(ink, axis=axis)).mean()) for axis in (0,1))
    return (float(accuracy(frame,target).mean()), variation,
            int(np.sum(core & (alpha<.90))), int(np.sum(outside & (alpha>.10))),
            int(np.sum((alpha>.5)!=(target[...,3]>.5))))


def settle_stack(model, source, target, importance, core, outside, view, work):
    dims = target.shape[1::-1]
    small_dims = view.shape[1::-1]
    source_frame = compose(model,*dims)
    start = measures(source_frame,target,core,outside)
    small = float(accuracy(compose(model,*small_dims),view).mean())
    score = start[0]+.36*start[1]
    best = model
    def consider(trial):
        nonlocal score,best
        frame = compose(trial,*dims)
        stats = measures(frame,target,core,outside)
        gain = stats[0]+.36*stats[1]
        if gain>=score-.000001 or stats[0]>start[0] or any(n>limit for n,limit in zip(stats[2:],start[2:])):
            return
        if accuracy(compose(trial,*small_dims),view).mean()>small+.000001:
            return
        best,score = trial,gain
    recolored = quantize(refit_colors(model,target,importance))
    consider(recolored)
    travel = np.array([5.,5.,.50,.50,.34,2.,2.,.28,.28,.28,.12])
    for _ in range(2):
        seed = best
        before = compose(seed,*dims)
        alpha = before[...,3]
        # Near-threshold cover must survive joint optimization, including tiny
        # pockets covered by a different layer after each exchange.
        priority = importance*(1.+6.*(core&(alpha<.97))+5.*(outside&(alpha>.032)))
        proposal = refine(seed,source,max(dims),175,work,priority=priority,movement=travel,
                          rate=.85,aa=1.5,edge=.36,clean_weight=.14)
        if len(proposal["splats"])!=len(seed["splats"]):
            break
        consider(proposal)
        if best is proposal:
            continue
        # A global proposal can improve remote marks while damaging just one
        # silhouette pixel. Compare individual moves in the real drawing.
        ranked = []
        previous_error = accuracy(before,target).sum()
        for i,row in enumerate(proposal["splats"]):
            stack = seed["splats"].copy()
            stack[i]=row
            benefit = previous_error-accuracy(compose({**seed,"splats":stack},*dims),target).sum()
            ranked.append((float(benefit),i))
        for _,i in sorted(ranked,reverse=True):
            old = np.asarray(unpack_row(seed["splats"][i],*dims))
            change = np.asarray(unpack_row(proposal["splats"][i],*dims))-old
            rows = best["splats"].copy()
            for fraction in (1.,.5,.2):
                params = old+fraction*change
                row = pack_rows({"splats":[seed["splats"][i]]},params[None,:],*dims)["splats"][0]
                rows[i]=row
                consider(quantize({**best,"splats":rows.copy()}))
        if best is seed:
            break
    return best


def exchange_visible_controls(model, source, budget, work):
    rows = model["splats"]
    if (not 6<=len(rows)<=48 or budget>48 or min(source.size)<10 or max(source.size)>320
            or source.getchannel("A").getextrema()[0]>=3 or any(protected(row) for row in rows)):
        return model, {}
    side = max(source.size)
    target = reference(source,side)
    dims = target.shape[1::-1]
    core = erode(target[...,3]>.98,2)
    outside = erode(target[...,3]<.012,2)
    if not outside.any() or not np.any(target[...,3]>.5):
        return model, {}
    view = reference(source,max(16,round(side*.43)))
    small_dims = view.shape[1::-1]
    base_weight = weights(target)
    frame = compose(model,*dims)
    initial = measures(frame,target,core,outside)
    score = initial[0]+.36*initial[1]
    small = float(accuracy(compose(model,*small_dims),view).mean())
    accepted = 0
    bank = contour_bank(source,side,work)
    for step in range(min(6,max(3,len(rows)//4))):
        frame, changes = visible(model,dims)
        error = accuracy(frame,target)
        # Pool a residual over its neighbours so one antialiased pixel does not
        # receive a whole control at the expense of a continuous feature.
        neighborhood = Image.fromarray(np.uint8(np.minimum(error*380,255))).filter(ImageFilter.GaussianBlur(1.6))
        importance = base_weight*(1.+3.*np.asarray(neighborhood,np.float32)/255)
        alpha = frame[...,3]
        importance *= 1.+2.8*(core&(alpha<.94))+2.8*(outside&(alpha>.08))
        costs = []
        for i,change in enumerate(changes):
            cost = 0.
            if change is not None:
                area,delta = change
                cost = float(((accuracy(frame[area]-delta,target[area])-error[area])*importance[area]).sum())
            costs.append(cost)
        best = model
        current_score = score
        current_small = small
        safe = []
        for i,change in enumerate(changes):
            if change is None:
                safe.append(i)
                continue
            area,delta=change
            if not np.any(core[area] & (alpha[area]>=.9) & (alpha[area]-delta[...,3]<.9)):
                safe.append(i)
        cuts = list(dict.fromkeys([*np.argsort(costs)[:3],*sorted(safe,key=costs.__getitem__)[:4]]))
        for cut in cuts:
            kept = model["splats"].copy()
            del kept[cut]
            levels = sorted({int(cut),len(kept)})
            under,through,blank = render_in_order({**model,"splats":kept},dims,levels)
            searches=[(level,importance) for level in levels]
            if cut in safe:
                # Explicitly search interior contrasts as well. Otherwise an
                # edge mismatch can win every proposal even when relocating
                # this layer there would expose a hole or spill off the sprite.
                interior = core & (blank[...,3]>.93)
                if interior.any():
                    searches.append((len(kept),importance*(.65+9.*interior)))
            for level,field in searches:
                offer = search_row(under[level],target-blank,through[level],field,work,
                                   13097+step*749+int(cut)*43+level,1200,bank)
                if offer is None:
                    continue
                draft = quantize({**model,"splats":kept[:level]+[offer[1]]+kept[level:]})
                if len(draft["splats"])!=len(kept)+1:
                    continue
                for candidate in (draft, refine(draft,source,side,95,work,priority=importance,
                        movement=np.array([2.,2.,.23,.23,.18,.75,.75,.15,.15,.15,.09]),
                        rate=.65,aa=1.35,edge=.42)):
                    if len(candidate["splats"])!=len(rows):
                        continue
                    result = measures(compose(candidate,*dims),target,core,outside)
                    merit = result[0]+.36*result[1]
                    if (merit>=current_score-.000012 or result[0]>=initial[0]
                            or result[2]>initial[2] or result[3]>initial[3] or result[4]>initial[4]):
                        continue
                    preview_error = float(accuracy(compose(candidate,*small_dims),view).mean())
                    if preview_error>small+.00001:
                        continue
                    best,current_score,current_small = candidate,merit,preview_error
        if best is model:
            break
        model,score,small = best,current_score,current_small
        accepted+=1
    from illustration_sprite_stems import recover_stems
    model,stems = recover_stems(model,target,core,outside,view)
    settled = settle_stack(model,source,target,base_weight,core,outside,view,work)
    return settled,{"exchanges":accepted,"stems":stems,"refined":settled is not model}
