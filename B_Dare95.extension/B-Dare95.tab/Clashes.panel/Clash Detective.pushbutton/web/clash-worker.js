/* Clash math, off the UI thread (Web Worker). No library.

   in : {type:'model', positions:Float32Array, indices:Int32Array, els:Int32Array}   els = 5 ints per element:
                                                             vertex start, vertex count, index start, index count, category
        {type:'run', a:[category], b:[category], tol:feet}   test every element of set A against every element of set B
        {type:'cancel'}
   out: {type:'progress', done, total}
        {type:'done', clashes:[{a, b, kind, mn, mx, c, size}], total, pairs, ms}   a, b = element index. kind 0 = surfaces cross,
                                                             1 = one sits inside the other. mn, mx = box of the clash, c = its centre
        {type:'cancelled'}

   Steps: 1 broad   boxes of two elements overlap deeper than tol (sweep on X)
          2 narrow  triangle pairs inside the shared box cross each other deeper than tol
          3 inside  no surface crosses: a point just under the skin of one mesh lies inside the other (duplicates, pipe in a slab)

   #lazy: step 2 tests every triangle pair of the shared box, no BVH. Two dense meshes (50k x 50k triangles) in one spot are slow.
          Upgrade path: three-mesh-bvh. */
'use strict';

const MAX_OUT  = 3000;      // clashes sent back (largest first). The UI says when there are more
const MAX_HITS = 2000;      // crossing triangle pairs per element pair: enough for the clash box
const SAMPLES  = 8;         // skin points per mesh in step 3
const RAY      = [0.5377, 0.6241, 0.5663];   // skew ray for the inside test, so it rarely runs along an edge

let P, I, E, count;         // positions, indices, element table, element count
let boxes;                  // 6 floats per element: min xyz, max xyz
let triBoxes;               // per element, made on first use: 6 floats per triangle
let cancel = false;

self.onmessage = e => {
    const m = e.data;
    if (m.type === 'model')  setModel(m);
    if (m.type === 'run')    run(m);
    if (m.type === 'cancel') cancel = true;
};

function setModel(m) {
    P = m.positions; I = m.indices; E = m.els;
    count    = E.length / 5;
    boxes    = new Float32Array(count * 6);
    triBoxes = new Array(count);
    for (let el = 0; el < count; el++) {
        const v0 = E[el * 5] * 3, v1 = v0 + E[el * 5 + 1] * 3, o = el * 6;
        boxes.fill(Infinity, o, o + 3); boxes.fill(-Infinity, o + 3, o + 6);
        for (let v = v0; v < v1; v += 3)
            for (let k = 0; k < 3; k++) {
                if (P[v + k] < boxes[o + k])     boxes[o + k]     = P[v + k];
                if (P[v + k] > boxes[o + 3 + k]) boxes[o + 3 + k] = P[v + k];
            }
    }
}

