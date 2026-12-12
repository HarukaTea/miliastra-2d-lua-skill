# SPDX-License-Identifier: MPL-2.0
"""Check native geometry drawn directly at both display sizes and adjust visible endpoints."""
import numpy as np

from export_contour import exported_contour
from low_count import resize_field
from native_layers import assess_native, compose, native_report, precise_patch, quantize, required_fidelity
from outline_refine import ContourCheck, variants
from strict_native import matte_error, retains_detail, rounded
from micro_detail import scaled_view
from material_fidelity import EdgeCheck, MaterialCheck


def draw_band(model, width, height, top, bottom):
    if top == 0 and abs(bottom-height) < 1.e-7:
        return compose(model,width,bottom)
    # Preserve the full-canvas nine-slice ramp width as well as the geometry.
    band_height=bottom-top
    factor=height/band_height
    rows=[]
    originals = model["splats"]
    background = model["background"]
    if background[3] and bottom > height:
        originals = [{"kind":"rectangle", "pos":[.5,.5], "size":[1.,1.],
                      "scale":[1.,1.],"rot":0.,"color":background}, *originals]
        background = [0.,0.,0.,0.]
    for original in originals:
        row=dict(original)
        x,y=row["pos"]
        row["pos"]=[x,1-((1-y)*height-top)/band_height]
        sx,sy=row["size"]
        if row.get("kind","splat")=="splat":
            row["size"]=[sx/factor,sy]
            row["scale"]=[v*factor for v in row["scale"]]
        else:
            row["size"]=[sx,sy*factor]
        rows.append(row)
    return compose({**model,"splats":rows,"background":background},width,band_height)


def at_display_size(model, width, raster_height):
    # The Lua node scales from width. It keeps the fractional height even
    # though its destination bitmap has an integer number of scanlines.
    return draw_band(model, width, width / model["aspect_ratio"], 0, raster_height)


class NativeDisplayCheck:
    def __init__(self, target, width):
        self.target=target
        self.h,self.w=target.shape[:2]
        self.width=width or self.w
        self.small=max(self.width,round(self.width*self.h/self.w))*2<=320
        self.check=ContourCheck(target,self.width) if self.small else None

    def measure(self,model,*,maps=False):
        if self.small:
            if model.get("pixel_grid") == [self.w,self.h] and self.width % self.w == 0:
                def repeated(image,width):
                    scale=width//self.w
                    return np.repeat(np.repeat(image,scale,axis=0),scale,axis=1)
                widths=sorted({self.w,self.width,2*self.width})
                views={w:at_display_size(model,w,self.h*(w//self.w)) for w in widths}
                error=max(float(np.max(np.abs(frame-repeated(self.target,w)))) for w,frame in views.items())
                if error < 2.e-6:
                    grid=ContourCheck(self.target,self.width,sample_view=repeated)
                    result=grid.measure(None,maps=maps,draw_at=lambda w:views[w])
                    stats=result[0] if maps else result
                    stats["reference_sampling"]="exact_integer_pixel_grid"
                    stats["max_premultiplied_error"]=error
                    return result
            return self.check.measure(None,maps=maps,draw_at=lambda w:at_display_size(model,w,max(1,round(w*self.h/self.w))))
        return exported_contour(self.target,None,self.width,
                                draw_band=lambda w,h,t,b:draw_band(model,w,w/model["aspect_ratio"],t,b))


def rank(metric):
    return metric["burr_regions"]+metric["burr_regions_2x"], metric["peak_burr"],metric["burr_energy"]


def polish_display(model,pixels,report,target,width,measure,preserve_detail,checker):
    initial=checker.measure(model)
    if not rank(initial)[0] or not checker.small or rank(initial)[0]>10:
        return model,pixels,report,initial
    h,w=target.shape[:2]
    material=MaterialCheck(target)
    edges=EdgeCheck(target,width)
    target_view=scaled_view(target,edges.width)
    base_mae=matte_error(target_view,scaled_view(pixels,edges.width))
    baseline=report["after"]
    prior=report
    current,metric=model,initial
    for _ in range(4):
        _,maps=checker.measure(current,maps=True)
        hot=np.maximum.reduce([resize_field(a[...,None],(w,h))[...,0] for a in maps])
        ranks=[]
        for i,row in enumerate(current["splats"]):
            patch=precise_patch(row,(w,h))
            if patch is not None:
                roi,k=patch
                contribution=float(np.sum(k*hot[roi]**2))*row["color"][3]
                if contribution>1.e-5:ranks.append((contribution,i))
        candidates=[]
        for _,i in sorted(ranks,reverse=True)[:4]:
            row=current["splats"][i]
            options=list(variants(row,(w,h),checker.width,True))
            for dx,dy in ((1,0),(-1,0),(0,1),(0,-1),(1,1),(-1,-1),(1,-1),(-1,1)):
                options.append({**row,"pos":[row["pos"][0]+dx*.17/checker.width,
                                            row["pos"][1]+dy*.17*w/(checker.width*h)]})
            for alt in options:
                rows=list(current["splats"])
                if alt is None:
                    if len(rows)==1:continue
                    del rows[i]
                else:rows[i]=alt
                proposal={**current,"splats":rows}
                result=checker.measure(proposal)
                if rank(result)>=rank(metric) or result["tip_deficit"]>initial["tip_deficit"]+.009:
                    continue
                candidates.append((rank(result),proposal,result))
        found=False
        for _,proposal,result in sorted(candidates,key=lambda item:item[0])[:20]:
            proposal,frame,stats=assess_native(proposal,w,h,material,edges,measure)
            saved=checker.check.measure(rounded(frame))
            if (rank(saved)[0] or not retains_detail(stats,baseline,prior["pixel_support"]) or
                    matte_error(target_view,scaled_view(frame,edges.width))>base_mae+.004):
                continue
            updated=native_report(proposal,stats,prior["before"],prior["pixel_support"],prior["method"])
            if required_fidelity(updated["review"],preserve_detail):
                continue
            current,pixels,metric=proposal,frame,result
            report={**prior,**updated,"outline":{**prior["outline"],"after":saved},"display_polish":True}
            found=True
            break
        if not found or not rank(metric)[0]:break
    return current,pixels,report,metric
