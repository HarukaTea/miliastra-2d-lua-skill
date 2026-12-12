# SPDX-License-Identifier: MPL-2.0
"""Fit mw_splat images using edge-weighted training and edge-aware selection."""

import argparse
import json
import math
import os
from pathlib import Path

import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from ramp_refine import encode, render, sharpen
from micro_detail import refine_sprite, reallocate_details, sprite_score
from joint_refine import step_pass
from low_count import refine_low_count


def normalised_rgba(filename):
    with Image.open(filename) as im:
        rgba=np.asarray(im.convert("RGBA"), dtype=np.float32)/255
    return np.concatenate((rgba[..., :3]*rgba[..., 3:4], rgba[..., 3:4]), axis=-1)


def gradient(values):
    dy = np.diff(values, axis=0, append=values[-1:])
    dx = np.diff(values, axis=1, append=values[:, -1:])
    return dx, dy


def strength(dx, dy):
    return np.sqrt(dx**2+dy**2).max(axis=-1)


def gaussian(channel, radius):
    raster = Image.fromarray(np.uint8(np.clip(channel, 0, 1)*255))
    return np.asarray(raster.filter(ImageFilter.GaussianBlur(radius)), dtype=np.float32)/255


def edge_weights(target, focus, emphasis):
    dx, dy = gradient(target)
    edge = strength(dx, dy)
    luma = target[..., :3] @ np.array([.2126, .7152, .0722], dtype=np.float32)
    # This contrast term catches both sides of a wider paint band and avoids
    # having the one-pixel gradient consume the entire training signal.
    band = np.abs(luma-gaussian(luma, 2.2))
    raw = np.clip(3.3*edge+2.5*band, 0, 1)
    spread = Image.fromarray(np.uint8(raw*255)).filter(ImageFilter.MaxFilter(3))
    protection = np.asarray(spread, dtype=np.float32)/255
    weight = (1 + emphasis*protection) * (1 + 1.4*focus)
    scale = 255 / (1 + emphasis) / (1 + 1.4*float(focus.max()))
    return Image.fromarray(np.uint8(np.rint(np.clip(weight*scale, 1, 255))))


def interior_focus(target):
    coverage=target[...,3]
    opaque=np.clip((coverage-.86)/.12,0,1)
    horizontal,vertical=gradient(target[...,:3])
    alpha_x,alpha_y=gradient(coverage)
    contrast=strength(horizontal,vertical)
    contrast*=opaque*np.clip(1-8*np.maximum(np.abs(alpha_x),np.abs(alpha_y)),0,1)
    return np.clip(gaussian(np.clip(contrast*4,0,1),1.15)*1.5,0,1)*opaque


def score(target, candidate, focus):
    if target.shape != candidate.shape:
        raise ValueError("The fitting output dimensions differ from the source")
    tx, ty = gradient(target)
    px, py = gradient(candidate)
    true_edges = strength(tx, ty)
    output_edges = strength(px, py)
    selected = 1 + 2*focus
    color = math.sqrt(float(np.average(np.mean((target-candidate)**2, axis=-1), weights=selected)))
    edge_error = strength(tx-px, ty-py)
    detail_weight = selected * (.12+np.minimum(1, 8*true_edges))
    detail = float(np.average(edge_error, weights=detail_weight))
    false_edge = float(np.average(np.maximum(0, output_edges-true_edges-.018), weights=selected))
    spill = float(candidate[...,3][target[...,3]<.01].sum()/max(1, float(target[...,3].sum())))
    return {
        "score": color + 1.1*detail + .45*false_edge + .20*spill,
        "color_rmse": color,
        "edge_error": detail,
        "false_edge_energy": false_edge,
        "alpha_spill": spill,
    }


def outline_on(image,ir):
    output=image.copy()
    draw=ImageDraw.Draw(output,"RGBA")
    width,height=image.size
    for row in ir["splats"]:
        px,py=row["pos"]
        rx,ry=(.5*n*s*d for n,s,d in zip(row["size"],row["scale"],(width,height)))
        c,s=math.cos(row["rot"]),math.sin(row["rot"])
        frame=[(px*width+c*x-s*y,(1-py)*height-s*x-c*y)
               for x,y in ((-rx,-ry),(rx,-ry),(rx,ry),(-rx,ry),(-rx,-ry))]
        draw.line(frame,fill=(110,88,75,140),width=1)
    return output