async function run(m) {
    cancel = false;
    const t0 = performance.now(), tol = Math.max(m.tol, 1e-6);
    const inA = new Set(m.a), inB = new Set(m.b);

    // 1 BROAD: sort by min X, then a pair is only possible while the next box starts before this one ends
    const ids = [];
    for (let el = 0; el < count; el++) if (inA.has(E[el * 5 + 4]) || inB.has(E[el * 5 + 4])) ids.push(el);
    ids.sort((x, y) => boxes[x * 6] - boxes[y * 6]);
    const pairs = [];
    for (let i = 0; i < ids.length; i++) {
        const a = ids[i], ca = E[a * 5 + 4], oa = a * 6;
        for (let j = i + 1; j < ids.length; j++) {
            const b = ids[j], cb = E[b * 5 + 4], ob = b * 6;
            if (boxes[ob] >= boxes[oa + 3] - tol) break;
            if (!((inA.has(ca) && inB.has(cb)) || (inB.has(ca) && inA.has(cb)))) continue;
            if (Math.min(boxes[oa + 4], boxes[ob + 4]) - Math.max(boxes[oa + 1], boxes[ob + 1]) <= tol) continue;
            if (Math.min(boxes[oa + 5], boxes[ob + 5]) - Math.max(boxes[oa + 2], boxes[ob + 2]) <= tol) continue;
            if (inA.has(ca) && inB.has(cb)) pairs.push(a, b); else pairs.push(b, a);    // first = set A (red), second = set B (green)
        }
    }

    // 2 + 3 NARROW. Give the thread back every 50 ms: progress goes out, 'cancel' comes in
    const out = [];
    let last = performance.now();
    for (let k = 0; k < pairs.length; k += 2) {
        const clash = testPair(pairs[k], pairs[k + 1], tol);
        if (clash) out.push(clash);
        if (performance.now() - last > 50) {
            self.postMessage({type: 'progress', done: k / 2, total: pairs.length / 2});
            await new Promise(r => setTimeout(r, 0));
            if (cancel) { self.postMessage({type: 'cancelled'}); return; }
            last = performance.now();
        }
    }
    out.sort((x, y) => y.size - x.size);
    self.postMessage({type: 'done', clashes: out.slice(0, MAX_OUT), total: out.length,
                      pairs: pairs.length / 2, ms: Math.round(performance.now() - t0)});
}

/* ---------------------------------------------------------------- element pair */

function testPair(a, b, tol) {
    // shared box of the two elements
    const oa = a * 6, ob = b * 6, r = new Float64Array(6);
    for (let k = 0; k < 3; k++) {
        r[k]     = Math.max(boxes[oa + k],     boxes[ob + k])     - 1e-6;
        r[k + 3] = Math.min(boxes[oa + 3 + k], boxes[ob + 3 + k]) + 1e-6;
    }
    const ta = trisIn(a, r), tb = trisIn(b, r);          // one list may be empty: a pipe deep inside a thick slab

    const ba = triBoxes[a], bb = triBoxes[b];
    const A = new Float64Array(9), B = new Float64Array(9), seg = new Float64Array(6);
    const mn = [Infinity, Infinity, Infinity], mx = [-Infinity, -Infinity, -Infinity];
    let hits = 0;
    scan:
    for (let i = 0; i < ta.length; i++) {
        const qa = ta[i] * 6;
        let loaded = false;
        for (let j = 0; j < tb.length; j++) {
            const qb = tb[j] * 6;
            if (ba[qa] > bb[qb + 3] || ba[qa + 3] < bb[qb] || ba[qa + 1] > bb[qb + 4] || ba[qa + 4] < bb[qb + 1] ||
                ba[qa + 2] > bb[qb + 5] || ba[qa + 5] < bb[qb + 2]) continue;
            if (!loaded) { loadTri(a, ta[i], A); loaded = true; }
            loadTri(b, tb[j], B);
            if (!triTri(A, B, tol, seg)) continue;
            for (let k = 0; k < 3; k++) {
                mn[k] = Math.min(mn[k], seg[k], seg[k + 3]);
                mx[k] = Math.max(mx[k], seg[k], seg[k + 3]);
            }
            if (++hits >= MAX_HITS) break scan;
        }
    }
    if (hits) return makeClash(a, b, 0, mn, mx);

    if (inside(a, ta, b, tol) || inside(b, tb, a, tol))
        return makeClash(a, b, 1, [r[0], r[1], r[2]], [r[3], r[4], r[5]]);
    return null;
}

function makeClash(a, b, kind, mn, mx) {
    return {a, b, kind, mn, mx,
            c: [(mn[0] + mx[0]) / 2, (mn[1] + mx[1]) / 2, (mn[2] + mx[2]) / 2],
            size: Math.hypot(mx[0] - mn[0], mx[1] - mn[1], mx[2] - mn[2])};
}

