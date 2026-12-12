# SPDX-License-Identifier: MPL-2.0
"""Polish an accepted native model using its opaque core and painted interior boundaries."""
import numpy as np
from PIL import ImageFilter

from contour_exchange import alternatives, sampled_coverage, visible_stack
from display_polish import at_display_size
from local_projection import grey_matte
from low_count import pack_rows, unpack_row
from material_fidelity import EdgeCheck, MaterialCheck
from micro_detail import scaled_view
from native_layers import native_report, quantize, required_fidelity
from outline_refine import ContourCheck, filtered
from strict_native import matte_error, rounded


class SurfaceReview:
    def __init__(self, target, width, measure, previous, preserve):
        self.target=target
        self.h,self.w=target.shape[:2]
        self.width=width or self.w
        self.measure=measure
        self.previous=previous
        self.preserve=preserve
        self.references={sw:target if sw==self.w else scaled_view(target,sw)
                         for sw in dict.fromkeys((self.w,self.width,2*self.width))}
        self.material={sw:MaterialCheck(ref) for sw,ref in self.references.items()}
        self.outer={sw:(ref[...,3]>.06)&(filtered(ref[...,3],ImageFilter.MinFilter(3))<.90)
                    for sw,ref in self.references.items()}
        self.edges=EdgeCheck(target,width)
        self.contour=ContourCheck(target,self.width)

    def inspect(self,model):
        frames={sw:at_display_size(model,sw,ref.shape[0]) for sw,ref in self.references.items()}
        frame=frames[self.w]
        raw=rounded(frame)
        stats={**self.measure(raw),**self.material[self.w].measure(raw),**self.edges.measure(raw)}
        report=native_report(model,stats,self.previous["before"],self.previous["pixel_support"],self.previous["method"])
        saved=self.contour.measure(raw)
        direct=self.contour.measure(None,draw_at=lambda sw:frames[sw])
        holes=[int(np.count_nonzero(m.solid&(rounded(frames[sw])[...,3]<.90))) for sw,m in self.material.items()]
        mattes=np.array([matte_error(self.references[sw],p) for sw,p in frames.items()])
        outer_loss=np.array([np.maximum(0.,self.references[sw][...,3]-p[...,3])[self.outer[sw]].mean()
                             if self.outer[sw].any() else 0. for sw,p in frames.items()])
        issues=required_fidelity(report["review"],self.preserve)
        edge_ok=not any(g[k] for g in (saved,direct) for k in ("burr_regions","burr_regions_2x"))
        return dict(frame=frame,frames=frames,stats=stats,report=report,holes=holes,mattes=mattes,saved=saved,
                    direct=direct,outer_loss=outer_loss,edge_ok=edge_ok,issues=issues,clean=edge_ok and not issues)

    @staticmethod
    def comparable(new,base,*,partial_core=False):
        if not new["edge_ok"] or (new["issues"] and not (partial_core and set(new["issues"])=={"holes_below_90pct"})):
            return False
        if np.any(np.array(new["holes"])>base["holes"]):
            return False
        if np.any(new["mattes"]>base["mattes"]+.002):
            return False
        stats,old=new["stats"],base["stats"]
        return (all(stats[k]<=old[k]+tol for k,tol in (("flat_color_error",.0015),("flat_roughness",.0015),
                    ("translucent_alpha_error",.001),("gap_fill",.0025),("color_rmse",.0025))) and
                all(stats[k]>=old[k]-tol for k,tol in (("contour_f1",.0025),("inner_line_recall",.007),
                    ("thin_coverage",.0035))) and
                np.all(new["outer_loss"]<=base["outer_loss"]+.003))


