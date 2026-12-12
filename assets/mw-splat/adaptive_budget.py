# SPDX-License-Identifier: MPL-2.0
"""Search per-image control budgets and publish just the selected strict export."""
import argparse
import json
import math
import os
from pathlib import Path
import shutil
import tempfile

import numpy as np
from PIL import Image

from micro_detail import scaled_view


def first_budget(path,display_width,ceiling):
    with Image.open(path) as im:
        rgba=np.asarray(im.convert("RGBA"),np.float32)/255
    alpha=rgba[...,3]
    ys,xs=np.where(alpha>0)
    if len(xs):
        rect=rgba[ys.min():ys.max()+1,xs.min():xs.max()+1]
        if np.max(np.ptp(rect,axis=(0,1)))<1/255:
            return 1
    rgba[...,:3]*=rgba[...,3:]
    width=max(1,min(display_width or rgba.shape[1],96,round(140*rgba.shape[1]/max(rgba.shape[:2]))))
    tile=scaled_view(rgba,width)
    variation=sum(float(np.abs(np.diff(tile,axis=axis)).max(axis=2).sum()) for axis in (0,1))
    return min(ceiling,max(4,min(44,round(.91*math.sqrt(variation)))))


def trial_data(report):
    edge=report["edge_gate"]
    saved,direct=edge["exported"],edge["native_display"]
    measured=report["fidelity_gate"]["exported"]
    detail={k:measured[k] for k in ("inner_line_recall","thin_coverage","flat_color_error",
                                     "translucent_alpha_error","color_rmse")}
    paint=report["native"].get("surface_finish",{}).get("paint_edge_after")
    if paint:
        detail["paint_edge_error"]=float(np.mean(paint))
    widths=report.get("display_detail",{})
    contrast=[v["inner_contrast"]["retained_contrast"] for v in widths.values()
              if v["inner_contrast"]["source_pairs"]>=24]
    if contrast:
        detail["display_contrast"]=float(np.mean(contrast))
    if widths:
        view=min(map(int,widths))
        offsets=[v["silhouette"]["p95_pixels"]*view/int(sw) for sw,v in widths.items()
                 if v["silhouette"]["p95_pixels"] is not None]
        if offsets:
            detail["outline_p95_display_pixels"]=max(offsets)
    return {"budget":report["budget"],"controls":report["native"]["controls"],
            "passed":edge["passed"] and report["fidelity_gate"]["passed"],
            "marks":[saved["burr_regions"],saved["burr_regions_2x"],direct["burr_regions"],direct["burr_regions_2x"]],
            "issues":report["fidelity_gate"]["issues"],"method":report["native"]["method"],
            "detail":detail,
            **({"regions_selected":report["region_budget"]["selected"]} if "region_budget" in report else {})}