/* Triangle indices of an element whose box touches region r. */
function trisIn(el, r) {
    let tb = triBoxes[el];
    if (!tb) {
        const v0 = E[el * 5], i0 = E[el * 5 + 2], n = E[el * 5 + 3] / 3;
        tb = triBoxes[el] = new Float32Array(n * 6);
        for (let t = 0; t < n; t++)
            for (let k = 0; k < 3; k++) {
                const p = (v0 + I[i0 + t * 3]) * 3 + k, q = (v0 + I[i0 + t * 3 + 1]) * 3 + k, s = (v0 + I[i0 + t * 3 + 2]) * 3 + k;
                tb[t * 6 + k]     = Math.min(P[p], P[q], P[s]);
                tb[t * 6 + 3 + k] = Math.max(P[p], P[q], P[s]);
            }
    }
    const list = [];
    for (let t = 0, o = 0; o < tb.length; t++, o += 6)
        if (tb[o] <= r[3] && tb[o + 3] >= r[0] && tb[o + 1] <= r[4] && tb[o + 4] >= r[1] && tb[o + 2] <= r[5] && tb[o + 5] >= r[2])
            list.push(t);
    return list;
}

function loadTri(el, t, out) {
    const v0 = E[el * 5], i = E[el * 5 + 2] + t * 3;
    for (let c = 0; c < 3; c++) {
        const p = (v0 + I[i + c]) * 3;
        out[c * 3] = P[p]; out[c * 3 + 1] = P[p + 1]; out[c * 3 + 2] = P[p + 2];
    }
}

/* ---------------------------------------------------------------- triangle x triangle */

/* True when triangles A and B cross and each one reaches deeper than tol through the plane of the other.
   Faces that only touch (wall on a floor) reach 0 deep, so they are not a clash.
   seg = the two ends of the line where they cross. */
function triTri(A, B, tol, seg) {
    const nB = [0, 0, 0], nA = [0, 0, 0], dA = [0, 0, 0], dB = [0, 0, 0];
    if (!normal(B, nB) || !normal(A, nA)) return false;
    if (!reach(A, B, nB, dA, tol) || !reach(B, A, nA, dB, tol)) return false;

    // both triangles cut the line  L = plane A x plane B.  They cross when their two cuts overlap on L
    const D  = [nA[1] * nB[2] - nA[2] * nB[1], nA[2] * nB[0] - nA[0] * nB[2], nA[0] * nB[1] - nA[1] * nB[0]];
    const d2 = D[0] * D[0] + D[1] * D[1] + D[2] * D[2];
    if (d2 < 1e-12) return false;                               // parallel planes
    const pa = [0, 0, 0, 0, 0, 0], pb = [0, 0, 0, 0, 0, 0];
    cut(A, dA, pa); cut(B, dB, pb);
    const along = (p, o) => p[o] * D[0] + p[o + 1] * D[1] + p[o + 2] * D[2];
    let a0 = along(pa, 0), a1 = along(pa, 3), b0 = along(pb, 0), b1 = along(pb, 3);
    const lo = Math.max(Math.min(a0, a1), Math.min(b0, b1)), hi = Math.min(Math.max(a0, a1), Math.max(b0, b1));
    if (hi - lo <= 1e-7 * Math.sqrt(d2)) return false;          // cuts do not overlap (or by a hair)

    const span = a1 - a0;                                        // ends of the overlap, measured on A's cut
    for (let k = 0; k < 3; k++) {
        seg[k]     = pa[k] + (pa[k + 3] - pa[k]) * (lo - a0) / span;
        seg[k + 3] = pa[k] + (pa[k + 3] - pa[k]) * (hi - a0) / span;
    }
    return true;
}

function normal(T, n) {
    const ux = T[3] - T[0], uy = T[4] - T[1], uz = T[5] - T[2], vx = T[6] - T[0], vy = T[7] - T[1], vz = T[8] - T[2];
    n[0] = uy * vz - uz * vy; n[1] = uz * vx - ux * vz; n[2] = ux * vy - uy * vx;
    const len = Math.hypot(n[0], n[1], n[2]);
    if (len < 1e-12) return false;                              // sliver triangle
    n[0] /= len; n[1] /= len; n[2] /= len;
    return true;
}