def core_proposals(model,frame,review,floor):
    source=review.target
    h,w=source.shape[:2]
    solid=review.material[w].solid
    weak=solid&(rounded(frame)[...,3]<floor)
    if not weak.any():return []
    # Keep every at-risk point, its true neighbouring contours and a bounded
    # sample of the rest of the sprite, including the transparent exterior.
    local=filtered(weak.astype(np.float32),ImageFilter.MaxFilter(9))>0
    active=np.flatnonzero((source[...,3]+frame[...,3]).ravel()>.008)
    headroom=min(.995,floor+.045)
    risk=np.flatnonzero((solid&(frame[...,3]<headroom)).ravel())
    nearby=np.flatnonzero(local)
    ids=np.unique(np.r_[risk,nearby[::max(1,len(nearby)//1400)],active[::max(1,len(active)//950)]])
    y,x=np.divmod(ids,w)
    critical=weak[y,x]
    core=solid[y,x]
    rows=model["splats"]
    params=np.array([unpack_row(r,w,h) for r in rows])
    kinds=np.array([r.get("kind","splat") for r in rows])
    colors=np.array([r["color"] for r in rows],np.float32)
    masks,prefix,through=visible_stack(params,kinds,x,y,(1.,1.),colors,model["background"])
    exposure=through[:,critical]*(1-prefix[:,critical,3])
    score=(exposure*masks[:,critical]*(1-colors[:,3:])).sum(axis=1)
    score+=(exposure*(1-masks[:,critical])*colors[:,3:]*(masks[:,critical]>.015)).sum(axis=1)
    candidates=[]
    current=frame[y,x]
    ref=source[y,x]
    for i in np.argsort(-score)[:8]:
        if score[i]<1.e-6:continue
        variants,brushes=alternatives(params[i],kinds[i],w/review.width)
        subset=brushes==kinds[i]
        variants=variants[subset];brushes=brushes[subset]
        # The smallest useful increase in ink alpha can be far below a generic
        # geometry step. Include the observed deficit divided by its visibility.
        slope=masks[i,critical]*exposure[i]
        need=(min(.99,floor+.013)-current[critical,3])/np.maximum(slope,1.e-7)
        steps=np.unique(np.ceil(255*(colors[i,3]+need[slope>.012])).clip(1,255))/255
        if len(steps):
            extra=np.repeat(params[i:i+1],len(steps),axis=0);extra[:,10]=steps
            variants=np.concatenate((variants,extra));brushes=np.r_[brushes,np.repeat(kinds[i],len(steps))]
        kern=sampled_coverage(variants,brushes,x,y,(1.,1.))
        alpha=variants[:,10].astype(np.float32)
        inks=np.column_stack((variants[:,7:10]*alpha[:,None],alpha)).astype(np.float32)
        original=masks[i,:,None]*(colors[i]-colors[i,3]*prefix[i])
        delta=(kern[...,None]*(inks[:,None,:]-alpha[:,None,None]*prefix[i])-original)*through[i,:,None]
        pixels=current+delta
        boundary=(np.ceil(floor*255)-.5)/255
        count=(pixels[:,core,3]<boundary).sum(axis=1)
        hollow=np.maximum(0.,headroom-pixels[:,core,3])
        error=np.sum(grey_matte(pixels-ref)**2,axis=(1,2))+18*np.sum(hollow*hollow,axis=1)
        error+=.45*np.sum(delta**2,axis=(1,2))
        for j in np.lexsort((error,count))[:4]:
            if count[j]>=critical.sum():continue
            row=pack_rows({"splats":[rows[i]]},variants[j:j+1],w,h)["splats"][0]
            candidates.append((int(count[j]),float(error[j]),int(i),row))
    return sorted(candidates,key=lambda v:v[:2])


def fill_core(model,state,review,base):
    moves=0
    solid=review.material[review.w].solid
    if not state["holes"][0]:return model,state,0
    for floor in (.90,.96):
        def count(check):
            return int(np.count_nonzero(rounded(check["frame"])[...,3][solid]<floor))
        for _ in range(12):
            remaining=count(state)
            if not remaining:break
            proposals=core_proposals(model,state["frame"],review,floor)
            best=None
            for approx,_,i,row in proposals:
                if best is not None and approx>best[0][0]:break
                rows=list(model["splats"]);rows[i]=row
                candidate=quantize({**model,"splats":rows})
                check=review.inspect(candidate)
                short=count(check)
                if (short>=remaining or np.any(np.array(check["holes"])>state["holes"]) or
                    check["stats"]["opaque_shortfall"]>state["stats"]["opaque_shortfall"] or
                    not review.comparable(check,base,partial_core=True)):continue
                rank=(short,sum(check["holes"]),float(check["mattes"].sum()),check["stats"]["opaque_shortfall"])
                if best is None or rank<best[0]:best=rank,candidate,check
            if best is None:break
            _,model,state=best;moves+=1
    return model,state,moves


def finish_surface(model,frame,previous,target,width,preserve,measure,layout,regions,ceiling):
    """Return a checked refinement, retaining the original candidate on a miss."""
    fragmented=bool(layout and regions and regions["selected"] and regions.get("backend")=="opaque_components")
    if layout is None and not previous["after"]["holes_below_90pct"]:return model,frame,previous
    if not model["splats"] or model.get("pixel_grid"):return model,frame,previous
    review=SurfaceReview(target,width,measure,previous,preserve)
    start=review.inspect(model)
    if not start["edge_ok"] or set(start["issues"])-{"holes_below_90pct"}:return model,frame,previous
    refined,current,core_moves=fill_core(model,start,review,start)
    if not current["clean"]:return model,frame,previous
    facets=allocations=0;info={"widths":list(review.references),"core_before":start["holes"]}
    if layout is not None:
        from facet_finish import paint_errors
        before=paint_errors(review,current)
        errors=before
        if fragmented:
            from facet_finish import allocate_facet,polish_facets
            candidate,inspection,facets=polish_facets(refined,current,review,layout)
            candidate,inspection,allocations=allocate_facet(candidate,inspection,review,layout,ceiling)
            errors=paint_errors(review,inspection)
            if (review.comparable(inspection,start) and np.mean(errors)<=np.mean(before)+1.e-7 and
                np.all(errors<=before+.001)):
                refined,current=candidate,inspection
            else:
                facets=allocations=0;errors=before
        info.update(paint_edge_before=before.tolist(),paint_edge_after=errors.tolist())
    if not (core_moves or facets or allocations) and layout is None:return model,frame,previous
    info.update(core_after=current["holes"],core_edits=core_moves,painted_parts=facets,budget_exchanges=allocations)
    report={**previous,**current["report"],"outline":{**previous["outline"],"after":current["saved"]},"surface_finish":info}
    return refined,current["frame"],report


def extend_painted_seed(seed,current,target,width,measure,layout,ceiling):
    """Use spare controls on an already accepted fragmented fit and compare the full redraw."""
    from copy import deepcopy
    from facet_finish import allocate_facet,paint_errors
    old=seed["report"]["native"]
    review=SurfaceReview(target,width,measure,old,True)
    start=review.inspect(seed["model"])
    if not start["clean"]:return None
    model,result,edits=allocate_facet(seed["model"],start,review,layout,ceiling)
    if not edits or not result["clean"]:return None
    before=paint_errors(review,start)
    after=paint_errors(review,result)
    rival=review.inspect(current)
    if rival["clean"]:
        # Compare two actual higher-budget candidates at the same display sizes.
        compare=paint_errors(review,rival)
        diff=after-compare
        if (diff.mean()>=-.001 or np.max(diff)>.0025 or np.any(result["mattes"]>rival["mattes"]+.003)
            or np.any(np.array(result["holes"])>rival["holes"])
            or result["stats"]["thin_coverage"]<rival["stats"]["thin_coverage"]-.035
            or result["stats"]["inner_line_recall"]<rival["stats"]["inner_line_recall"]-.025):
            return None
    info={"seed_controls":old["controls"],"widths":list(review.references),"core_before":start["holes"],
          "core_after":result["holes"],"core_edits":0,"painted_parts":0,"budget_exchanges":edits,
          "paint_edge_before":before.tolist(),"paint_edge_after":after.tolist()}
    report={**old,**result["report"],"outline":{**old["outline"],"after":result["saved"]},"surface_finish":info}
    region=deepcopy(seed["report"]["region_budget"])
    region["seed_ceiling"]=region["ceiling"];region["ceiling"]=ceiling
    return model,result["frame"],report,region