def exact_grid_budget(args):
    if not getattr(args, "split_parts", False):
        return None
    with Image.open(args.input) as image:
        w, h = image.size
        shown = args.sprite_width or w
        if w*h > 12000 or shown % w or 2*max(shown, h*(shown//w)) > 320:
            return None
        if image.convert("RGBA").getcolors(min(args.splats+1,48)) is None:
            return None
    from fit_edges import normalised_rgba
    from part_fit import flat_rectangles
    from part_regions import SourceParts
    source=normalised_rgba(args.input)
    parts=SourceParts(source,args.splats)
    if parts.count < 2:
        return None
    compiled=flat_rectangles({},source,parts,args.splats)
    return len(compiled["splats"]) if compiled else None


def detail_choices(accepted):
    compare_paint=all("paint_edge_error" in item[0]["detail"] for item in accepted)
    compare_ink=all("display_contrast" in item[0]["detail"] for item in accepted)
    compare_outline=all("outline_p95_display_pixels" in item[0]["detail"] for item in accepted)
    def loss(record):
        m=record[0]["detail"]
        return (.50*(1-m["inner_line_recall"])+.36*(1-m["thin_coverage"])+.25*m["color_rmse"]
                +.18*m["flat_color_error"]+.20*m["translucent_alpha_error"]
                +(.38*m["paint_edge_error"] if compare_paint else 0.)
                +(.26*(1-m["display_contrast"]) if compare_ink else 0.)
                +(.07*min(2.,m["outline_p95_display_pixels"]) if compare_outline else 0.))
    anchor=min(accepted,key=loss)
    best=anchor[0]["detail"]
    eligible=[]
    for item in accepted:
        m=item[0]["detail"]
        if (m["inner_line_recall"]>=best["inner_line_recall"]-.035 and
            m["thin_coverage"]>=best["thin_coverage"]-.032 and m["color_rmse"]<=best["color_rmse"]+.009 and
            m["flat_color_error"]<=best["flat_color_error"]+.010 and
            m["translucent_alpha_error"]<=best["translucent_alpha_error"]+.008 and
            (not compare_paint or m["paint_edge_error"]<=best["paint_edge_error"]+.007) and
            (not compare_ink or m["display_contrast"]>=best["display_contrast"]-.042) and
            (not compare_outline or m["outline_p95_display_pixels"]<=best["outline_p95_display_pixels"]+.12)):
            eligible.append(item)
    return eligible,anchor


def fit_adaptive(args,run_fit):
    ceiling=args.splats
    exact=exact_grid_budget(args)
    start=args.start_splats or exact or first_budget(args.input,args.sprite_width,ceiling)
    output=args.output
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mw-budget-",dir=output) as temp:
        scratch=Path(temp)
        records={}
        def attempt(cap,warm=None,painted_seed=None):
            dst=scratch/str(cap)
            options=argparse.Namespace(**{**vars(args),"output":dst,"splats":cap})
            result={}
            try:
                extra={"painted_seed":painted_seed} if painted_seed is not None else {}
                run_fit(options,continuation=warm,result=result,**extra)
            except SystemExit as error:
                if error.code not in (3,4) or "report" not in result:raise
            summary=trial_data(result["report"])
            records[cap]=(summary,result,dst)
            print(f"Native budget {cap}: {summary['controls']} controls, "
                  f"{'accepted' if summary['passed'] else 'review'}",flush=True)
            return summary,result

        cap=start
        warm=None
        while True:
            data,result=attempt(cap,warm)
            if data["passed"] or cap==ceiling:break
            warm=result["model"]
            close=len(data["issues"])<=1 and sum(data["marks"])<=4
            ratio=1.4 if close else 1.67
            cap=min(ceiling,max(cap+4,round(cap*ratio)))
        if data["passed"]:
            # Fits are non-monotonic. Compare a smaller count explicitly and
            # retain the passing result even if the new experiment fails.
            limit=min(cap,data["controls"])
            below=[n for n in records if n<limit]
            lower=max(below,default=0)
            if limit-lower>=4:
                probe=max(1,(limit+lower)//2) if lower else max(1,round(.70*limit))
                if probe not in records:
                    attempt(probe,records[lower][1]["model"] if lower else None)
        if exact is not None and exact not in records:
            attempt(exact)
        if args.preserve_inner_detail and data["passed"] and cap<ceiling and exact is None:
            m=data["detail"]
            if (m["inner_line_recall"]<.92 or m["thin_coverage"]<.92 or
                m["flat_color_error"]>.043 or m["translucent_alpha_error"]>.040 or m.get("paint_edge_error",0.)>.075
                or m.get("display_contrast",1.)<.76 or m.get("outline_p95_display_pixels",0.)>.60):
                higher=min(ceiling,max(cap+4,round(cap*1.6)))
                if higher not in records:
                    region=result["report"].get("region_budget",{})
                    seed=result if region.get("selected") and region.get("backend")=="opaque_components" else None
                    attempt(higher,result["model"],painted_seed=seed)
        attempts=[r[0] for r in records.values()]
        accepted=[r for r in records.values() if r[0]["passed"]]
        def detail(r):
            return r[1]["report"]["native"]["after"]["score"]
        def exact_result(report):
            return report["edge_gate"]["native_display"].get("reference_sampling")=="exact_integer_pixel_grid"
        comparison=None
        if accepted:
            eligible=[r for r in accepted if exact_result(r[1]["report"])]
            if not eligible and args.preserve_inner_detail:
                eligible,anchor=detail_choices(accepted)
                comparison={"reference_controls":anchor[0]["controls"],"comparable_controls":[r[0]["controls"] for r in eligible],
                            "smallest_passing_controls":min(r[0]["controls"] for r in accepted)}
            data,result,source=min(eligible or accepted,key=lambda r:(r[0]["controls"],detail(r)))
        else:
            data,result,source=min(records.values(),key=lambda r:(len(r[0]["issues"])+sum(r[0]["marks"]),
                                                                  detail(r)))
        report=result["report"]
        report["adaptive_budget"]={"limit":ceiling,"first":start,"selected_budget":data["budget"],
                                   "selected_controls":data["controls"] if accepted else None,"trials":attempts,
                                   "exact_grid_budget":exact,
                                   "selection":("pixel_exact" if accepted and exact_result(report) else
                                                "preserved_detail" if comparison and data["controls"]>comparison["smallest_passing_controls"] else
                                                "smallest_passing_trial" if accepted else "review")}
        if comparison:
            report["adaptive_budget"]["detail_comparison"]=comparison
        content=json.dumps(report,ensure_ascii=False,indent=2)+"\n"
        if not accepted:
            review=Path(tempfile.mkdtemp(prefix="edge-review-",dir=output))
            shutil.copyfile(result["review"]/"candidate.png",review/"candidate.png")
            (review/"report.json").write_text(content,encoding="utf-8")
            print(f"No accepted fit up to {ceiling} controls. Diagnostic preview: {review}",flush=True)
            raise SystemExit(3 if not report["edge_gate"]["passed"] else 4)
        (source/"report.json").write_text(content,encoding="utf-8")
        for name in ("render.png","render_outlined.png","splats.json","native.json","native.lua","native.png","report.json"):
            os.replace(source/name,output/name)
        print(f"Wrote {data['controls']} native controls, with a ceiling of {ceiling}, to {output}",flush=True)
