# SPDX-License-Identifier: MPL-2.0
"""Recover a failed native fit with source islands, multi-size training and joint endpoint adjustment."""
import numpy as np

from display_polish import NativeDisplayCheck, polish_display, rank
from export_contour import exported_contour
from island_fit import island_seed
from local_projection import ProjectionFit
from low_count import removal_order, without
from multiscale_fit import fit_display_views
from native_layers import compose,native_report,quantize,required_fidelity
from outline_refine import BURR_THRESHOLD,finish_native_outline
from residual_layers import grow_paint
from strict_native import matte_error,rounded
from micro_detail import scaled_view


def recover_native(model,preview,report,reference,focus,width,preserve,measure,budget,smaller=None):
    proj=ProjectionFit(reference,focus,width,preserve)
    display=NativeDisplayCheck(reference,width)
    support=report["pixel_support"]
    source_view=scaled_view(reference,proj.edges.width)
    first_material=report["after"]
    base_color=matte_error(source_view,scaled_view(preview,proj.edges.width))
    original=model
    best=None
    attempts=0
    finalists=[]

    def inspect(candidate,name):
        nonlocal best,attempts
        candidate=quantize(candidate)
        count=len(candidate["splats"])+int(candidate["background"][3]>.001)
        if not 0<count<=budget:return None
        state=proj.inspect(candidate)
        merit,images,saved,direct,material=state
        frame=images.get((proj.w,proj.h))
        if frame is None:frame=compose(candidate,proj.w,proj.h)
        encoded=rounded(frame)
        stats={**measure(encoded),**material}
        result=native_report(candidate,stats,report["before"],support,name)
        issues=required_fidelity(result["review"],preserve)
        color=matte_error(source_view,scaled_view(encoded,proj.edges.width))
        # Reject erasing a real detail in exchange for a clean boundary.
        consistent=(color<=base_color+max(.006,.12*base_color)
                    and stats["contour_f1"]>=min(.98,first_material["contour_f1"]-.022)
                    and (not preserve or (stats["thin_coverage"]>=min(.96,first_material["thin_coverage"]-.035)
                                         and stats["inner_line_recall"]>=min(.93,first_material["inner_line_recall"]-.035))))
        peaks=[float(h.max()) for h in saved+direct]
        success=not issues and max(peaks)<=BURR_THRESHOLD and consistent
        if success and not display.small:
            success=not(rank(exported_contour(reference,encoded,width))[0] or rank(display.measure(candidate))[0])
        attempts+=1
        item=(merit+.28*stats["score"]+.72*color+.009*len(issues)+(0 if consistent else .65),
              candidate,frame,result,success)
        if best is None or (consistent and (success and not best[4] or success==best[4] and item[0]<best[0])):
            best=item
        return item

    def as_result(item):
        _,ir,pixels,stats,passed=item
        rough=exported_contour(reference,rounded(pixels),width)
        if rank(rough)[0] or rank(display.measure(ir))[0]:
            stats={**stats,"review":[*stats["review"],"edge_burr"]}
        stats={**stats,"outline":{"before":report["outline"]["after"],"after":rough,
                                  "changed":int(ir["splats"]!=original["splats"])},
               "recovery":{"trials":attempts,"passed":passed,"initial_method":report["method"]}}
        return ir,pixels,stats

    def project(item,steps):
        local=item
        for candidate in proj.refine(item[1],steps):
            tested=inspect(candidate,item[3]["method"]+"_projection")
            if tested is not None and (tested[4] or tested[0]<local[0]):local=tested
            if tested is not None and tested[4]:break
        return local

    base=inspect(model,report["method"])
    if base is None or base[4]:return model,preview,report
    proposed=project(base,12)
    if proposed[4]:return as_result(proposed)
    seeds=[base]
    if smaller is not None and 0<len(smaller["splats"])<budget:
        grown=grow_paint(smaller,reference,focus,budget)
        candidate=inspect(grown,"continued_detail")
        if candidate is not None:seeds.append(candidate)
    islands=island_seed(model,reference,focus,width,budget-int(model["background"][3]>.001))
    if islands is not None:
        candidate=inspect(islands,"connected_ink")
        if candidate is not None:seeds.append(candidate)
    n=len(model["splats"])
    if n>=4:
        release=max(1,min(8,round(n*.14)))
        retained=without(model,removal_order(model,reference,focus)[:release])
        candidate=inspect(grow_paint(retained,reference,focus,budget),"reallocated_ink")
        if candidate is not None:seeds.append(candidate)
    for seed in seeds:
        if seed[4]:return as_result(seed)
    for seed in seeds:
        group=[seed]
        for candidate in fit_display_views(seed[1],reference,focus,width,preserve,160):
            item=inspect(candidate,seed[3]["method"]+"_views")
            if item is None:continue
            if item[4]:return as_result(item)
            group.append(item)
        finalists.extend(sorted(group,key=lambda s:s[0])[:2])
    for item in sorted(finalists,key=lambda s:s[0])[:4]:
        trial=project(item,18)
        if trial[4]:return as_result(trial)
        if not required_fidelity(trial[3]["review"],preserve):
            ir,pixels,stats=trial[1:4]
            ir,pixels,stats=finish_native_outline(ir,pixels,stats,reference,focus,width,measure)
            found=inspect(ir,trial[3]["method"]+"_endpoints")
            if found and found[4]:return as_result(found)
            if found and not rank(exported_contour(reference,rounded(pixels),width))[0]:
                ir,pixels,stats,_=polish_display(ir,pixels,stats,reference,width,measure,preserve,display)
                found=inspect(ir,trial[3]["method"]+"_edge")
                if found and found[4]:return as_result(found)
    return as_result(best)
