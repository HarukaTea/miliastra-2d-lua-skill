# SPDX-License-Identifier: MPL-2.0
"""Remove unsupported narrow protrusions by editing the exported brush geometry."""
import math

import numpy as np
from PIL import Image, ImageFilter

from flat_seed import components
from low_count import ink_patch, resize_field, shape_row, train_stack
from material_fidelity import EdgeCheck, MaterialCheck
from micro_detail import scaled_view
from native_layers import assess_native, compose, native_admissible, precise_patch, quality, quantize
from ramp_refine import encode, reduce_ramp, render

BURR_THRESHOLD = .145


def filtered(values, op):
    image=Image.fromarray(np.rint(np.clip(values,0,1)*255).astype(np.uint8))
    return np.asarray(image.filter(op),dtype=np.float32)/255


def peaks(values):
    opened=filtered(filtered(values,ImageFilter.MinFilter(3)),ImageFilter.MaxFilter(3))
    return np.maximum(0.,values-opened)


def fields(image):
    alpha=image[...,3]
    luminance=image[...,:3]@np.array([.22,.66,.12],np.float32)+.5*(1-alpha)
    return alpha,luminance


def ridge_difference(reference, drawn, tip, near, ridge):
    unmatched = np.maximum(0., ridge - .57*near - .43*tip - .035)
    excess = np.minimum(unmatched, np.maximum(0., drawn - reference - .045))
    deficit = np.minimum(tip, np.maximum(0., reference - drawn))
    return excess, deficit