def fit(args, *, continuation=None, result=None, painted_seed=None):
    export_budget = args.splats
    if getattr(args, "working_splats", None) is not None:
        args = argparse.Namespace(**{**vars(args), "splats": args.working_splats, "working_splats": None})
    native_requested = getattr(args, "native_shapes", False)
    require_clean = getattr(args, "require_clean_edges", None)
    if require_clean is None:
        require_clean = native_requested
    target = normalised_rgba(args.input)
    if min(target.shape[:2]) < 2 or not target[...,3].any():
        raise ValueError("The input must have visible pixels and be at least 2×2")
    if args.focus:
        with Image.open(args.focus) as mask:
            focus=np.asarray(mask.convert("L"), dtype=np.float32)/255
        if focus.shape != target.shape[:2]:
            raise ValueError("The focus mask must match the input dimensions")
    else:
        focus = np.zeros(target.shape[:2], dtype=np.float32)
    detail_focus=np.maximum(focus,interior_focus(target)) if args.preserve_inner_detail else focus

    def measure(image, *, quantized=False):
        if quantized:
            rgba=np.asarray(encode(image),dtype=np.float32)/255
            image=np.concatenate((rgba[...,:3]*rgba[...,3:4],rgba[...,3:4]),axis=-1)
        if args.sprite_width:
            return sprite_score(target,image,args.sprite_width,focus,interior=args.preserve_inner_detail)
        return score(target,image,focus)

    def comparable(trial,base):
        spill=trial["alpha_spill"]<=base["alpha_spill"]+.001
        if args.sprite_width:
            return spill and trial["edge_error"]<=base["edge_error"]*1.003
        return spill

    args.output.mkdir(parents=True,exist_ok=True)
    trials=[]
    height,width=target.shape[:2]
    with tempfile.TemporaryDirectory(prefix="mw-splat-",dir=args.output) as scratch:
        working=Path(scratch)
        records=[]
        for attempt in range(args.attempts):
            # Compare against a full-budget unweighted run before trying the
            # smaller base shapes with a reserve for fine details.
            emphasis=(0.,3.5,7.0,1.8)[attempt%4]
            seed=args.seed+attempt*17
            reserve=0
            if args.sprite_width:
                reserve=(0,args.splats//10,args.splats//5,0)[attempt%4]
                reserve=min(18,reserve)
                emphasis=(0.,0.,0.,1.8)[attempt%4]
                if reserve:
                    seed=args.seed+(132 if attempt%4==1 else 0)+attempt//4
            base_budget=args.splats-reserve
            folder=working/f"trial-{attempt}"
            folder.mkdir()
            args_buffer=[str(args.learn.resolve()),"--input",str(args.input.resolve()),"--splats",str(base_budget),
                         "--iters",str(args.iters),"--refine",str(args.refine),"--seed",str(seed),
                         "--output",str(folder.resolve())]
            if emphasis:
                weights=folder/"weights.png"
                edge_weights(target,detail_focus,emphasis).save(weights)
                args_buffer.extend(("--weights",str(weights.resolve())))
            elif reserve and args.preserve_inner_detail:
                weights=folder/"weights.png"
                edge_weights(target,detail_focus,.45).save(weights)
                args_buffer.extend(("--weights",str(weights.resolve())))
            env={**os.environ,"RUST_LOG":os.environ.get("RUST_LOG","warn")}
            subprocess.run(args_buffer,check=True,env=env)
            ir=json.loads((folder/"splats.json").read_text(encoding="utf-8"))
            if len(ir["splats"])!=base_budget:
                raise RuntimeError(f"Expected {base_budget} splats, got {len(ir['splats'])}")
            image=normalised_rgba(folder/"render.png")
            agreement=None
            if reserve:
                agreement=math.sqrt(float(np.mean((image-render(ir,width,height))**2)))
            before=measure(image)
            method="learn"
            if reserve and agreement<.003:
                fitted,rendered=refine_sprite(ir,target,detail_focus,args.splats,args.sprite_width)
                refined=measure(rendered,quantized=True)
                if len(fitted["splats"])>len(ir["splats"]) and refined["score"]<before["score"] and comparable(refined,before):
                    ir,image,method=fitted,rendered,"detail_splats"
            trial={"attempt":attempt,"seed":seed,"base_splats":base_budget,
                   "edge_emphasis":emphasis,"method":method,"before_detail_score":before["score"],
                   "renderer_rmse":agreement,"splats":len(ir["splats"]),**measure(image,quantized=method!="learn")}
            records.append((trial,folder,ir,image))
            trials.append(trial)
            print(json.dumps(trial),flush=True)

        allowed=[row for row in records if comparable(row[0],trials[0])]
        choice,winner,ir,image=min(allowed,key=lambda row:row[0]["score"])
        agreement=choice["renderer_rmse"]
        if agreement is None:
            agreement=math.sqrt(float(np.mean((image-render(ir,width,height))**2)))
        refinement={"applied":False,"renderer_rmse":agreement}
        if agreement<.003:
            changed_ir,new_image,changes=sharpen(ir,target,detail_focus)
            ramp_metrics=measure(new_image,quantized=True)
            variants=[(ramp_metrics,changed_ir,new_image,changes,"ramp")]
            if args.sprite_width and args.splats>=12:
                quantity=min(12,args.splats//8)
                replaced,pixels=reallocate_details(ir,target,detail_focus,args.splats,args.sprite_width,quantity)
                variants.append((measure(pixels,quantized=True),replaced,pixels,quantity,"reallocated"))
            if args.preserve_inner_detail:
                trimmed,pixels,count=sharpen(ir,target,detail_focus,trim_alpha=.22)
                variants.append((measure(pixels,quantized=True),trimmed,pixels,count,"trimmed_outline"))
            better=[item for item in variants if item[3] and item[0]["score"]<choice["score"]
                    and item[0]["edge_error"]<choice["edge_error"] and comparable(item[0],choice)
                    and comparable(item[0],trials[0])]
            if better:
                measured,ir,image,count,method=min(better,key=lambda item:item[0]["score"])
                refinement.update(applied=True,method=method,changed_splats=count,metrics=measured)
        joint=[]
        if args.sprite_width and agreement<.003:
            current=measure(image,quantized=True)
            for step in (.52,.24,.11)[:args.joint_passes]:
                proposal,actual,changed=step_pass(ir,target,detail_focus,args.sprite_width,step)
                tested=measure(actual,quantized=True)
                passed=bool(changed and tested["score"]<current["score"] and comparable(tested,current)
                            and tested["edge_error"]<=current["edge_error"]
                            and comparable(tested,trials[0]))
                joint.append({"step":step,"changed_splats":changed,"accepted":passed,**tested})
                if passed:
                    ir,image,current=proposal,actual,tested
        low_count={"applied":False}
        if args.splats<=64 and not getattr(args,"skip_low_count",False) and agreement<.003:
            ir,image,low_count=refine_low_count(ir,target,detail_focus,args.sprite_width,
                                               args.preserve_inner_detail,measure,image)
        native_seed=ir
        if "after_splats" in low_count:
            from outline_refine import repair_outline
            clean,pixels,edge_report=repair_outline(ir,render(ir,width,height),target,detail_focus,
                                                    args.sprite_width,measure,native=False)
            low_count["outline"]=edge_report
            if edge_report["changed"]:
                ir,image=clean,pixels
                low_count.update(applied=True,after_splats=len(ir["splats"]))
        assert 0<len(ir["splats"])<=args.splats
        if choice["method"]!="learn" or refinement["applied"] or any(step["accepted"] for step in joint) or low_count["applied"]:
            (winner/"splats.json").write_text(json.dumps(ir),encoding="utf-8")
            preview=encode(image)
            preview.save(winner/"render.png")
            outline_on(preview,ir).save(winner/"render_outlined.png")
        rendered=normalised_rgba(winner/"render.png")
        report={"budget":args.splats,"splats":len(ir["splats"]),"display_width":args.sprite_width,
                "baseline":trials[0],"chosen":choice,"refinement":refinement,"joint":joint,
                "exported":measure(rendered),"trials":trials,"low_count":low_count}
        if native_requested:
            from native_layers import lua_module,make_native,required_fidelity
            from accent_fit import finish_accents
            from outline_refine import finish_native_outline
            edge_candidates = [] if require_clean and args.splats <= 64 else None
            native,preview,stats=make_native(native_seed,target,detail_focus,args.sprite_width,
                                             args.preserve_inner_detail,measure,args.splats,edge_candidates=edge_candidates)
            native,preview,stats=finish_accents(native,preview,stats,target,detail_focus,args.sprite_width,
                                                args.preserve_inner_detail,measure,args.splats)
            native,preview,stats=finish_native_outline(native,preview,stats,target,detail_focus,args.sprite_width,measure)
            if require_clean:
                from display_polish import NativeDisplayCheck,polish_display,rank
                display_check=NativeDisplayCheck(target,args.sprite_width)
            parts = None
            fragment_layout = None
            early_pass = False
            if require_clean and getattr(args, "split_parts", False):
                from part_fit import split_candidate
                from part_regions import SourceParts
                parts = SourceParts(target, args.splats)
                exact_model, exact_preview, exact_stats, attempt = split_candidate(
                    native, preview, stats, target, detail_focus, args.sprite_width,
                    args.preserve_inner_detail, measure, args.splats, parts=parts, exact_only=True)
                early_pass = (attempt["selected"] and not attempt["candidate"]["issues"]
                              and not any(attempt["candidate"]["burr_regions"]))
                if early_pass:
                    native, preview, stats = exact_model, exact_preview, exact_stats
                    report["region_budget"] = attempt
            if require_clean and not early_pass and args.splats<=192 and display_check.small:
                from island_budget import FragmentLayout,fragment_candidate
                fragment_layout=FragmentLayout.detect(target,args.sprite_width)
                if fragment_layout is not None:
                    for foreground in (False,True):
                        fragments=fragment_candidate(native,preview,stats,target,detail_focus,args.sprite_width,
                                                     args.preserve_inner_detail,measure,args.splats,display_check,
                                                     fragment_layout,foreground=foreground)
                        if fragments is not None:
                            native,preview,stats,report["region_budget"]=fragments
                            early_pass=True
                            break
            if edge_candidates is not None and not early_pass:
                from export_contour import exported_contour
                from strict_native import CleanNativeSearch,rounded
                inspected = exported_contour(target,rounded(preview),args.sprite_width)
                need_alternative=bool(rank(inspected)[0] or required_fidelity(stats["review"],args.preserve_inner_detail))
                if not need_alternative:
                    native,preview,stats,screen=polish_display(native,preview,stats,target,args.sprite_width,measure,
                                                              args.preserve_inner_detail,display_check)
                    need_alternative=bool(rank(screen)[0])
                if need_alternative:
                    search = CleanNativeSearch(target,detail_focus,args.sprite_width,args.splats,measure,stats,preview,
                                               args.preserve_inner_detail,display_check)
                    edge_candidates.append(("preferred_native",native))
                    edge_candidates.extend(("initial_" + str(item[0]["attempt"]),item[2]) for item in records)
                    edge_candidates.append(("repaired_splats",ir))
                    alternative = search.choose(edge_candidates)
                    compact_budget = None
                    smaller = max(4,round(.64 * args.splats))
                    if not getattr(args,"auto_budget",False) and args.splats >= 8 and (alternative is None or alternative[2]["controls"] > smaller):
                        compact_budget = smaller
                        compact_path = working / "compact"
                        compact_args = argparse.Namespace(**{**vars(args),"splats":compact_budget,"output":compact_path,
                                                              "require_clean_edges":False})
                        fit(compact_args)
                        compact_model = json.loads((compact_path / "native.json").read_text(encoding="utf-8"))
                        compact = search.choose([("compact_clean",compact_model)])
                        if compact is not None and (alternative is None or compact[2]["controls"] < alternative[2]["controls"]):
                            alternative = compact
                    report["strict_search"] = {"tested":search.tested,"compact_budget":compact_budget,
                                               "selected":alternative[2]["method"] if alternative else None}
                    if alternative is not None:
                        native,preview,stats = alternative
            if require_clean and args.splats<=192 and not early_pass:
                from export_contour import exported_contour
                from recover_native import recover_native
                from strict_native import rounded
                needs_recovery=(required_fidelity(stats["review"],args.preserve_inner_detail)
                                or rank(exported_contour(target,rounded(preview),args.sprite_width))[0]
                                or rank(display_check.measure(native))[0])
                if needs_recovery:
                    native,preview,stats=recover_native(native,preview,stats,target,detail_focus,args.sprite_width,
                                                        args.preserve_inner_detail,measure,args.splats,continuation)
            if parts is not None and not early_pass:
                native, preview, stats, report["region_budget"] = split_candidate(
                    native, preview, stats, target, detail_focus, args.sprite_width,
                    args.preserve_inner_detail, measure, args.splats, parts=parts)
            if require_clean and not early_pass and args.splats<=192 and display_check.small:
                from export_contour import exported_contour
                from strict_native import rounded
                if (required_fidelity(stats["review"],args.preserve_inner_detail)
                    or rank(exported_contour(target,rounded(preview),args.sprite_width))[0]
                    or rank(display_check.measure(native))[0]):
                    from contour_exchange import exchange_contours
                    native,preview,stats=exchange_contours(native,preview,stats,target,detail_focus,args.sprite_width,
                                                           args.preserve_inner_detail,measure,budget=args.splats,parts=parts)
            region=report.get("region_budget")
            if (require_clean and args.preserve_inner_detail and args.splats<=192 and display_check.small
                and max(width,height)<=320 and width*height<=48000):
                from surface_finish import finish_surface
                native,preview,stats=finish_surface(native,preview,stats,target,args.sprite_width,args.preserve_inner_detail,
                                                     measure,fragment_layout,region,args.splats)
                if painted_seed is not None and fragment_layout is not None and not native.get("pixel_grid"):
                    from surface_finish import extend_painted_seed
                    extended=extend_painted_seed(painted_seed,native,target,args.sprite_width,measure,fragment_layout,args.splats)
                    if extended:
                        native,preview,stats,region=extended
                        report["region_budget"]=region
            if (require_clean and args.preserve_inner_detail and parts is not None and display_check.small
                and fragment_layout is None and 12<=args.splats<=192 and max(width,height)<=192):
                from flat_paint_finish import finish_flat_paint
                native,preview,stats=finish_flat_paint(native,preview,stats,target,detail_focus,args.sprite_width,
                                                       args.splats,measure,display_check)
                if stats.get("flat_paint") and region and region["selected"]:
                    from part_fit import layer_costs
                    ownership=layer_costs(native,parts,np.ones_like(parts.labels,dtype=np.float32))
                    for i,owner,_ in ownership:
                        native["splats"][i]["part"]=owner
                    region["flat_paint_controls"]=stats["controls"]
            paint_pass = None
            painted = getattr(args, "painted_art", False) and require_clean
            ordinary_paint = (painted and display_check.small and not native.get("pixel_grid")
                              and fragment_layout is None and 24 <= stats["controls"] <= 384
                              and max(width, height) <= 256)
            if painted and (ordinary_paint or args.splats != export_budget):
                from compress_art import optimize_program
                candidate = optimize_program(native, target, focus, args.sprite_width, export_budget,
                                             {"seed_method": "painted_png", "working_budget": args.splats},
                                             preserve_detail=ordinary_paint, automatic=False,
                                             learn=args.learn, scratch=working)
                if candidate[0][:2] == (0, 0) and (fragment_layout is None or fragment_layout.measure(candidate[1])["passed"]):
                    _, native, preview, checked = candidate
                    paint_pass = checked["compression"]
                    stats = {**stats, **checked["native"], "before": stats["before"]}
                    report["painted_art"] = paint_pass
                    if parts is not None and region and region["selected"]:
                        from part_fit import layer_costs
                        ownership = layer_costs(native, parts, np.ones_like(parts.labels, dtype=np.float32))
                        for i, owner, _ in ownership:
                            native["splats"][i]["part"] = owner
            exchanges=stats.get("surface_finish",{}).get("budget_exchanges",0)
            if region and region["selected"] and (exchanges or stats.get("stroke_repair") or stats.get("flat_paint") or paint_pass):
                background=stats["background_controls"]
                for part in region["parts"]:
                    owner=part["id"]
                    indices=([1] if owner==0 and background else [])+[
                        i+background+1 for i,row in enumerate(native["splats"]) if row.get("part",0)==owner]
                    reason="painted_art_delta" if paint_pass else ("flat_paint_delta" if stats.get("flat_paint") else ("surface_budget_delta" if exchanges else "stroke_repair_delta"))
                    part[reason]=len(indices)-part["controls"]
                    part.update(controls=len(indices),draw_indices=indices)
            (working/"native.json").write_text(json.dumps(native,allow_nan=False),encoding="utf-8")
            (working/"native.lua").write_text(lua_module(native),encoding="utf-8")
            encode(preview).save(working/"native.png")
            report["native"]=stats
        if require_clean:
            from export_contour import exported_contour
            subject="native" if "native" in report else "splats"
            inspect_image=normalised_rgba(working/"native.png") if subject=="native" else rendered
            observed=exported_contour(target,inspect_image,args.sprite_width)
            clean=not (observed["burr_regions"] or observed["burr_regions_2x"])
            view_width = args.sprite_width or width
            report["edge_gate"]={"subject":subject,"passed":clean,"widths":[view_width,2*view_width],"exported":observed}
            report["budget"] = export_budget
            if export_budget != args.splats:
                report["working_budget"] = args.splats
            fidelity=[]
            if native_requested:
                from material_fidelity import MaterialCheck,EdgeCheck
                from native_layers import native_report
                material=MaterialCheck(target)
                metrics={**measure(inspect_image),**material.measure(inspect_image),**EdgeCheck(target,args.sprite_width).measure(inspect_image)}
                readback=native_report(native,metrics,stats["before"],material.support(),stats["method"])
                fidelity=required_fidelity(readback["review"],args.preserve_inner_detail)
                if stats["controls"] > export_budget:
                    fidelity.append("working_budget_exceeded")
                report["fidelity_gate"]={"passed":not fidelity,"issues":fidelity,"exported":metrics}
                if fragment_layout is not None:
                    layout_check=fragment_layout.measure(native)
                    report["fidelity_gate"]["fragment_layout"]=layout_check
                    if not layout_check["passed"]:
                        fidelity.append("fragment_layout")
                        report["fidelity_gate"]["passed"]=False
                geometry=display_check.measure(json.loads((working/"native.json").read_text(encoding="utf-8")))
                clean=clean and not rank(geometry)[0]
                report["edge_gate"].update(passed=clean,native_display=geometry)
                if args.preserve_inner_detail and display_check.small and view_width>0:
                    from visible_detail import display_detail
                    report["display_detail"]=display_detail(target,native,view_width)
                if result is not None:
                    result.update(model=native,report=report)
            if not clean or fidelity:
                review=Path(tempfile.mkdtemp(prefix="edge-review-",dir=args.output))
                (review/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
                encode(inspect_image).save(review/"candidate.png")
                if result is not None:
                    result["review"]=review
                direct=f" Native display: {geometry['burr_regions']}/{geometry['burr_regions_2x']}." if native_requested else ""
                print(f"Review required. Extra contour marks at 1x/2x: {observed['burr_regions']}/{observed['burr_regions_2x']}.{direct} "
                      f"Material or detail checks: {', '.join(fidelity) or 'passed'}. Diagnostic preview: {review}",flush=True)
                raise SystemExit(3 if not clean else 4)
        report_path=working/"report.json"
        report_path.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
        for name in ("render.png","render_outlined.png","splats.json"):
            os.replace(winner/name,args.output/name)
        if "native" in report:
            for name in ("native.json","native.lua","native.png"):
                os.replace(working/name,args.output/name)
        os.replace(report_path,args.output/"report.json")
    if native_requested:
        print(f"Wrote {report['native']['controls']}/{export_budget} native controls and "
              f"{report['splats']} standard splats to {args.output}",flush=True)
    else:
        print(f"Selected attempt {choice['attempt']} with {report['splats']}/{args.splats} splats",flush=True)


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--learn",type=Path,required=True,help="Path to the upstream mw_splat learn executable")
    cli.add_argument("--input",type=Path,required=True)
    cli.add_argument("--output",type=Path,required=True)
    cli.add_argument("--focus",type=Path,help="Optional grayscale mask for emphasis on important regions")
    cli.add_argument("--sprite-width",type=int,help="Displayed width in pixels, including transparent padding")
    cli.add_argument("--preserve-inner-detail",action="store_true",
                     help="Prioritize color transitions inside sprites as well as their outlines")
    cli.add_argument("--joint-passes",type=int,choices=range(4),default=2,
                     help="Display-size color and geometry refinements in sprite mode")
    cli.add_argument("--skip-low-count",action="store_true",
                     help="Skip the extra material-aware fit and compression for budgets up to 64")
    cli.add_argument("--native-shapes",action="store_true",
                     help="Also export a Miliastra Lua drawing module with native solids and soft splats")
    cli.add_argument("--painted-art",action="store_true",
                     help="Refit continuously shaded artwork at its display sizes using the original PNG")
    cli.add_argument("--working-splats",type=int,
                     help="Starting fit budget for painted artwork, separate from the native export ceiling")
    cli.add_argument("--require-clean-edges",action=argparse.BooleanOptionalAction,default=None,
                     help="Require a clean contour at both display scales (default for native shapes)")
    cli.add_argument("--auto-budget",action="store_true",help="Choose the native control count per image, up to --splats")
    cli.add_argument("--split-parts", action="store_true",
                     help="Split colour regions, compete for native controls and compare the complete composite")
    cli.add_argument("--start-splats",type=int,help="First count to try in automatic budget mode")
    cli.add_argument("--splats",type=int)
    cli.add_argument("--attempts",type=int,choices=range(2,9),default=4)
    cli.add_argument("--iters",type=int,default=4200)
    cli.add_argument("--refine",type=int,default=1600)
    cli.add_argument("--seed",type=int,default=41)
    args=cli.parse_args()
    if args.painted_art:
        if args.require_clean_edges is False:
            cli.error("--painted-art requires strict edge and material checks")
        args.native_shapes=True
        args.preserve_inner_detail=True
    if args.working_splats is not None and (not args.painted_art or not 2 <= args.working_splats <= 100000):
        cli.error("--working-splats requires painted artwork and a working budget between 2 and 100000")
    if args.splats is None:args.splats=128 if args.auto_budget else 480
    if args.splats<1 or args.iters<1 or args.refine<0 or not 0<=args.seed<=2**64-120:
        cli.error("splats and iters must be positive, refine nonnegative, and seed in range")
    if args.sprite_width is not None and args.sprite_width<1:
        cli.error("sprite-width must be positive")
    if args.preserve_inner_detail and not args.sprite_width:
        cli.error("--preserve-inner-detail requires --sprite-width")
    if args.start_splats is not None and (not args.auto_budget or not 1<=args.start_splats<=args.splats):
        cli.error("--start-splats requires automatic budgeting and must be between 1 and --splats")
    if args.split_parts:
        if args.require_clean_edges is False:
            cli.error("Region budgeting requires strict native export")
        args.native_shapes = True
    if args.auto_budget:
        if args.require_clean_edges is False:cli.error("Automatic budgeting requires strict export")
        from adaptive_budget import fit_adaptive
        args.native_shapes=True
        args.require_clean_edges=True
        fit_adaptive(args,fit)
    else:
        fit(args)


if __name__=="__main__":
    main()