/* d = signed distance of each corner of T to the plane of triangle O (normal n). True when T reaches past tol on BOTH sides. */
function reach(T, O, n, d, tol) {
    for (let c = 0; c < 3; c++)
        d[c] = (T[c * 3] - O[0]) * n[0] + (T[c * 3 + 1] - O[1]) * n[1] + (T[c * 3 + 2] - O[2]) * n[2];
    return Math.max(d[0], d[1], d[2]) > tol && Math.min(d[0], d[1], d[2]) < -tol;
}

/* The two points where the edges of T go through the plane (d = corner distances). */
function cut(T, d, out) {
    let o = 0;
    for (let c = 0; c < 3 && o < 6; c++) {
        const e = (c + 1) % 3;
        if ((d[c] > 0) === (d[e] > 0)) continue;
        const f = d[c] / (d[c] - d[e]);
        for (let k = 0; k < 3; k++) out[o + k] = T[c * 3 + k] + (T[e * 3 + k] - T[c * 3 + k]) * f;
        o += 3;
    }
}

/* ---------------------------------------------------------------- inside test */

/* True when a point just under the skin of mesh a lies inside mesh b.
   Revit triangles wind outward (checked against Face.ComputeNormal), so 'under the skin' = against the normal.
   tris = triangles of a inside the shared box: only those can be inside b. */
function inside(a, tris, b, tol) {
    const T = new Float64Array(9), n = [0, 0, 0], p = [0, 0, 0], ob = b * 6;
    const depth = Math.max(tol * 2, 0.01), step = Math.max(1, Math.floor(tris.length / SAMPLES));
    for (let s = 0; s < tris.length; s += step) {
        loadTri(a, tris[s], T);
        if (!normal(T, n)) continue;
        for (let k = 0; k < 3; k++) p[k] = (T[k] + T[k + 3] + T[k + 6]) / 3 - n[k] * depth;
        if (p[0] < boxes[ob] || p[0] > boxes[ob + 3] || p[1] < boxes[ob + 1] || p[1] > boxes[ob + 4] ||
            p[2] < boxes[ob + 2] || p[2] > boxes[ob + 5]) continue;
        if (pointInMesh(p, b)) return true;
    }
    return false;
}

/* Ray from p: an odd number of hits = inside a closed mesh (Moller-Trumbore per triangle). */
function pointInMesh(p, el) {
    const T = new Float64Array(9), n = E[el * 5 + 3] / 3;
    let hits = 0;
    for (let t = 0; t < n; t++) {
        loadTri(el, t, T);
        const e1x = T[3] - T[0], e1y = T[4] - T[1], e1z = T[5] - T[2], e2x = T[6] - T[0], e2y = T[7] - T[1], e2z = T[8] - T[2];
        const hx = RAY[1] * e2z - RAY[2] * e2y, hy = RAY[2] * e2x - RAY[0] * e2z, hz = RAY[0] * e2y - RAY[1] * e2x;
        const det = e1x * hx + e1y * hy + e1z * hz;
        if (Math.abs(det) < 1e-14) continue;
        const sx = p[0] - T[0], sy = p[1] - T[1], sz = p[2] - T[2];
        const u = (sx * hx + sy * hy + sz * hz) / det;
        if (u < 0 || u > 1) continue;
        const qx = sy * e1z - sz * e1y, qy = sz * e1x - sx * e1z, qz = sx * e1y - sy * e1x;
        const v = (RAY[0] * qx + RAY[1] * qy + RAY[2] * qz) / det;
        if (v < 0 || u + v > 1) continue;
        if ((e2x * qx + e2y * qy + e2z * qz) / det > 1e-9) hits++;
    }
    return hits % 2 === 1;
}
