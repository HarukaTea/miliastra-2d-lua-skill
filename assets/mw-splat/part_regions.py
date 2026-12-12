# SPDX-License-Identifier: MPL-2.0
"""Turn source colour boundaries into a small set of spatial paint regions."""
import importlib
import importlib.util
import math
import os
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

import numpy as np

from flat_seed import components
from low_count import resize_field


def tracer_module():
    try:
        return importlib.import_module("vtracer")
    except ImportError:
        pass
    # Load only this extension from an existing art toolkit, never replace
    # the active environment's Pillow or NumPy with the toolkit's versions.
    configured = os.environ.get("MW_VTRACER_DIR")
    if not configured:
        return None
    root = Path(configured) / "vtracer"
    if not (root / "__init__.py").is_file():
        return None
    spec = importlib.util.spec_from_file_location("vtracer", root / "__init__.py",
                                                 submodule_search_locations=[str(root)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["vtracer"] = module
    try:
        spec.loader.exec_module(module)
    except (ImportError, OSError):
        sys.modules.pop("vtracer", None)
        return None
    return module


def trace_labels(pixels, tracer):
    h, w = pixels.shape[:2]
    svg = tracer.convert_pixels_to_svg(list(map(tuple, pixels.reshape(-1, 4).tolist())), (w, h),
                                       colormode="color", hierarchical="stacked", mode="none",
                                       filter_speckle=2, color_precision=5, layer_difference=23)
    labels = np.zeros((h, w), np.int32)
    paths = list(ET.fromstring(svg))
    for i, node in enumerate(paths, 1):
        ox, oy = map(int, re.findall(r"-?\d+", node.get("transform", "translate(0,0)")))
        # VTracer 'none' emits axis-aligned pixel boundaries. Test pixel
        # centres by parity, including subpaths/holes, without rounding a
        # shared edge onto pixels on both sides.
        crossings = np.zeros((h, w + 1), bool)
        for loop in node.attrib["d"].split("Z"):
            xy = np.fromstring(re.sub(r"[ML,]", " ", loop).strip(), sep=" ", dtype=np.int32).reshape(-1, 2)
            if len(xy) < 3:
                continue
            xy += (ox, oy)
            following = np.roll(xy, -1, axis=0)
            vertical = xy[:, 0] == following[:, 0]
            for (x, y), (_, end) in zip(xy[vertical], following[vertical]):
                if 0 <= x <= w:
                    crossings[max(0, min(y, end)):min(h, max(y, end)), x] ^= True
        labels[(np.cumsum(crossings[:, :-1], axis=1, dtype=np.uint16) % 2) != 0] = i
    return labels, len(paths)


def visible_components(codes, visible):
    labels = np.zeros(codes.shape, np.int32)
    count = 0
    for value in np.unique(codes[visible]):
        for yy, xx in components(visible & (codes == value), 1):
            count += 1
            labels[yy, xx] = count
    return labels


def merge_adjacent(labels, target, limit):
    count = int(labels.max())
    if count <= limit:
        return labels.copy()
    h, w = labels.shape
    yy, xx = np.indices((h, w))
    features = np.dstack((target[..., :3] + .45 * (1 - target[..., 3:]), target[..., 3],
                          .42 * xx / w, .42 * yy / h))
    n = np.bincount(labels.ravel(), minlength=count + 1).astype(float)
    sums = np.stack([np.bincount(labels.ravel(), weights=f.ravel(), minlength=count + 1)
                     for f in features.transpose(2, 0, 1)], axis=1)
    contacts = [dict() for _ in range(count + 1)]
    for a, b in ((labels[:-1], labels[1:]), (labels[:, :-1], labels[:, 1:])):
        boundary = (a != b) & (a > 0) & (b > 0)
        left, right = a[boundary], b[boundary]
        ids, sizes = np.unique(np.minimum(left, right) * (count + 1) + np.maximum(left, right),
                               return_counts=True)
        for pair, size in zip(ids, sizes):
            u, v = divmod(int(pair), count + 1)
            contacts[u][v] = contacts[v][u] = contacts[u].get(v, 0) + int(size)
    parent = np.arange(count + 1)
    live = set(range(1, count + 1))
    import heapq
    heap = []
    version = np.zeros(count + 1, int)

    def score(u, v, boundary):
        diff = sums[u] / n[u] - sums[v] / n[v]
        return n[u] * n[v] / (n[u] + n[v]) * (.008 + diff @ diff) / (1 + boundary)**.34

    def queue(u, v):
        if u > v:
            u, v = v, u
        heapq.heappush(heap, (score(u, v, contacts[u][v]), u, v, version[u], version[v]))

    for u in sorted(live):
        for v in contacts[u]:
            if u < v:
                queue(u, v)
    while len(live) > limit:
        while heap:
            _, u, v, vu, vv = heapq.heappop(heap)
            if u in live and v in live and vu == version[u] and vv == version[v]:
                break
        else:
            # Only disconnected islands remain. Group the least visible one
            # with its nearest compatible neighbour without filling the gap.
            u = min(live, key=lambda k: (n[k], k))
            v = min(live - {u}, key=lambda k: (score(u, k, 0), k))
        parent[v] = u
        n[u] += n[v]
        sums[u] += sums[v]
        live.remove(v)
        version[u] += 1
        contacts[u].pop(v, None)
        for k, length in contacts[v].items():
            if k == u:
                continue
            contacts[k].pop(v, None)
            contacts[u][k] = contacts[k][u] = contacts[u].get(k, 0) + length
        for k in contacts[u]:
            queue(u, k)
    for i in range(1, count + 1):
        k = i
        while k != parent[k]:
            k = parent[k]
        parent[i] = k
    lookup = {k: i + 1 for i, k in enumerate(sorted(live, key=lambda k: (-n[k], k)))}
    return np.array([lookup.get(k, 0) for k in parent], np.int32)[labels]


class SourceParts:
    def __init__(self, source, budget):
        h, w = source.shape[:2]
        shrink = min(1., 112 / max(w, h))
        self.dims = max(2, round(w * shrink)), max(2, round(h * shrink))
        self.target = resize_field(source, self.dims)
        alpha = self.target[..., 3]
        visible = alpha > max(.012, .055 * float(alpha.max()))
        if not visible.any():
            visible = alpha > 0
        rgb = self.target[..., :3] + .45 * (1 - alpha[..., None])
        tracer = tracer_module()
        if tracer is not None:
            opaque = np.concatenate((rgb, np.ones_like(alpha[..., None])), axis=2)
            codes, self.path_count = trace_labels(np.uint8(opaque.clip(0, 1)*255 + .5), tracer)
            self.backend = "vtracer"
        else:
            bins = np.clip((rgb * 8).astype(int), 0, 7)
            codes = bins[..., 0] * 64 + bins[..., 1] * 8 + bins[..., 2]
            self.path_count = 0
            self.backend = "connected_palette"
        self.atoms = visible_components(codes, visible)
        self.labels = merge_adjacent(self.atoms, self.target, min(10, max(2, round(.86 * math.sqrt(budget)))))
        self.count = int(self.labels.max())

    def seams(self, prediction):
        """Excess colour/opacity jump across internal region boundaries."""
        pred = resize_field(prediction, self.dims)
        def view(a):
            return np.dstack((a[..., :3] + .45*(1-a[..., 3:]), a[..., 3]))
        error = view(pred) - view(self.target)
        samples = []
        for axis in (0, 1):
            front, back = (np.moveaxis(self.labels, axis, 0)[i:] for i in (0, 1))
            mask = (front[:-1] > 0) & (back > 0) & (front[:-1] != back)
            samples.extend(np.max(np.abs(np.diff(error, axis=axis)), axis=2)[np.moveaxis(mask, 0, axis)])
        return float(np.mean(samples)) if len(samples) else 0.