class ContourCheck:
    def __init__(self,reference,display_width,*,sample_view=scaled_view):
        self.views=[]
        h,w=reference.shape[:2]
        for factor in (1,2):
            width=max(1,min(round(320*w/max(w,h)),(display_width or w)*factor))
            target=sample_view(reference,width)
            refs=[]
            for i,field in enumerate(fields(target)):
                importance=1. if i==0 else .7
                variation=(np.abs(np.diff(field,axis=0)).sum()+np.abs(np.diff(field,axis=1)).sum())
                if variation<.05:
                    # Uniform areas may still acquire an isolated speck.
                    variation=max(1.,.3*min(field.shape))
                for side in (field,1-field):
                    small=peaks(side)
                    near=filtered(small,ImageFilter.MaxFilter(3))
                    refs.append((side,small,near,float(variation),importance))
            self.views.append((width,refs))

    def measure(self,image,*,maps=False,draw_at=None):
        energy=peak_value=missed=0.
        counts=[]
        weights=[]
        for level,(width,refs) in enumerate(self.views):
            shown=draw_at(width) if draw_at is not None else scaled_view(image,width)
            hot=np.zeros(shown.shape[:2],dtype=np.float32)
            channels=fields(shown)
            for index,(ref,tip,near,perimeter,importance) in enumerate(refs):
                field=channels[index//2]
                if index%2:
                    field=1-field
                # A genuine feather, serif or pixel step is present in the
                # reference ridge too. The small envelope tolerates subpixel shifts.
                ridge=peaks(field)
                excess,deficit=ridge_difference(ref,field,tip,near,ridge)
                hot=np.maximum(hot,excess*importance)
                energy+=importance*float(excess.sum())/perimeter
                missed+=importance*float(deficit.sum())/perimeter
            peak_value=max(peak_value,float(hot.max()))
            counts.append(sum(1 for _ in components(hot>BURR_THRESHOLD,1)))
            if maps:
                weights.append(hot)
        out={"burr_energy":energy/2,"peak_burr":peak_value,"burr_regions":counts[0],
             "burr_regions_2x":counts[1],"tip_deficit":missed/2}
        return (out,weights) if maps else out


def variants(row,dims,display_width,allow_hard):
    w,h=dims
    unit=w/(display_width or w)
    a=row["rot"];c,s=math.cos(a),math.sin(a)
    full=np.array(row["size"])*row["scale"]*np.array(dims)
    # Trim from either end while holding the opposite endpoint in place.
    for axis,(dx,dy) in enumerate(((c,s),(-s,c))):
        for amount in (.48*unit,1.25*unit,2.7*unit):
            if full[axis]<=amount+.23: continue
            for sign in (-1,1):
                pos=[row["pos"][0]+sign*.5*amount*dx/w,row["pos"][1]+sign*.5*amount*dy/h]
                scale=list(row["scale"])
                scale[axis]*=(full[axis]-amount)/full[axis]
                yield {**row,"pos":pos,"scale":scale}
        for sign in (-1,1):
            yield {**row,"pos":[row["pos"][0]+sign*.42*unit*dx/w,row["pos"][1]+sign*.42*unit*dy/h]}
    turn=min(.11,unit/max(full.max()*.5,1))
    for sign in (-1,1):
        yield {**row,"rot":a+sign*turn}
    if row.get("kind","splat")=="splat":
        for f in ((.76,1),(1,.76),(1.22,1),(1,1.22)):
            yield reduce_ramp(row,f,dims)
    elif allow_hard and row["kind"]!="ellipse":
        yield {**row,"kind":"ellipse"}
        ex,ey=full*.5
        feather=min(.65,max(.07,.85*unit/max(min(ex,ey),.1)))
        brush=shape_row((row["pos"][0]*w,(1-row["pos"][1])*h,ex,ey,a,feather),dims)
        yield {**brush,"color":row["color"]}
    yield None


def repair_outline(ir,image,target,focus,display_width,measure,*,native):
    height,width=target.shape[:2]
    if native:
        ir=quantize(ir)
        image=compose(ir,width,height)
    checker=ContourCheck(target,display_width)
    initial=checker.measure(image)
    outcome={"before":initial,"after":initial,"changed":0}
    if not ir["splats"] or len(ir["splats"])>64 or initial["peak_burr"]<.055:
        return ir,image,outcome
    density=min(1.,152/max(width,height))
    work=max(2,round(width*density)),max(2,round(height*density))
    reference=resize_field(target,work)
    small_check=ContourCheck(reference,display_width)
    material=MaterialCheck(target)
    edge=EdgeCheck(target,display_width)
    support=material.support()
    def full(model):
        if native:
            return assess_native(model,width,height,material,edge,measure)
        pixels=render(model,width,height)
        rgba=np.asarray(encode(pixels),dtype=np.float32)/255
        rgba[...,:3]*=rgba[...,3:]
        return model,pixels,{**measure(rgba),**edge.measure(rgba),**material.measure(rgba)}

    _,_,start_stats=full(ir)
    current,current_image,real=ir,image,initial
    rounds=min(12,max(4,2+2*max(initial["burr_regions"],initial["burr_regions_2x"])))
    for _ in range(rounds):
        composed=compose(current,*work) if native else render(current,*work)
        old,hotmaps=small_check.measure(composed,maps=True)
        hot=np.maximum.reduce([resize_field(hot[...,None],work)[...,0] for hot in hotmaps])
        hot=filtered(hot,ImageFilter.MaxFilter(3))
        hot*=1+resize_field(focus[...,None],work)[...,0]
        if hot.max()<.04: break
        source=current["splats"]
        row_patch=precise_patch if native else ink_patch
        patches=[row_patch(row,work) for row in source]
        transit=np.ones(reference.shape[:2],dtype=np.float32)
        tails=[None]*len(source)
        for i in reversed(range(len(source))):
            tails[i]=transit.copy()
            if patches[i] is not None:
                roi,k=patches[i];transit[roi]*=1-source[i]["color"][3]*k
        prefix=np.empty_like(composed);prefix[:]=current["background"]
        ranks=[]
        for i,row in enumerate(source):
            if patches[i] is None: continue
            roi,k=patches[i]
            color=np.array(row["color"],dtype=np.float32)
            diff=k[...,None]*(color-color[3]*prefix[roi])
            effect=diff*tails[i][roi][...,None]
            strength=float(np.sum(hot[roi]**2*np.abs(effect).max(axis=2)))
            if strength>1.e-5: ranks.append((strength,i,prefix.copy()))
            prefix[roi]+=diff
        proposals=[]
        for _,i,under in sorted(ranks,key=lambda item:-item[0])[:5]:
            roi,k=patches[i]
            color=np.array(source[i]["color"],dtype=np.float32)
            base=composed.copy()
            base[roi]-=k[...,None]*tails[i][roi][...,None]*(color-color[3]*under[roi])
            for alt in variants(source[i],work,display_width,native):
                if alt is None and len(source)==1 and not current["background"][3]: continue
                proposal=base.copy()
                if alt is not None:
                    patch=row_patch(alt,work)
                    if patch is not None:
                        region,mask=patch
                        proposal[region]+=mask[...,None]*tails[i][region][...,None]*(color-color[3]*under[region])
                m=small_check.measure(proposal)
                if (m["burr_energy"]>=old["burr_energy"]-1.e-6 or m["burr_regions"]>old["burr_regions"] or
                    m["peak_burr"]>old["peak_burr"]+.004 or m["tip_deficit"]>old["tip_deficit"]+.0006):
                    continue
                # Large collateral changes cannot win by simply erasing ink.
                collateral=float(np.mean(np.abs(proposal-reference))-np.mean(np.abs(composed-reference)))
                improvement=old["burr_energy"]-m["burr_energy"]+.09*(old["peak_burr"]-m["peak_burr"])
                proposals.append((improvement-2*max(0,collateral),i,alt))
        winner=None
        tested={}
        for gain,i,alt in sorted(proposals,key=lambda item:-item[0]):
            if tested.get(i,0)>=4: continue
            tested[i]=tested.get(i,0)+1
            rows=list(source)
            if alt is None: del rows[i]
            else: rows[i]=alt
            model,pixels,stats=full({**current,"splats":rows})
            rough=checker.measure(pixels)
            if (rough["burr_energy"]>=real["burr_energy"]-1.e-6 or rough["peak_burr"]>real["peak_burr"]+.003 or
                rough["burr_regions"]>real["burr_regions"] or rough["burr_regions_2x"]>real["burr_regions_2x"] or
                rough["tip_deficit"]>initial["tip_deficit"]+.0008 or
                stats["score"]>start_stats["score"]+.0009 or quality(stats)>quality(start_stats)+.0018 or
                not native_admissible(stats,start_stats,support)):
                continue
            value=rough["burr_energy"]+.09*rough["peak_burr"]
            if winner is None or value<winner[0]:
                winner=value,model,pixels,rough
        if winner is None: break
        _,current,current_image,real=winner
        outcome["changed"]+=1
    # Adjust only brushes touching the remaining defects. Optimise actual
    # source colour/coverage in those neighborhoods, then check both display scales.
    if real["burr_regions"] or real["burr_regions_2x"]:
        _,maps=checker.measure(current_image,maps=True)
        repair=np.maximum.reduce([resize_field(m[...,None],(width,height))[...,0] for m in maps])
        repair=filtered(repair,ImageFilter.MaxFilter(5))
        ranks=[]
        for i,row in enumerate(current["splats"]):
            patch=ink_patch(row,(width,height))
            if patch is not None:
                roi,k=patch
                ranks.append((float(np.sum(repair[roi]**2*k))*row["color"][3],i))
        active=[i for score,i in sorted(ranks,reverse=True)[:6] if score>1.e-5]
        proposals=train_stack(current,target,focus,display_width,True,72,active_rows=active,repair_mask=repair) if active else ()
        for _,candidate in proposals:
            model,pixels,stats=full(candidate)
            rough=checker.measure(pixels)
            if (rough["burr_energy"]<real["burr_energy"]-1.e-5 and rough["peak_burr"]<=real["peak_burr"]+.002
                    and rough["burr_regions"]<=real["burr_regions"] and rough["burr_regions_2x"]<=real["burr_regions_2x"]
                    and rough["tip_deficit"]<=initial["tip_deficit"]+.0008 and stats["score"]<=start_stats["score"]+.0008
                    and quality(stats)<=quality(start_stats)+.0015 and native_admissible(stats,start_stats,support)):
                current,current_image,real=model,pixels,rough
                outcome["changed"]+=1
    outcome["after"]=real
    return current,current_image,outcome


def finish_native_outline(model,image,report,target,focus,width,measure):
    from native_layers import native_report
    checked,pixels,outline=repair_outline(model,image,target,focus,width,measure,native=True)
    if outline["changed"]:
        h,w=target.shape[:2]
        checked,pixels,stats=assess_native(checked,w,h,MaterialCheck(target),EdgeCheck(target,width),measure)
        revised=native_report(checked,stats,report["before"],report["pixel_support"],report["method"])
        report={**report,**revised}
    if outline["after"]["burr_regions"] or outline["after"]["burr_regions_2x"]:
        report={**report,"review":[*report["review"],"edge_burr"]}
    return checked,pixels,{**report,"outline":outline}
