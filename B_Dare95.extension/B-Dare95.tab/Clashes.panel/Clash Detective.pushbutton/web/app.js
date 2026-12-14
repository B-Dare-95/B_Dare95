/* Clash Detective: 3D viewer (three.js) + UI. Runs inside WebView2, talks to script.py with JSON messages.

   Revit  -> page : init (categories in scope), model (geometry files are ready), cancelled, error
   page   -> Revit: ready, scan (scope + phase), load (categories + links), show   (see ClashWindow in script.py)
   page  <-> clash-worker.js: the clash math, off the UI thread  (see the header of that file)

   Units: geometry is in feet (Revit internal), moved by meta.origin. The UI shows millimetres.
   Drawing is on demand: a frame is rendered only when something changed, so an idle viewer costs Revit nothing. */
import * as THREE from 'three';
import { OrbitControls } from './vendor/OrbitControls.js';

THREE.Object3D.DEFAULT_UP.set(0, 0, 1);         // Revit is Z-up. Must run before a camera or light is made

const FT_MM    = 304.8;
const MAX_ROWS = 500;                           // clash rows in the list at once. More = use a filter
const PICK_TIP = 'Pick only this element';
const COLOR_A  = 0xFA4D56, COLOR_B = 0x42BE65;  // the two elements of a clash: A = Carbon red, B = Carbon green (COLORS_SHOW in script.py)
const COLOR_UI = 0xF1C21B;                      // accent yellow: section box drag arrow
const PAD_BOX  = 1000 / FT_MM;                  // section box (viewer + Revit SHOW): this far around the clash

const $    = id => document.getElementById(id);
const esc  = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const post = msg => window.chrome.webview.postMessage(JSON.stringify(msg));

const S = {
    model  : null,          // {meta, P, I, els, center, radius}   P, I = typed arrays over the .bin file
    loading: false,         // LOAD GEOMETRY was pressed, Revit has not answered yet
    setA   : new Set(),     // category indexes of set A
    setB   : new Set(),
    clashes: [],            // from the worker, largest first. Each also gets .pair = 'Floors × Walls'
    tested : false,
    run    : 0,             // clash tests done. SHOW sends it: Revit makes one 3D view per test
    hide   : new Set(),    // pair names left out of the lists (filter popup). Empty = all
    types  : new Set(),     // ticked types 'Family : Type' (types popup): only clashes with one of them. Empty = all
    status : new Map(),     // clash key -> {mark, bin}. bin = 'solved' / 'ignored'. Key = the two Revit ids: kept across tests
    open   : {},            // bins at the bottom that are expanded: {solved: true}
    shown  : [],            // indexes into clashes that pass the filter
    sel    : -1,            // index into clashes
    pick   : null,          // 'a' / 'b' = only that element of the selected clash is picked. null = both
    scan   : null,          // last 'init' message: categories + links in scope
    xray   : false,
    xrayOwn: false,         // true after the first click on X-RAY. Before: X-RAY is on while a clash is selected
    marks  : true,
    iso    : false,         // viewer: only the two elements of the selected clash
    box    : false,         // viewer: cut everything to a box around the selected clash
    cut    : null,          // section box {mn, mx} in model feet. null = default (PAD_BOX around the clash). A new clash resets it
};


// ╦  ╦╦╔═╗╦ ╦╔═╗╦═╗
// ╚╗╔╝║║╣ ║║║║╣ ╠╦╝
//  ╚╝ ╩╚═╝╚╩╝╚═╝╩╚═
//░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░
const view     = $('view');
const renderer = new THREE.WebGLRenderer({canvas: $('gl'), antialias: true});
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
const scene    = new THREE.Scene();
scene.background = new THREE.Color(0x161616);
const camera   = new THREE.PerspectiveCamera(45, 1, 0.1, 5000);
const controls = new OrbitControls(camera, renderer.domElement);
controls.zoomToCursor = true;                   // wheel zooms where the mouse points. A selected clash: on the clash (select)
controls.addEventListener('change', draw);
controls.addEventListener('change', () => { if (S.model) syncZoom(); });
document.addEventListener('contextmenu', e => e.preventDefault());      // no browser menu (Back, Print, Inspect...) on right click

// light: soft sky + a headlight that follows the camera, so no face is ever black
const headlight = new THREE.DirectionalLight(0xffffff, 1.6);
headlight.position.set(0.4, 0.6, 0);
headlight.target.position.set(0, 0, -1);
camera.add(headlight, headlight.target);
scene.add(camera, new THREE.HemisphereLight(0xffffff, 0x3a3a3a, 1.5));

const modelGroup = new THREE.Group();           // one merged mesh per category
const hiGroup    = new THREE.Group();           // the two elements of the selected clash
const marks      = makeMarkers(18, false);      // a red circle on every shown clash
const markSel    = makeMarkers(40, true);       // a bigger one on the selected clash
scene.add(modelGroup, hiGroup, marks, markSel);
hiGroup.renderOrder = 1;                        // see-through pass: clash pair after every model layer, else the camera side decides and the layers in front wash it out

// SECTION BOX: gray dashed edges + one yellow double arrow on the face under the mouse (drag = move that face).
// Own scene: drawn after the model, never cut by the box itself
const boxLines  = new THREE.LineSegments(new THREE.BufferGeometry(),
                      new THREE.LineDashedMaterial({color: 0xA3A3A3, transparent: true, opacity: 0.9, depthTest: false}));
const boxArrow  = new THREE.Sprite(new THREE.SpriteMaterial({map: arrowTexture(), sizeAttenuation: false, depthTest: false}));
boxLines.visible = boxArrow.visible = false;
let face = null;                                // {k, s} face of the box under the mouse (or dragged): only its arrow shows
const ARROW_PX = 19;                            // arrow length on screen, any zoom
const GRAB_PX  = 13;                            // grab radius around the arrow: stays easy to hit, smaller arrow or not
// HOVER PREVIEW on a circle: the clash pair + its default box, over everything (preview). Part inside the box = strong colour
const preGroup  = new THREE.Group();            // hover preview: one sub-group per pair, each fades on its own (crossfade)
const preBoxMat = boxLines.material.clone();
preBoxMat.color.set(0xFFFFFF);                  // white, long dashes: reads on the light see-through model (gray short dashes got lost)
const overlay   = new THREE.Scene();
overlay.add(boxLines, boxArrow, preGroup, new THREE.HemisphereLight(0xffffff, 0x8a8a8a, 2.6));   // own light: else the preview is black
renderer.localClippingEnabled = true;           // preview: the strong copy is cut to its box

/* Circle size follows the zoom, held between a min and max pixel size:
   whole model in view = small dots, mid zoom = full size, very close = smaller again (the circle must not hide the clash). */
const MARK_PX = {marks: [9, 18], markSel: [16, 36]};    // [min, max] px
function sizeMarkers() {
    if (!S.model) return;
    const r = S.model.radius, d = camera.position.distanceTo(controls.target);
    const far  = Math.min(1, r * 0.6 / d);                      // 1 = closer than a quarter of the fit distance
    const near = Math.min(1, Math.max(0.5, d / (r * 0.15)));    // < 1 = very close, down to half size
    for (const [p, [mn, mx]] of [[marks, MARK_PX.marks], [markSel, MARK_PX.markSel]]) p.material.size = Math.max(mn, mx * far * near);
}

let drawQueued = false;
function draw() {
    if (drawQueued) return;
    drawQueued = true;
    requestAnimationFrame(() => {
        drawQueued = false;
        sizeMarkers();
        renderer.render(scene, camera);
        if (boxArrow.visible) aimArrow();
        const cut = renderer.clippingPlanes;            // box edges sit ON the cut planes: draw them uncut, over the model
        renderer.clippingPlanes = [];
        renderer.autoClear = false;
        renderer.render(overlay, camera);
        renderer.autoClear = true;
        renderer.clippingPlanes = cut;
    });
}

/* The view fills the window, the panels float over it. --pl / --pr = width they cover (CSS: HUD, overlays, toast),
   and the camera centre moves to the middle of the free part (setViewOffset), so zoom + fit land where you look. */
const panelW = () => {
    const side = $('side').getBoundingClientRect(), ins = $('inspect').getBoundingClientRect();
    return [side.width ? side.right : 0, ins.width ? window.innerWidth - ins.left : 0];
};
const panelsSeen = new ResizeObserver(() => {
    const w = view.clientWidth, h = view.clientHeight, [pl, pr] = panelW();
    if (!w || !h) return;
    document.body.style.setProperty('--pl', pl + 'px');
    document.body.style.setProperty('--pr', pr + 'px');
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.setViewOffset(w, h, (pr - pl) / 2, 0, w, h);
    camera.updateProjectionMatrix();
    draw();
});
for (const id of ['view', 'side', 'inspect']) panelsSeen.observe($(id));


/* Circle sprite drawn once on a canvas. sizeAttenuation off = size in pixels, set per frame by sizeMarkers. */
function makeMarkers(size, selected) {
    const cv = document.createElement('canvas');
    cv.width = cv.height = 128;
    const g = cv.getContext('2d');
    const ring = (r, width, style) => { g.beginPath(); g.arc(64, 64, r, 0, Math.PI * 2); g.lineWidth = width; g.strokeStyle = style; g.stroke(); };
    g.beginPath(); g.arc(64, 64, 40, 0, Math.PI * 2); g.fillStyle = 'rgba(250,77,86,.20)'; g.fill();
    ring(40, 22, 'rgba(22,22,22,.85)');            // dark rim: the circle reads on light geometry too
    ring(40, 13, '#FA4D56');
    if (selected) ring(58, 5, '#FA4D56');
    const map = new THREE.CanvasTexture(cv);
    map.colorSpace = THREE.SRGBColorSpace;      // else the red washes out to pink
    const points = new THREE.Points(new THREE.BufferGeometry(), new THREE.PointsMaterial({
        map, size, sizeAttenuation: false, transparent: true, depthTest: false, depthWrite: false}));
    points.frustumCulled = false;
    points.renderOrder   = selected ? 11 : 10;
    points.visible       = false;
    return points;
}

/* Double arrow <-> drawn once, yellow with a dark rim like the circles. aimArrow turns it along its face axis each frame. */
function arrowTexture() {
    const cv = document.createElement('canvas');
    cv.width = cv.height = 128;
    const g = cv.getContext('2d');
    const path = () => { g.beginPath(); g.moveTo(16, 64); g.lineTo(112, 64); g.moveTo(40, 40); g.lineTo(16, 64); g.lineTo(40, 88); g.moveTo(88, 40); g.lineTo(112, 64); g.lineTo(88, 88); };
    g.lineCap = g.lineJoin = 'round';
    path(); g.lineWidth = 22; g.strokeStyle = 'rgba(22,22,22,.85)'; g.stroke();
    path(); g.lineWidth = 11; g.strokeStyle = '#' + new THREE.Color(COLOR_UI).getHexString(); g.stroke();
    const map = new THREE.CanvasTexture(cv);
    map.colorSpace = THREE.SRGBColorSpace;
    return map;
}

function aimArrow() {                           // screen angle of the face axis + constant pixel size (sizeAttenuation off: scale = part of the view height)
    const p = boxArrow.position, a = p.clone().project(camera), b = p.clone().add(new THREE.Vector3().setComponent(face.k, 1)).project(camera);
    boxArrow.material.rotation = Math.atan2((b.y - a.y) * view.clientHeight, (b.x - a.x) * view.clientWidth);
    boxArrow.scale.setScalar(ARROW_PX / view.clientHeight * 2 * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)));
}

function setPoints(points, list) {
    points.geometry.setAttribute('position', new THREE.Float32BufferAttribute(list.flat(), 3));
    points.visible = list.length > 0;
}

function clearGroup(group) {
    for (const obj of group.children) { obj.geometry.dispose(); obj.material.dispose(); }
    group.clear();
}

/* One mesh per category: 30 draw calls instead of 7000. */
function buildScene() {
    const {meta, P, I, els} = S.model;
    clearGroup(modelGroup);
    const nCat = meta.cats.length;
    const nVert = new Array(nCat).fill(0), nIdx = new Array(nCat).fill(0);
    for (const e of els) { nVert[e.cat] += e.nv; nIdx[e.cat] += e.ni; }
    const pos = nVert.map(n => new Float32Array(n * 3)), idx = nIdx.map(n => new Uint32Array(n));
    const atV = new Array(nCat).fill(0), atI = new Array(nCat).fill(0);
    for (const e of els) {
        const c = e.cat;
        pos[c].set(P.subarray(e.v0 * 3, (e.v0 + e.nv) * 3), atV[c] * 3);
        for (let k = 0; k < e.ni; k++) idx[c][atI[c] + k] = I[e.i0 + k] + atV[c];
        atV[c] += e.nv; atI[c] += e.ni;
    }

    const box = new THREE.Box3();
    for (let c = 0; c < nCat; c++) {
        const geo = new THREE.BufferGeometry();
        geo.setAttribute('position', new THREE.BufferAttribute(pos[c], 3));
        geo.setIndex(new THREE.BufferAttribute(idx[c], 1));
        geo.computeVertexNormals();
        geo.computeBoundingBox();
        box.union(geo.boundingBox);
        const gray = new THREE.Color().setHSL(0, 0, 0.42 + 0.34 * ((c * 0.618) % 1));          // a different neutral gray per category
        modelGroup.add(new THREE.Mesh(geo, new THREE.MeshLambertMaterial({color: gray, side: THREE.DoubleSide, transparent: true})));   // always transparent: X-RAY + hover fade never switch the shader (= a stutter frame)
    }
    S.model.center = box.getCenter(new THREE.Vector3());
    S.model.radius = box.getSize(new THREE.Vector3()).length() / 2;
    camera.near = Math.max(0.1, S.model.radius / 1500);
    camera.far  = S.model.radius * 40;
    camera.updateProjectionMatrix();
}

/* A single element as its own mesh + edges, straight from the big arrays (no copy). */
function addHighlight(e, color, opacity, dim, group = hiGroup) {     // dim = the other element of the clash is the picked one
    const {P, I} = S.model;
    const geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.BufferAttribute(P.subarray(e.v0 * 3, (e.v0 + e.nv) * 3), 3));
    geo.setIndex(new THREE.BufferAttribute(new Uint32Array(I.buffer, I.byteOffset + e.i0 * 4, e.ni), 1));
    geo.computeVertexNormals();
    group.add(new THREE.Mesh(geo, new THREE.MeshLambertMaterial({color, side: THREE.DoubleSide, transparent: true, opacity: dim ? 0.06 : opacity, depthWrite: false})),
              new THREE.LineSegments(new THREE.EdgesGeometry(geo, 25), new THREE.LineBasicMaterial({color, transparent: true, opacity: dim ? 0.25 : 1})));
}

/* Model turns see-through when X-RAY is on, or fades there while the mouse is on a circle (peek 0..1, see preview).
   Until the first click on X-RAY it follows the selection (on with a clash): the clash is never hidden behind a wall. */
function applyGhost() {
    if (!S.xrayOwn) S.xray = S.sel >= 0;
    $('btn-xray').classList.toggle('on', S.xray);
    const k = S.xray ? 1 : peek.t;              // 0 = solid, 1 = see-through
    for (const mesh of modelGroup.children) {
        mesh.material.opacity    = 1 - 0.94 * k;
        mesh.material.depthWrite = k < 0.45;    // mostly solid: near faces still hide far ones (else the model looks inside-out mid fade)
    }
    draw();
}

/* ISOLATE hides the model, SECTION BOX cuts everything to a box around the clash. Both only act on a selected clash. */
function applyFocus() {
    const c = S.clashes[S.sel], on = !!(S.box && c);
    modelGroup.visible = !(S.iso && c);
    if (on && !S.cut) S.cut = {mn: c.mn.map(v => v - PAD_BOX), mx: c.mx.map(v => v + PAD_BOX)};
    renderer.clippingPlanes = on ? boxPlanes(S.cut.mn, S.cut.mx) : [];
    boxLines.visible = on;
    const g = on && grips().find(isFace);
    boxArrow.visible = !!g;
    if (g) boxArrow.position.copy(g.p);
    if (on) boxEdges(boxLines, S.cut.mn, S.cut.mx);
}

function boxEdges(lines, mn, mx) {              // dashed edges of the box mn..mx (arrays, feet)
    mn = new THREE.Vector3().fromArray(mn); mx = new THREE.Vector3().fromArray(mx);
    const size = mx.clone().sub(mn), cube = new THREE.BoxGeometry(size.x, size.y, size.z);   // real size, not a scaled unit cube: dashes stay even on every edge
    lines.geometry.dispose();
    lines.geometry = new THREE.EdgesGeometry(cube);
    cube.dispose();
    lines.computeLineDistances();
    lines.material.dashSize = Math.max(size.x, size.y, size.z) / 60;
    lines.material.gapSize  = lines.material.dashSize * 0.6;
    lines.position.addVectors(mn, mx).multiplyScalar(0.5);
}

const boxPlanes = (mn, mx) => [0, 1, 2].flatMap(k => {          // 6 planes, keep: mn <= p[k] <= mx
    const n = new THREE.Vector3().setComponent(k, 1);
    return [new THREE.Plane(n, -mn[k]), new THREE.Plane(n.clone().negate(), mx[k])];
});

/* HOVER PREVIEW: circle under the mouse = model fades see-through, the pair lights up + its default box.
   Each element twice: whole = faint, the part inside the box = strong. Fades in / out, never a jump:
   peek.t (0..1) = model see-through, every pair has its own t: circle to circle = old pair fades out while the new one fades in. */
const PEEK_MS = {in: 380, out: 340, hold: 300};  // hold = wait before fading out: the next circle takes over without a blink
const peek = {t: 0, goal: 0, at: 0, raf: 0, hold: 0};
const ease = t => t * t * (3 - 2 * t);          // smoothstep: soft start + soft end
const fade = (t, goal, dt) => goal ? Math.min(1, t + dt / PEEK_MS.in) : Math.max(0, t - dt / PEEK_MS.out);
function preview(i, now = false) {              // null / the selected clash = fade out, after PEEK_MS.hold unless 'now'
    const c = i !== null && i !== S.sel ? S.clashes[i] : null;
    clearTimeout(peek.hold);
    if (!c && peek.goal && !now) { peek.hold = setTimeout(() => preview(null, true), PEEK_MS.hold); return; }
    for (const pair of preGroup.children) pair.userData.goal = c && pair.userData.i === i ? 1 : 0;   // same circle again: it fades back in
    if (c && !preGroup.children.some(pair => pair.userData.i === i)) {
        const pair = new THREE.Group();
        pair.userData = {i, t: 0, goal: 1};
        const els = S.model.els, mn = c.mn.map(v => v - PAD_BOX), mx = c.mx.map(v => v + PAD_BOX), planes = boxPlanes(mn, mx);
        for (const [e, color] of [[els[c.a], COLOR_A], [els[c.b], COLOR_B]]) for (const strong of [false, true]) {
            const n = pair.children.length;
            addHighlight(e, color, 1, false, pair);
            for (const o of pair.children.slice(n)) {
                o.material.depthTest      = false;                              // seen through walls
                o.material.clippingPlanes = strong ? planes : null;
                o.renderOrder             = strong ? 2 : 1;
                o.userData.full           = o.isMesh ? (strong ? 0.75 : 0.12) : (strong ? 1 : 0.3);   // opacity at t = 1
                o.material.opacity        = 0;                                  // no full-colour first frame
            }
        }
        const box = new THREE.LineSegments(new THREE.BufferGeometry(), preBoxMat.clone());
        boxEdges(box, mn, mx);
        box.material.dashSize *= 2.5;
        box.material.gapSize   = box.material.dashSize * 0.4;
        box.material.opacity   = 0;
        box.userData.full      = 1;
        pair.add(box);
        preGroup.add(pair);
    }
    peek.goal = c ? 1 : 0;
    peek.at   = performance.now();
    if (!peek.raf) peek.raf = requestAnimationFrame(peekStep);
}

function peekStep(now) {
    const dt = now - peek.at;
    peek.at  = now;
    peek.t   = fade(peek.t, peek.goal, dt);
    let busy = peek.t !== peek.goal;
    for (const pair of [...preGroup.children]) {
        const u = pair.userData;
        u.t = fade(u.t, u.goal, dt);
        const k = ease(u.t);
        for (const o of pair.children) o.material.opacity = o.userData.full * k;
        if (!u.t && !u.goal) { clearGroup(pair); preGroup.remove(pair); }
        else if (u.t !== u.goal) busy = true;
    }
    applyGhost();
    peek.raf = busy ? requestAnimationFrame(peekStep) : 0;
}

const isFace = g => !!face && g.k === face.k && g.s === face.s;

function grips() {                              // the 6 face centres of the section box. k = axis, s = 0 min face / 1 max face
    const {mn, mx} = S.cut, mid = mn.map((v, k) => (v + mx[k]) / 2);
    return [0, 1, 2].flatMap(k => [0, 1].map(s => { const p = [...mid]; p[k] = s ? mx[k] : mn[k]; return {k, s, p: new THREE.Vector3().fromArray(p)}; }));
}

let flight = 0;
function flyTo(center, dist) {
    const dir   = camera.position.clone().sub(controls.target).normalize();
    const pos1  = center.clone().addScaledVector(dir, dist);
    const pos0  = camera.position.clone(), tgt0 = controls.target.clone(), t0 = performance.now(), id = ++flight;
    (function step() {
        if (id !== flight) return;                              // a newer flight took over
        const t = Math.min(1, (performance.now() - t0) / 350), k = t * (2 - t);
        camera.position.lerpVectors(pos0, pos1, k);
        controls.target.lerpVectors(tgt0, center, k);
        controls.update();
        draw();
        if (t < 1) requestAnimationFrame(step);
    })();
}

const zoomDist = c => Math.min(Math.max(c.size * 3, 14), S.model.radius * 2);   // camera distance when zoomed on clash c

function zoomIn() {                             // on the selected clash
    const c = S.clashes[S.sel];
    if (c) flyTo(new THREE.Vector3().fromArray(c.c), zoomDist(c));
}

function isClose() {                            // camera near the selected clash = the next zoom goes out
    const c = S.clashes[S.sel];
    return !c || camera.position.distanceTo(new THREE.Vector3().fromArray(c.c)) < zoomDist(c) * 1.5;
}

function zoomToggle() {                         // ZOOM button + Z: in on the clash, again = out to the whole model
    isClose() ? zoomOut() : zoomIn();
}

function zoomOut() {                            // the whole model, smooth like zoomIn (fit = the jump of a fresh model)
    if (S.model) flyTo(S.model.center, S.model.radius * 2.4);
}

function syncZoom() {                           // icon: + = next click zooms in, - = out
    $('btn-zoom').classList.toggle('out', isClose());
}

function fit() {                                // the whole model
    if (!S.model) return;
    flight++;
    controls.target.copy(S.model.center);
    camera.position.copy(S.model.center).addScaledVector(new THREE.Vector3(-0.6, -0.75, 0.55).normalize(), S.model.radius * 2.4);
    controls.update();
    draw();
}

/* Mouse on the viewer. Red circle: hover = its row lit + small card, click (not drag) = select.
   Blue grip of the SECTION BOX: drag = move that face. Circles + grips have a pixel size, so the tests are in screen space. */
const cv = renderer.domElement, ndc = new THREE.Vector3(), tmp = new THREE.Vector3();
function nearest(items, at, e, maxPx) {         // item closest to the mouse within maxPx, null = none
    let best = null, bestD = maxPx;
    for (const it of items) {
        ndc.copy(at(it)).project(camera);
        if (ndc.z < -1 || ndc.z > 1) continue;  // behind the camera
        const d = Math.hypot((ndc.x + 1) / 2 * view.clientWidth - e.offsetX, (1 - ndc.y) / 2 * view.clientHeight - e.offsetY);
        if (d < bestD) { bestD = d; best = it; }
    }
    return best;
}
const inCut  = p => !boxLines.visible || [0, 1, 2].every(k => p[k] >= S.cut.mn[k] && p[k] <= S.cut.mx[k]);   // SECTION BOX on: circles outside it are cut away
const markAt = e => marks.visible ? nearest(S.shown.filter(i => inCut(S.clashes[i].c)), i => tmp.fromArray(S.clashes[i].c), e, 16) : null;   // only circles you can see
const gripAt = e => boxArrow.visible ? nearest(grips().filter(isFace), g => g.p, e, GRAB_PX) : null;
const mouseNdc = e => new THREE.Vector2(e.offsetX / view.clientWidth * 2 - 1, 1 - e.offsetY / view.clientHeight * 2);

function faceAt(e) {                            // mouse over the section box: the face whose centre is nearest on screen, back faces too. null = mouse off the box
    if (!boxLines.visible) return null;
    ray.setFromCamera(mouseNdc(e), camera);
    if (!ray.ray.intersectBox(new THREE.Box3(new THREE.Vector3().fromArray(S.cut.mn), new THREE.Vector3().fromArray(S.cut.mx)), new THREE.Vector3())) return null;
    return nearest(grips(), g => g.p, e, Infinity);
}

function hoverFace(f) {                         // show the grip of face f only. Redraw only when it changed
    if (f?.k === face?.k && f?.s === face?.s) return;
    face = f;
    applyFocus();
    draw();
}

let downAt = null, drag = null, hovI = null;
cv.addEventListener('pointerdown', e => {       // capture: runs before OrbitControls, so a grip drag does not orbit
    downAt = [e.clientX, e.clientY];
    controls.mouseButtons.MIDDLE = e.shiftKey ? THREE.MOUSE.PAN : THREE.MOUSE.DOLLY;   // Shift + wheel button = orbit (OrbitControls: PAN + Shift = rotate)
    const g = e.button === 0 && gripAt(e);
    if (!g) return;
    drag = g;
    controls.enabled = false;
    cv.setPointerCapture(e.pointerId);
    hover(null);
}, true);
cv.addEventListener('pointermove', e => {
    if (drag) return dragFace(e);
    if (e.buttons) return;                      // orbit / pan
    hoverFace(faceAt(e));
    const g = gripAt(e), i = g ? null : markAt(e);
    cv.style.cursor = g ? 'grab' : i !== null ? 'pointer' : '';
    hover(i, e);
});
cv.addEventListener('pointerleave', () => { if (!drag) { hover(null); hoverFace(null); } });
cv.addEventListener('pointerup', e => {
    if (drag) { drag = null; controls.enabled = true; hoverFace(faceAt(e)); return; }
    if (!downAt || e.button !== 0 || Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]) > 4) return;
    const i = markAt(e);
    if (i !== null) select(i);
});

function hover(i, e) {                          // i = clash under the mouse, null = none
    if (i !== hovI) {
        $('clash-table').querySelector('.clash.hov')?.classList.remove('hov');
        const row = i !== null && $('clash-table').querySelector(`.clash[data-i="${i}"]`);
        if (row) { row.classList.add('hov'); row.scrollIntoView({block: 'nearest'}); }
        hovI = i;
        preview(i);
    }
    const tip = $('hud-hover');
    tip.hidden = i === null;
    if (i === null) return;
    const c = S.clashes[i];
    tip.innerHTML = `<b>${String(i + 1).padStart(3, '0')}</b>${esc(c.pair.toUpperCase())}${c.kind ? '<span>FULLY INSIDE</span>' : ''}`;
    tip.style.left = Math.min(e.offsetX + 14, view.clientWidth - tip.offsetWidth - 8) + 'px';      // stays inside the viewer
    tip.style.top  = Math.min(e.offsetY + 18, view.clientHeight - tip.offsetHeight - 8) + 'px';
}

const ray = new THREE.Raycaster(), onAxis = new THREE.Vector3();
function dragFace(e) {                          // the grabbed face follows the mouse along its own axis
    const {k, s, p} = drag, cut = S.cut, far = new THREE.Vector3().setComponent(k, S.model.radius * 4);
    ray.setFromCamera(mouseNdc(e), camera);
    ray.ray.distanceSqToSegment(p.clone().sub(far), p.clone().add(far), null, onAxis);   // point of the axis line nearest to the mouse ray
    const v = onAxis.getComponent(k), thin = 100 / FT_MM;                                 // box at least 100 mm thick
    if (s) cut.mx[k] = Math.max(v, cut.mn[k] + thin);
    else   cut.mn[k] = Math.min(v, cut.mx[k] - thin);
    applyFocus();
    draw();
}


// ╦═╗╔═╗╦  ╦╦╔╦╗
// ╠╦╝║╣ ╚╗╔╝║ ║
// ╩╚═╚═╝ ╚╝ ╩ ╩   messages from script.py
//░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░
window.chrome.webview.addEventListener('message', e => {
    const m = e.data;
    if (m.type === 'init')      onInit(m);
    if (m.type === 'progress' && !$('btn-cancel').hidden) {          // LOAD: 0-100 % in the busy card. Hidden CANCEL = cancelling, keep that text
        busyProgress(m.done / m.total);
        $('busy-text').textContent = `Reading Revit's geometry  ${Math.floor(m.done / m.total * 100)}%\n` +
                                     `${m.done.toLocaleString()} / ${m.total.toLocaleString()} elements`;
    }
    if (m.type === 'model')     onModel(m).catch(err => failLoad(String(err)));
    if (m.type === 'cancelled') failLoad('');
    if (m.type === 'error')     failLoad(m.text);
});

function failLoad(text) {
    busy(null);
    S.pendingTests = null;                                       // MATRIX load failed or cancelled: no presets
    if (S.loading) { S.loading = false; openSetup(); }          // back to the category list
    if (text) toast(text, true);
}

function onInit(m) {
    const [whole, view] = $('scope').children;
    whole.classList.toggle('on', !m.use_view);
    view.classList.toggle('on', !!m.use_view);
    whole.title = 'Every element of the model and its checked links';
    view.title  = m.can_view || m.use_view ? `Only what the active Revit view "${m.view}" shows` : 'Needs a 3D, plan or section view active in Revit';
    view.disabled = !m.can_view && !m.use_view;
    $('phase').innerHTML = m.phases.map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join('');
    $('phase').value     = m.phase;
    $('phase').disabled  = m.use_view || !m.phases.length;       // current view: the view owns the phase
    $('phase').title     = m.use_view ? 'Locked to the phase of the view. Change it in Revit (view properties), then RESCAN.'
                                      : 'Elements that exist at the end of this phase';

    const ticks = new Map(linkBoxes().map(b => [b.value, b.checked]));          // a rescan keeps the ticks. New link = on
    const main  = !$('use-main') || $('use-main').checked;
    const total = k => m.cats.reduce((n, c) => n + c.counts[k], 0);             // elements of model k (0 = main)
    $('setup-models').innerHTML = `<div class="well-bar"><span class="well-h">REVIT MODELS</span></div><div class="models-row">` +
        `<label class="check main" title="${esc(m.doc)}"><input id="use-main" type="checkbox"${main ? ' checked' : ''}><i></i>` +
        `<span class="name">Main: <em>${esc(m.doc)}</em></span><span class="n">${total(0)}</span></label>` +
        `<div class="links-cell"><button id="links-tick" class="check" title="All links on / off"${m.links.length ? '' : ' disabled'}><i></i><span class="name">Links</span><span class="n"></span></button>` +
        `<button id="btn-links" title="Pick which links"${m.links.length ? '' : ' disabled'}><span></span>` +
        `<svg viewBox="0 0 24 24"><path d="M21 4h-7M10 4H3M21 12h-9M8 12H3M21 20h-5M12 20H3M14 2v4M8 10v4M16 18v4"/></svg></button></div></div>`;
    $('links-list').innerHTML = m.links.map((l, k) =>                         // LINKS popup: one tick per linked model
        `<label class="check" title="${esc(l.title)}"><input type="checkbox" value="${l.id}" data-n="${total(k + 1)}"${ticks.get(String(l.id)) === false ? '' : ' checked'}><i></i>` +
        `<span class="name">${esc(l.name)}</span><span class="n">${total(k + 1)}</span></label>`).join('');
    S.scan = m;
    syncLinks();
    listSetup();
    busy(null);
    openSetup();
}

/* Category list of the open model + the ticked links. 'counts' of a category = one number per model, 0 = the open one. */
function listSetup() {
    const use   = [$('use-main').checked, ...linkBoxes().map(b => b.checked)];
    const count = c => c.counts.reduce((n, v, k) => n + (use[k] ? v : 0), 0);
    const ticks = new Set(setupBoxes().filter(b => b.checked).map(b => b.value));   // a rescan keeps the ticks. Start = nothing ticked
    const box   = c => `<label class="check"><input type="checkbox" value="${c.id}" data-group="${c.group}"${ticks.has(String(c.id)) ? ' checked' : ''}><i></i>` +
                       `<span class="name">${esc(c.name)}</span><span class="n">${count(c)}</span></label>`;
    $('setup-list').innerHTML = GROUPS.map(group => {
        const cats = S.scan.cats.filter(c => c.group === group && count(c));
        return cats.length ? `<button class="cat-group check" data-group="${group}" title="All / none of ${group}"><i></i>${group}</button>` +
                             `<div class="cols">${cats.map(box).join('')}</div>` : '';
    }).join('');
    listMatrix();
}

async function onModel(m) {
    busy('Building the 3D view…');
    const [meta, buf] = await Promise.all([fetch(m.meta).then(r => r.json()), fetch(m.bin).then(r => r.arrayBuffer())]);
    const P   = new Float32Array(buf, 0, meta.n_vert * 3);
    const I   = new Int32Array(buf, meta.n_vert * 12, meta.n_idx);
    const els = meta.els.map(e => ({id: e[0], cat: e[1], v0: e[2], nv: e[3], i0: e[4], ni: e[5], name: e[6], link: meta.links[e[7]]}));
    S.model   = {meta, P, I, els};
    S.loading = false;
    buildScene();

    const table = new Int32Array(els.length * 5);
    els.forEach((e, k) => table.set([e.v0, e.nv, e.i0, e.ni, e.cat], k * 5));
    worker.postMessage({type: 'model', positions: P, indices: I, els: table});

    S.setA = new Set();                         // nothing picked: the user (or a preset) decides A + B
    S.setB = new Set();
    if (S.pendingTests) savePairPresets(S.pendingTests);    // MATRIX load: one preset per pair
    S.pendingTests = null;
    listPresets();
    S.tested = false;
    setClashes([]);
    $('inspect').hidden = true;                 // comes back with the first test of this model
    $('cat-find').value = '';
    renderCats();
    $('side').classList.remove('off');
    busy(null);
    fit();
    if (meta.failed) toast(`${meta.failed} elements have unreadable geometry. They are left out.`, true);
}


// ╔═╗╔═╗╔╦╗╦ ╦╔═╗
// ╚═╗║╣  ║ ║ ║╠═╝
// ╚═╝╚═╝ ╩ ╚═╝╩     pick the categories that Revit reads
//░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░
const setupBoxes = () => [...$('setup-list').querySelectorAll('input')];       // categories
const linkBoxes  = () => [...$('links-list').querySelectorAll('input')];       // linked models (LINKS popup), same order as 'links' of the scan

function syncLinks() {                          // LINKS row: box = all / some (dash) / none ticked, pill = ticked / total (hint: can be a part)
    const boxes = linkBoxes(), on = boxes.filter(b => b.checked).length, n = boxes.length;
    const box = $('links-tick').querySelector('i');
    box.classList.toggle('on',   n > 0 && on === n);
    box.classList.toggle('some', on > 0 && on < n);
    $('btn-links').querySelector('span').textContent = `${on}/${n}`;
    $('links-tick').querySelector('.n').textContent = boxes.reduce((s, b) => s + (b.checked ? +b.dataset.n : 0), 0);   // elements of the ticked links
}

function openSetup() {
    $('setup').hidden    = false;
    $('btn-back').hidden = !S.model;
    syncSetup();
}

function syncSetup() {                          // LOAD needs a model + a category tick. Group title box = all / some (dash) / none of its categories
    const boxes = setupBoxes();
    const anyModel = [$('use-main'), ...linkBoxes()].some(b => b.checked);
    $('btn-load').disabled = !anyModel || (MX.mode === 'matrix' ? !liveTests().length : !boxes.some(b => b.checked));
    for (const head of $('setup-list').querySelectorAll('.cat-group')) {
        const own = boxes.filter(b => b.dataset.group === head.dataset.group), on = own.filter(b => b.checked).length;
        head.firstChild.classList.toggle('on',   on === own.length);
        head.firstChild.classList.toggle('some', on > 0 && on < own.length);
    }
}

function pickSetup(test) {
    for (const b of setupBoxes()) b.checked = test(b);
    syncSetup();
}

function askScan(useView) {                     // no true / false given = keep the scope
    if (typeof useView !== 'boolean') useView = S.scan.use_view;
    busy('Waiting for Revit…');
    post({type: 'scan', view: useView, phase: Number($('phase').value)});
}

$('scope').onclick = e => {                     // click the other option = scan again with that scope
    const b = e.target.closest('button');
    if (!b || b.disabled || (b.dataset.view === '1') === !!S.scan.use_view) return;
    askScan(b.dataset.view === '1');
};
$('phase').onchange      = askScan;
$('setup-list').addEventListener('change', syncSetup);
$('setup-models').addEventListener('change', () => { listSetup(); syncSetup(); });
const pickLinks = on => { for (const b of linkBoxes()) b.checked = on; syncLinks(); listSetup(); syncSetup(); };
let linksKept = null;                           // link ticks before the Links box went off: on again = these back (5/6 stays 5/6)
$('setup-models').addEventListener('click', e => {                 // box: any link on -> all off, again = the kept ticks. Pill: pick which
    if (e.target.closest('#links-tick')) {
        const boxes = linkBoxes(), on = boxes.filter(b => b.checked);
        if (on.length) linksKept = on.map(b => b.value);
        for (const b of boxes) b.checked = !on.length && (!linksKept || linksKept.includes(b.value));
        if (!on.length && !boxes.some(b => b.checked)) for (const b of boxes) b.checked = true;   // kept links gone after a rescan: all
        syncLinks(); listSetup(); syncSetup();
    }
    if (e.target.closest('#btn-links'))  openLinks();
});
function openLinks() {                          // dropdown right under the Links cell, as wide as it, down to the card bottom
    const cell = $('links-tick').parentNode.getBoundingClientRect(), box = $('setup').getBoundingClientRect(), card = $('links-pop').firstElementChild;
    card.style.left      = cell.left - box.left + 'px';
    card.style.top       = cell.bottom - box.top + 4 + 'px';
    card.style.width     = Math.max(cell.width, 320) + 'px';
    card.style.maxHeight = box.bottom - cell.bottom - 24 + 'px';
    $('links-pop').hidden = false;
}
$('links-list').addEventListener('change', () => { syncLinks(); listSetup(); syncSetup(); });
$('links-all').onclick  = () => pickLinks(true);
$('links-none').onclick = () => pickLinks(false);
$('links-done').onclick = () => { $('links-pop').hidden = true; };
$('links-pop').onclick  = e => { if (e.target === e.currentTarget) $('links-pop').hidden = true; };     // click outside the card = close
$('pick-all').onclick   = () => pickSetup(() => true);
$('pick-none').onclick  = () => pickSetup(() => false);
$('setup-list').addEventListener('click', e => {   // group title: tick all of the discipline. All ticked already = untick them
    const head = e.target.closest('.cat-group');
    if (!head) return;
    const on = !head.firstChild.classList.contains('on');
    pickSetup(b => b.dataset.group === head.dataset.group ? on : b.checked);
});
$('btn-rescan').onclick = askScan;
$('btn-reload').onclick = askScan;
$('btn-back').onclick   = () => { $('setup').hidden = true; };
$('btn-load').onclick   = () => {
    S.loading = true;
    $('setup').hidden = true;
    busy("Reading Revit's geometry of selected categories", () => {      // CANCEL: script.py stops at its next progress call
        post({type: 'cancel'});
        $('busy-text').textContent = 'Cancelling…';
        $('btn-cancel').hidden = true;
    });
    const ticked = boxes => boxes.filter(b => b.checked).map(b => Number(b.value));
    let cats = ticked(setupBoxes());
    S.pendingTests = null;
    if (MX.mode === 'matrix') {                  // the categories of the checked pairs, each once. Presets come with the model (onModel)
        const tests = liveTests();
        cats = [...new Set(tests.flat())];
        S.pendingTests = tests.map(([a, b]) => [catName(a), catName(b)]);
    }
    post({type: 'load', cats, links: ticked(linkBoxes()), main: $('use-main').checked});
};


/* MATRIX mode: category pairs instead of categories. Half matrix, flipped: row = set A, column = set B, a cell exists
   when the column comes at or before the row in the list (diagonal = a category against itself). Each pair is tested
   once; the swap button trades the two searches to reach a pair from the other side.
   LOAD = the categories of the checked pairs + one preset per pair, named "A × B" (same name again = updated). */
const MODE_KEY = 'b95-clash-setup-mode', ZOOM_KEY = 'b95-clash-matrix-zoom';
const store = {                                 // localStorage can throw (see PRESETS): a failed read = the default
    get: (k, d) => { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch { /* not kept, works for this session */ } },
};
const MX = {
    mode:  store.get(MODE_KEY, 'list') === 'matrix' ? 'matrix' : 'list',
    zoom:  Math.min(2, Math.max(0.5, Number(store.get(ZOOM_KEY, 1)) || 1)),
    tests: new Set(),                           // checked pairs as "idA|idB" (category ids of the scan: a rescan keeps them)
    fold:  new Set(),                           // group headings closed by a click. A row search opens them all
    order: [],                                  // categories in the matrix, list order: GROUPS, then name
};
const mxKey   = (a, b) => `${a}|${b}`;
const mxPair  = k => k.split('|').map(Number);
const catName = id => (S.scan.cats.find(c => c.id === id) || {}).name || String(id);
const pairName = (a, b) => `${a} × ${b}`;       // preset name of a pair (names, not ids)
const liveTests = () => [...MX.tests].map(mxPair).filter(([a, b]) => MX.order.includes(a) && MX.order.includes(b));   // pairs whose categories are in the checked models

function setMode(mode) {
    MX.mode = mode;
    store.set(MODE_KEY, mode);
    for (const b of $('setup-mode').children) b.classList.toggle('on', b.dataset.mode === mode);
    $('setup-cats').hidden   = mode === 'matrix';
    $('setup-matrix').hidden = mode !== 'matrix';
    $('setup-tests').hidden  = mode !== 'matrix';
    if (S.scan) syncSetup();                    // first call: before the first scan, no model boxes yet
}

function setZoom(z) {
    MX.zoom = Math.min(2, Math.max(0.5, Math.round(z * 10) / 10));
    $('mx').style.setProperty('--cs', `${19 * MX.zoom}px`);
    $('mx-zoom-n').textContent = `${Math.round(MX.zoom * 100)}%`;
    store.set(ZOOM_KEY, MX.zoom);
}

/* Same categories, groups and counts as the LIST (listSetup): categories with elements in the checked models */
function listMatrix() {
    if (!S.scan) return;
    const use   = [$('use-main').checked, ...linkBoxes().map(b => b.checked)];
    const count = c => c.counts.reduce((n, v, k) => n + (use[k] ? v : 0), 0);
    const cats  = GROUPS.flatMap(g => S.scan.cats.filter(c => c.group === g && count(c)));
    MX.order = cats.map(c => c.id);
    const qa = $('mx-find-a').value.trim().toLowerCase(), qb = $('mx-find-b').value.trim().toLowerCase();
    const at  = id => MX.order.indexOf(id);
    const shut = g => MX.fold.has(g) && !qa && !qb;
    const cols = cats.filter(c => !shut(c.group) && c.name.toLowerCase().includes(qb));
    let cells = 0;
    let html = `<tr><th class="corner"><span>ROW A · COLUMN B</span></th>` +
               cols.map(c => `<th class="${qb ? 'hit' : ''}" data-col="${c.id}" title="${esc(c.name)} as B against every row"><div>${esc(c.name)}</div></th>`).join('') + '</tr>';
    for (const g of GROUPS) {
        const all  = cats.filter(c => c.group === g);
        const rows = all.filter(c => c.name.toLowerCase().includes(qa));
        if (!all.length || (qa && !rows.length)) continue;
        html += `<tr><td class="gr" data-fold="${g}">${shut(g) ? '&#9656;' : '&#9662;'} ${g}</td><td colspan="${cols.length}"></td></tr>`;
        if (shut(g)) continue;
        for (const r of rows) {
            html += `<tr><td class="rn${qa ? ' hit' : ''}" data-row="${r.id}" title="${esc(r.name)}: ${count(r)} elements. Click = every pair of it">${esc(r.name)}</td>`;
            for (const c of cols) {
                if (at(c.id) > at(r.id)) { html += '<td></td>'; continue; }    // other half: same pair, reached with swap
                cells++;
                const k = mxKey(r.id, c.id);
                html += `<td><button class="mx-cell${MX.tests.has(k) ? ' on' : ''}${r.id === c.id ? ' dia' : ''}" data-k="${k}" ` +
                        `title="${esc(pairName(r.name, c.name))}"></button></td>`;
            }
            html += '</tr>';
        }
    }
    $('mx').innerHTML = html;
    const stuck = (qa || qb) && !cells;
    $('mx-hint').hidden = !stuck;
    $('mx-swap').classList.toggle('nudge', !!stuck);
    listTests();
}

/* SELECTED TESTS: one row per checked pair. Tag = what LOAD does: new preset, updates the preset of that name,
   or skipped (a category not in the checked models) */
function listTests() {
    const have = presets();
    const rows = [...MX.tests].map(mxPair).map(([a, b]) => ({a, b, name: pairName(catName(a), catName(b)), live: MX.order.includes(a) && MX.order.includes(b)}))
        .sort((x, y) => x.name.localeCompare(y.name));
    const live = rows.filter(r => r.live);
    $('tests-n').textContent = live.length;
    $('tests-cats').textContent = live.length ? `${new Set(live.flatMap(r => [r.a, r.b])).size} categories to load` : '';
    $('tests-list').innerHTML = rows.map(r => {
        const tag = !r.live ? '<span class="tag off" title="A category of this pair has no elements in the checked models">SKIPPED</span>'
                  : have[r.name] ? '<span class="tag upd">UPDATES PRESET</span>' : '<span class="tag new">NEW PRESET</span>';
        return `<div class="test${r.live ? '' : ' off'}" data-k="${mxKey(r.a, r.b)}" title="Show in the matrix">` +
               `<span class="pair"><i class="sw" style="background:var(--red)"></i>${esc(catName(r.a))} <span style="color:var(--faint)">×</span> ` +
               `<i class="sw" style="background:var(--green)"></i>${esc(catName(r.b))}</span>${tag}` +
               `<button class="x" title="Remove this test">${SVG_X}</button></div>`;
    }).join('') || '<div class="empty">Check cells in the matrix to add tests.</div>';
    syncSetup();
}

function lineOf(id) {                           // every pair of a category: its row (A) up to the diagonal, its column (B) below it
    const i = MX.order.indexOf(id);
    return MX.order.map((c, j) => j <= i ? mxKey(id, c) : mxKey(c, id));
}
function toggleLine(id) {                       // all its pairs on -> off, else -> all on
    const keys = lineOf(id), full = keys.every(k => MX.tests.has(k));
    for (const k of keys) full ? MX.tests.delete(k) : MX.tests.add(k);
    listMatrix();
}

$('setup-mode').onclick = e => {
    const b = e.target.closest('button');
    if (b && b.dataset.mode !== MX.mode) setMode(b.dataset.mode);
};
$('mx').addEventListener('click', e => {
    const t = e.target.closest('[data-k], [data-row], [data-col], [data-fold]');
    if (!t) return;
    if (t.dataset.k) MX.tests.has(t.dataset.k) ? MX.tests.delete(t.dataset.k) : MX.tests.add(t.dataset.k);
    else if (t.dataset.fold) MX.fold.has(t.dataset.fold) ? MX.fold.delete(t.dataset.fold) : MX.fold.add(t.dataset.fold);
    else return toggleLine(Number(t.dataset.row || t.dataset.col));
    listMatrix();
});
$('mx').addEventListener('mouseover', e => {    // cell under the mouse: its row + column names light up
    for (const el of $('mx').querySelectorAll('.hl')) el.classList.remove('hl');
    const cell = e.target.closest('.mx-cell');
    if (!cell) return;
    const [a, b] = mxPair(cell.dataset.k);
    for (const el of $('mx').querySelectorAll(`.rn[data-row="${a}"], th[data-col="${b}"]`)) el.classList.add('hl');
});
$('mx-pane').addEventListener('wheel', e => {   // Ctrl + wheel = zoom, plain wheel = scroll
    if (!e.ctrlKey) return;
    e.preventDefault();
    setZoom(MX.zoom + (e.deltaY < 0 ? 0.1 : -0.1));
}, {passive: false});
$('mx-zoom-in').onclick  = () => setZoom(MX.zoom + 0.1);
$('mx-zoom-out').onclick = () => setZoom(MX.zoom - 0.1);
$('mx-zoom-fit').onclick = () => {              // measure at 100 %, then scale to the pane width
    setZoom(1);
    setZoom(($('mx-pane').clientWidth - 16) / $('mx').scrollWidth);
};
$('mx-find-a').oninput = listMatrix;
$('mx-find-b').oninput = listMatrix;
$('mx-swap').onclick = () => {
    const a = $('mx-find-a').value;
    $('mx-find-a').value = $('mx-find-b').value;
    $('mx-find-b').value = a;
    listMatrix();
};
$('tests-list').addEventListener('click', e => {
    const row = e.target.closest('.test');
    if (!row) return;
    if (e.target.closest('.x')) { MX.tests.delete(row.dataset.k); return listMatrix(); }
    const [a, b] = mxPair(row.dataset.k);       // row click: search both names, open their groups, flash the cell
    $('mx-find-a').value = catName(a);
    $('mx-find-b').value = catName(b);
    for (const id of [a, b]) MX.fold.delete((S.scan.cats.find(c => c.id === id) || {}).group);
    listMatrix();
    const cell = $('mx').querySelector(`[data-k="${row.dataset.k}"]`);
    if (!cell) return;
    cell.scrollIntoView({block: 'nearest', inline: 'nearest'});
    cell.classList.add('flash');
    setTimeout(() => cell.classList.remove('flash'), 1200);
});
$('tests-clear').onclick = e => {               // 1st click = SURE?, 2nd = uncheck every pair
    const b = e.currentTarget;
    if (!MX.tests.size) return;
    if (!b.classList.contains('ask')) return b.classList.add('ask');
    b.classList.remove('ask');
    MX.tests.clear();
    listMatrix();
};

/* After a MATRIX load: one preset per pair, A = row, B = column, tolerance = the current one. Same name = updated */
function savePairPresets(pairs) {
    const all = presets(), tol = Math.max(0, parseFloat($('tol').value) || 0);
    let made = 0, updated = 0;
    for (const [a, b] of pairs) {
        const name = pairName(a, b);
        all[name] ? updated++ : made++;
        all[name] = {a: [a], b: [b], tol};
    }
    if (!savePresets(all)) return;
    openPresets(true);
    toast([made && `${made} preset${made > 1 ? 's' : ''} created`, updated && `${updated} updated`].filter(Boolean).join(', ') +
          '. Click one, then RUN CLASH TEST.');
}

setMode(MX.mode);
setZoom(MX.zoom);


// ╔╦╗╔═╗╔═╗╔╦╗
//  ║ ║╣ ╚═╗ ║
//  ╩ ╚═╝╚═╝ ╩   sets A + B, run, results
//░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░
const worker = new Worker('clash-worker.js');
worker.onmessage = e => {
    const m = e.data;
    if (m.type === 'progress')  busyProgress(m.done / m.total);
    if (m.type === 'cancelled') busy(null);
    if (m.type === 'done') {
        S.tested = true;
        S.run++;
        $('inspect').hidden = false;
        for (const s of S.status.values()) if (s.bin === 'solved') s.bin = s.filed = null;     // new test: a clash that is still there is not solved
        S.xrayOwn = S.xray = S.marks = true;                                                 // test ran: X-RAY, MARKERS on
        $('btn-marks').classList.add('on');
        setClashes(m.clashes);
        applyGhost();
        busy(null);
        toast(`${m.total.toLocaleString()} clashes · ${m.pairs.toLocaleString()} pairs checked · ${(m.ms / 1000).toFixed(1)} s` +
              (m.total > m.clashes.length ? ` · showing the ${m.clashes.length.toLocaleString()} largest` : ''));
    }
};

const GROUPS = ['ARCHITECTURE', 'INTERIOR', 'STRUCTURE', 'MEP - MECHANICAL', 'MEP - ELECTRICAL', 'MEP - PIPING', 'OTHERS'];   // headings of the start list + the A / B list, in this order (CATS_GROUP in script.py)
const FOLDED = new Set();                       // A / B list headings closed by a click. A search opens them all

function renderCats() {
    const {meta, els} = S.model;
    const counts = new Array(meta.cats.length).fill(0);
    for (const e of els) counts[e.cat]++;
    const find = $('cat-find').value.trim().toLowerCase();
    const pick = (set, name, k) => `<button class="pick${set.has(k) ? ' on' : ''}" data-set="${name}" data-cat="${k}">${name}</button>`;
    $('cat-list').innerHTML = GROUPS.map(group => {
        const rows = [...meta.cats.keys()]
            .filter(k => meta.cats[k].group === group && meta.cats[k].name.toLowerCase().includes(find))
            .sort((x, y) => meta.cats[x].name.localeCompare(meta.cats[y].name))
            .map(k => `<div class="cat-row"><span class="name">${esc(meta.cats[k].name)}</span><span class="n">${counts[k]}</span>` +
                      pick(S.setA, 'A', k) + pick(S.setB, 'B', k) + `</div>`);
        const shut = FOLDED.has(group) && !find;
        return rows.length ? `<button class="cat-group${shut ? ' shut' : ''}" data-fold="${group}"><i></i>${group} (${rows.length})</button>` +
                             (shut ? '' : rows.join('')) : '';
    }).join('') || `<div class="empty">No category with this name.</div>`;
    $('all-a').classList.toggle('on', S.setA.size === meta.cats.length);
    $('all-b').classList.toggle('on', S.setB.size === meta.cats.length);
}

function toggleAll(set) {                       // all on -> none, else -> all
    const n = S.model.meta.cats.length, fill = set.size !== n;
    set.clear();
    if (fill) for (let k = 0; k < n; k++) set.add(k);
    renderCats();
}

$('cat-find').oninput = renderCats;
$('all-a').onclick = () => toggleAll(S.setA);
$('all-b').onclick = () => toggleAll(S.setB);
$('cat-list').addEventListener('click', e => {
    const head = e.target.closest('[data-fold]');
    if (head) {
        FOLDED.has(head.dataset.fold) ? FOLDED.delete(head.dataset.fold) : FOLDED.add(head.dataset.fold);
        return renderCats();
    }
    const btn = e.target.closest('.pick');
    if (!btn) return;
    const set = btn.dataset.set === 'A' ? S.setA : S.setB, k = Number(btn.dataset.cat);
    set.has(k) ? set.delete(k) : set.add(k);
    renderCats();
});

/* PRESETS: A / B + tolerance saved by category NAME, so a preset fits any model. Missing categories are skipped.
   #lazy: lives in localStorage of the WebView2 profile (%TEMP%\B95-ClashDetective\webview2): a Windows temp cleanup wipes it.
   Upgrade: JSON file in %APPDATA%, read + written through script.py */
const PRESETS_KEY = 'b95-clash-presets';
const presets = () => { try { return JSON.parse(localStorage.getItem(PRESETS_KEY)) || {}; } catch { return {}; } };
function savePresets(all) {
    try { localStorage.setItem(PRESETS_KEY, JSON.stringify(all)); return true; } catch { toast('Could not save the presets.', true); return false; }
}
function presetNow() {                          // the current A / B + tolerance, by category name
    const names = set => [...set].map(k => S.model.meta.cats[k].name);
    return {a: names(S.setA), b: names(S.setB), tol: Math.max(0, parseFloat($('tol').value) || 0)};
}
const SVG_SAVE = '<svg viewBox="0 0 24 24"><path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7M7 3v4a1 1 0 0 0 1 1h7"/></svg>';
const SVG_X    = '<svg viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></svg>';
function listPresets() {                        // fold at the bottom of CLASH TEST: one quiet text row per preset (#01, #02...)
    const all = presets(), names = Object.keys(all).sort();
    $('preset-n').textContent = names.length;
    $('preset-list').innerHTML = names.map(n =>
            `<div class="preset" data-name="${esc(n)}" title="Apply: ${all[n].a.length} A × ${all[n].b.length} B · ${all[n].tol} mm"><span class="name">${esc(n)}</span>` +
            `<button class="act" data-do="save" data-ask="OVERRIDE?" title="Override preset">${SVG_SAVE}</button>` +
            `<button class="act" data-do="del" data-ask="DELETE?" title="Delete">${SVG_X}</button></div>`).join('') ||
        '<div class="preset-hint">No presets yet... Click + symbol above.</div>';
}
function nextPresetName() {                     // #01, #02...: highest number + 1
    const nums = Object.keys(presets()).map(n => (/^#(\d+)$/.exec(n) || [])[1]).filter(Boolean).map(Number);
    return '#' + String(Math.max(0, ...nums) + 1).padStart(2, '0');
}
function applyPreset(name) {
    const p = presets()[name], cats = S.model.meta.cats;
    if (!p) return;
    const pickNames = names => new Set([...cats.keys()].filter(k => names.includes(cats[k].name)));
    S.setA = pickNames(p.a);
    S.setB = pickNames(p.b);
    $('tol').value = p.tol;
    renderCats();
    const miss = [...new Set([...p.a, ...p.b])].filter(n => !cats.some(c => c.name === n)).length;
    toast(miss ? `Preset ${name} applied. ${miss} of its categories are not in the loaded geometry.` : `Preset ${name} applied.`, !!miss);
}
function openPresets(open) {
    $('presets').classList.toggle('open', open);
    $('preset-list').hidden = !open;
}
$('presets').addEventListener('click', e => {
    if (e.target.closest('#preset-add')) {      // + : saved at once as the next #NN
        if (!S.setA.size || !S.setB.size) return toast('Pick at least one category for A and one for B first.', true);
        const all = presets(), name = nextPresetName();
        all[name] = presetNow();
        if (savePresets(all)) { openPresets(true); listPresets(); toast(`Preset ${name} saved.`); }
        return;
    }
    if (e.target.closest('#preset-head')) return openPresets(!$('presets').classList.contains('open'));
    const row = e.target.closest('.preset'), btn = e.target.closest('button');
    if (!row) return;
    if (!btn) return applyPreset(row.dataset.name);
    if (!btn.classList.contains('ask')) {       // 1st click = OVERRIDE? / DELETE?, 2nd click = do it
        for (const b of $('preset-list').querySelectorAll('.ask')) b.classList.remove('ask');
        return btn.classList.add('ask');
    }
    const all = presets(), name = row.dataset.name, del = btn.dataset.do === 'del';
    if (!del && (!S.setA.size || !S.setB.size)) return toast('Pick at least one category for A and one for B first.', true);
    if (del) delete all[name];
    else all[name] = presetNow();
    if (savePresets(all)) { listPresets(); toast(`Preset ${name} ${del ? 'deleted' : 'overridden'}.`); }
});
document.addEventListener('pointerdown', e => {                     // OVERRIDE? / DELETE? / CLEAR ALL?: a click anywhere else = no
    if (!e.target.closest('.ask')) for (const b of document.querySelectorAll('.ask')) b.classList.remove('ask');
});
listPresets();

$('btn-run').onclick = () => {
    if (!S.setA.size || !S.setB.size) return toast('Pick at least one category for A and one for B.', true);
    const tolMm = Math.max(0, parseFloat($('tol').value) || 0);         // user input: empty or junk = 0
    $('tol').value = tolMm;
    busy('Finding clashes…', () => worker.postMessage({type: 'cancel'}));
    worker.postMessage({type: 'run', a: [...S.setA], b: [...S.setB], tol: tolMm / FT_MM});
};

function setClashes(list) {
    const cats = S.model.meta.cats, els = S.model.els;
    for (const c of list) {
        c.pair = [cats[els[c.a].cat].name, cats[els[c.b].cat].name].sort().join(' × ');
        c.key  = [els[c.a], els[c.b]].map(e => e.link.id + ':' + e.id).sort().join('|');      // same pair in the next test = same key
    }
    S.clashes = list;
    S.hide.clear();
    S.types.clear();
    S.sel     = -1;
    listTypes();
    applyFilter();
}

/* Types popup: every type in the clashes, most clashes first. Built once per test, so the search box keeps its text */
function listTypes() {
    const els = S.model.els, byType = new Map();
    for (const c of S.clashes) for (const t of new Set([els[c.a].name, els[c.b].name])) byType.set(t, (byType.get(t) || 0) + 1);
    $('type-find').value = '';
    $('types-list').innerHTML = [...byType].sort((x, y) => y[1] - x[1]).map(([t, n]) =>
        `<label class="check"><input type="checkbox" value="${esc(t)}"><i></i><span class="name" title="${esc(t)}">${esc(t || '(no type name)')}</span><span class="n">${n}</span></label>`).join('');
}

const ICO  = {                                  // Lucide paths: flag, circle-check, ban
    mark   : '<path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zM4 22v-7"/>',
    solved : '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    ignored: '<circle cx="12" cy="12" r="10"/><path d="m4.9 4.9 14.2 14.2"/>',
};
const ACTS = [['mark', 'Mark'], ['solved', 'Solved'], ['ignored', 'Ignore']];
const BINS   = ['solved', 'ignored'];
const status = c => S.status.get(c.key) || {};

/* One clash row: number + pair, the two elements (click = pick one), MARK / SOLVED / IGNORE icons. Same row in the list and in the bins.
   Solved / ignored, not archived yet: the row stays in place, green / gray */
function clashRow(i, num = '') {                // num = text before the number: '# CLASH ' on the viewer card
    const c = S.clashes[i], els = S.model.els, cats = S.model.meta.cats, a = els[c.a], b = els[c.b], s = status(c);
    const act = ([k, tip], n) => `<button class="act${(k === 'mark' ? s.mark : s.bin === k) ? ' set' : ''}" data-act="${k}" title="${tip}${num ? ` [${n + 1}]` : ''}">` +
                                 `<svg viewBox="0 0 24 24">${ICO[k]}</svg>${num ? `<b class="key">${n + 1}</b>` : ''}</button>`;     // viewer card: keys 1 2 3
    return `<div class="clash${s.mark ? ' marked' : ''}${s.bin && !s.filed ? ' ' + s.bin : ''}" data-i="${i}"><div class="txt">` +
           `<div class="pair"><span class="num">${num}${String(i + 1).padStart(3, '0')}</span>${esc((cats[a.cat].name + ' × ' + cats[b.cat].name).toUpperCase())}` +
           (c.kind ? `<span class="tag" title="One element inside the other">FULLY INSIDE</span>` : '') + `</div>` +
           `<div class="nm" data-el="a" title="${PICK_TIP}"><i class="sw a"></i>${esc(a.name)}</div>` +
           `<div class="nm" data-el="b" title="${PICK_TIP}"><i class="sw b"></i>${esc(b.name)}</div></div>` +
           `<div class="acts">${ACTS.map(act).join('')}</div></div>`;
}

function setStatus(i, act) {                    // icon click: the row stays where it is. In a bin: back to the list
    const c = S.clashes[i], s = status(c);
    if (act === 'mark') s.mark = !s.mark;
    else { s.bin = s.bin === act ? null : act; s.filed = false; }
    S.status.set(c.key, s);
    applyFilter();
}

function applyFilter() {                        // S.shown = the list (markers, arrows). Archived solved + ignored = the bins
    const lists = {open: [], solved: [], ignored: []};
    const els = S.model.els, typeOk = c => !S.types.size || S.types.has(els[c.a].name) || S.types.has(els[c.b].name);
    S.clashes.forEach((c, i) => { const s = status(c); if (!S.hide.has(c.pair) && typeOk(c)) lists[s.filed && s.bin || 'open'].push(i); });
    S.shown = lists.open;
    if (S.sel >= 0 && !Object.values(lists).some(l => l.includes(S.sel))) S.sel = -1;

    // filter popup: one tick per pair (A × B categories), all ticked = all listed
    const byPair = new Map();
    for (const c of S.clashes) byPair.set(c.pair, (byPair.get(c.pair) || 0) + 1);
    $('filters').innerHTML = `<div class="pop-head"><span>CLASH PAIRS</span><button id="pairs-all" class="btn small quiet" title="All on / off">ALL</button></div>` +
        [...byPair].sort((x, y) => y[1] - x[1]).map(([name, n]) => `<label class="check"><input type="checkbox" value="${esc(name)}"${S.hide.has(name) ? '' : ' checked'}><i></i>` +
        `<span class="name">${esc(name.toUpperCase())}</span><span class="n">${n}</span></label>`).join('');
    $('btn-filter').classList.toggle('set', S.hide.size > 0);
    $('btn-types').classList.toggle('set', S.types.size > 0);

    const rows = S.shown.slice(0, MAX_ROWS).map(i => clashRow(i));
    if (S.shown.length > MAX_ROWS) rows.push(`<div class="more">+ ${S.shown.length - MAX_ROWS} more. Use the filter to see them.</div>`);
    $('clash-list').innerHTML = rows.join('') || `<div class="empty">${!S.tested ? 'Pick sets A and B, then run the test.' :
        lists.solved.length + lists.ignored.length ? 'Nothing left. Archived clashes are below.' : 'No clashes. Clean model, or try a smaller tolerance.'}</div>`;

    // SOLVED + IGNORED (archived): collapsed at the bottom of the table. Click the head = open, same icons inside to move a clash back
    $('bins').innerHTML = BINS.filter(k => lists[k].length).map(k => `<div class="bin${S.open[k] ? ' open' : ''}">` +
        `<button class="bin-head" data-bin="${k}"><svg viewBox="0 0 24 24"><path d="m9 18 6-6-6-6"/></svg>${k.toUpperCase()}<b>${lists[k].length}</b></button>` +
        (S.open[k] ? `<div class="bin-list">${lists[k].slice(0, MAX_ROWS).map(i => clashRow(i)).join('')}</div>` : '') + `</div>`).join('');

    const active = S.shown.filter(i => !status(S.clashes[i]).bin);
    $('count').textContent = active.length.toLocaleString();
    $('btn-archive').disabled = active.length === S.shown.length;     // nothing solved / ignored in the list
    select(S.sel, false);
}

$('btn-filter').onclick = () => { $('filters').hidden = !$('filters').hidden; $('types').hidden = true; };
$('btn-types').onclick  = () => { $('types').hidden = !$('types').hidden; $('filters').hidden = true; if (!$('types').hidden) $('type-find').focus(); };
$('types-list').addEventListener('change', e => {
    e.target.checked ? S.types.add(e.target.value) : S.types.delete(e.target.value);
    applyFilter();
});
$('types-clear').onclick = () => {
    S.types.clear();
    for (const box of $('types-list').querySelectorAll('input')) box.checked = false;
    applyFilter();
};
$('type-find').oninput = e => {                 // search: hide the rows that do not match, ticks stay
    const q = e.target.value.trim().toLowerCase();
    for (const row of $('types-list').children) row.hidden = !!q && !row.textContent.toLowerCase().includes(q);
};
$('btn-archive').onclick = async e => {       // ARCHIVE: solved + ignored rows of the list go to their bins
    e.currentTarget.disabled = true;            // no 2nd click while the rows fly
    const rows = [...$('clash-list').querySelectorAll('.clash.solved, .clash.ignored')];
    const kinds = new Set(rows.map(r => r.classList.contains('solved') ? 'solved' : 'ignored'));
    const down  = $('bins').getBoundingClientRect().top;        // rows drop toward the bins, fading out on the way
    await Promise.all(rows.map((r, k) => r.animate(
        [{transform: 'none', opacity: 1}, {transform: `translateY(${Math.max(48, down - r.getBoundingClientRect().top)}px)`, opacity: 0}],
        {duration: 380, delay: Math.min(k, 8) * 35, easing: 'ease-in', fill: 'forwards'}).finished));

    for (const s of S.status.values()) if (s.bin) s.filed = true;
    if (S.sel >= 0 && status(S.clashes[S.sel]).bin) S.sel = -1;
    applyFilter();
    for (const k of kinds) {                    // the bins that got rows: head flashes, count pops
        const head = $('bins').querySelector(`.bin-head[data-bin="${k}"]`);
        if (!head) continue;
        head.animate([{backgroundColor: '#474747'}, {backgroundColor: getComputedStyle(head).backgroundColor}], {duration: 900, easing: 'ease-out'});
        head.querySelector('b').animate([{transform: 'scale(1.6)', color: '#F4F4F4'}, {transform: 'scale(1)'}], {duration: 500, easing: 'ease-out'});
    }
};
document.addEventListener('pointerdown', e => {                     // filter popups: a click outside closes them
    if (!$('filters').hidden && !e.target.closest('#filters, #btn-filter')) $('filters').hidden = true;
    if (!$('types').hidden && !e.target.closest('#types, #btn-types')) $('types').hidden = true;
});
$('filters').addEventListener('change', e => {
    e.target.checked ? S.hide.delete(e.target.value) : S.hide.add(e.target.value);
    applyFilter();
});
$('filters').addEventListener('click', e => {
    if (e.target.id !== 'pairs-all') return;
    const pairs = [...new Set(S.clashes.map(c => c.pair))];
    S.hide = new Set(S.hide.size ? [] : pairs);
    applyFilter();
});
function onClashClick(e) {                      // same row in the list, the bins and the viewer card: one handler
    const head = e.target.closest('.bin-head');
    if (head) { S.open[head.dataset.bin] = !S.open[head.dataset.bin]; return applyFilter(); }
    const row = e.target.closest('.clash'), nm = e.target.closest('.nm'), act = e.target.closest('.act');
    if (!row) return;
    const i    = Number(row.dataset.i);
    if (act) return setStatus(i, act.dataset.act);
    const pick = nm && !(i === S.sel && S.pick === nm.dataset.el) ? nm.dataset.el : null;      // element line: only that one. Again, or the rest of the row: both
    select(i, !nm || i !== S.sel, pick);                                                        // picking in the selected clash keeps the camera
    if (nm) post({type: 'select', ...pairMsg()});                                               // element line: Revit selects the same
}
$('clash-table').addEventListener('click', onClashClick);
$('hud-clash').addEventListener('click', e => {
    if (cardMoved) return;                                  // end of a drag, not a click
    const nav = e.target.closest('[data-step]');           // card arrows = ▲ ▼ of the footer
    nav ? step(Number(nav.dataset.step)) : onClashClick(e);
});

/* clash card: drag it anywhere, let go = back on the top row (CSS top), the left / right spot stays.
   #lazy: the spot is not re-clamped when the window gets narrower. Upgrade: clamp on resize */
let cardMoved = false;
$('hud-clash').addEventListener('pointerdown', e => {
    const card = $('hud-clash'), view = $('view');
    if (e.button !== 0 || e.target.closest('button, .nm, .act')) return;
    const dx = e.clientX - card.offsetLeft, dy = e.clientY - card.offsetTop, x0 = e.clientX, y0 = e.clientY;
    cardMoved = false;
    card.setPointerCapture(e.pointerId);
    const clamp = (v, max, lo = 14) => Math.min(Math.max(v, lo), max - 14);
    const move = ev => {
        if (!cardMoved && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 4) return;   // a click wobbles a few px
        cardMoved = true;
        card.classList.add('drag');
        const [pl, pr] = panelW();
        card.style.left = clamp(ev.clientX - dx, view.clientWidth - pr - card.offsetWidth, pl + 28) + 'px';   // 28 = clear of the fold tab (app.css)
        card.style.top  = clamp(ev.clientY - dy, view.clientHeight - card.offsetHeight) + 'px';
    };
    const up = () => {
        card.classList.remove('drag');
        card.style.top = '';                                    // transition back to the top row
        card.removeEventListener('pointermove', move);
        card.removeEventListener('lostpointercapture', up);
        setTimeout(() => { cardMoved = false; });               // after the click this drag fires
    };
    card.addEventListener('pointermove', move);
    card.addEventListener('lostpointercapture', up);
});


// ╔═╗╔═╗╦  ╔═╗╔═╗╔╦╗
// ╚═╗║╣ ║  ║╣ ║   ║
// ╚═╝╚═╝╩═╝╚═╝╚═╝ ╩   one clash: highlight, fly, card, Revit
//░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░
function select(i, fly = true, pick = i === S.sel ? S.pick : null) {       // same clash again (a redraw) keeps the picked element
    if (i !== S.sel) S.cut = null;              // a new clash: default section box again
    if (i !== S.sel && S.clashes[i]) S.xray = true;     // a new clash: X-RAY on, so it is never behind a wall. X turns it off again
    if (leaving) { cancelAnimationFrame(leaving); leaving = 0; markSel.material.opacity = 1; }   // Esc fade cut short by a new pick
    S.sel = i;
    if (peek.goal) preview(null, true);         // the hovered circle got clicked: the real selection takes over, no hold
    const c = S.clashes[i], els = S.model.els;
    S.pick = c ? pick : null;
    controls.zoomToCursor = !c;                 // a selected clash: the wheel zooms on it (the orbit centre), not on the mouse
    clearGroup(hiGroup);
    if (c) {
        addHighlight(els[c.a], COLOR_A, 0.7,  S.pick === 'b');
        addHighlight(els[c.b], COLOR_B, 0.45, S.pick === 'a');
        if (fly) zoomIn();
    }
    setPoints(marks, S.marks && !(S.iso && c) ? S.shown.map(k => S.clashes[k].c) : []);
    marks.material.opacity = c ? 0.4 : 1;                       // a selected clash: the other circles step back
    setPoints(markSel, S.marks && c ? [c.c] : []);              // MARKERS off hides the circle of the selected clash too

    $('hud-clash').hidden = !c;                 // viewer card = the same row as in the list (same clicks), always on with a clash
    if (c) $('hud-clash').innerHTML = clashRow(i, '# CLASH ') +
        '<div class="card-nav"><button class="act" data-step="-1" title="Previous [&#8593;]">&#9650;</button><button class="act" data-step="1" title="Next [&#8595;]">&#9660;</button></div>';
    for (const on of $('clash-table').querySelectorAll('.on')) on.classList.remove('on');
    const row = $('clash-table').querySelector(`.clash[data-i="${i}"]`);
    if (row) row.scrollIntoView({block: 'nearest'});
    for (const r of [row, c && $('hud-clash').firstElementChild]) if (r) {
        r.classList.add('on');
        if (S.pick) r.querySelector(`.nm[data-el="${S.pick}"]`).classList.add('on');
    }

    $('btn-show').disabled = !c;
    syncZoom();
    $('btn-prev').disabled = $('btn-next').disabled = !S.shown.length;
    applyFocus();
    applyGhost();
}

/* Esc: the pair + its circle fade out, then nothing is selected (box, isolate, card go with it) */
const LEAVE_MS = 260;
let leaving = 0;
function leave() {
    if (!S.clashes[S.sel] || leaving) return;
    const mats = [...hiGroup.children.map(o => o.material), markSel.material], from = mats.map(m => m.opacity), t0 = performance.now();
    const fade = now => {
        const t = Math.min(1, (now - t0) / LEAVE_MS);
        mats.forEach((m, k) => { m.opacity = from[k] * (1 - ease(t)); });
        draw();
        if (t < 1) leaving = requestAnimationFrame(fade);
        else select(-1);                        // select resets leaving + the circle opacity
    };
    leaving = requestAnimationFrame(fade);
}

function step(by) {                             // next / previous clash in the filtered list. Zoom state stays:
    if (!S.shown.length) return;                // close = zoom on the next one, far = glide over at the same distance (Z zooms in)
    const at = S.shown.indexOf(S.sel), i = S.shown[at < 0 ? 0 : Math.min(Math.max(at + by, 0), S.shown.length - 1)];
    const dist = camera.position.distanceTo(controls.target), close = dist < zoomDist(S.clashes[i]) * 1.5;
    select(i, close);
    if (!close) flyTo(new THREE.Vector3().fromArray(S.clashes[i].c), dist);
}

function pairMsg() {                            // the selected clash for Revit: [id, link id] per element (link id 0 = open model) + the picked one
    const c = S.clashes[S.sel], els = S.model.els, ref = e => [e.id, e.link.id];
    return {a: ref(els[c.a]), b: ref(els[c.b]), pick: S.pick};
}

function showInRevit() {
    const c = S.clashes[S.sel];
    if (!c) return;
    const o = S.model.meta.origin, box = S.box && S.cut ? S.cut : {mn: c.mn.map(v => v - PAD_BOX), mx: c.mx.map(v => v + PAD_BOX)};   // SECTION BOX on = its edges as dragged
    post({type: 'show', test: S.run, ...pairMsg(), isolate: $('chk-isolate').checked, color: $('chk-color').checked,
          min: box.mn.map((v, k) => v + o[k]), max: box.mx.map((v, k) => v + o[k])});
    toast('Sent to Revit.');
}

$('btn-prev').onclick  = () => step(-1);
$('btn-next').onclick  = () => step(1);
$('btn-show').onclick  = showInRevit;
$('btn-zoom').onclick  = zoomToggle;
$('btn-xray').onclick  = () => { S.xrayOwn = true; S.xray = !S.xray; applyGhost(); };
$('btn-default').onclick = () => {              // RESET: whole model, X-RAY + MARKERS on, ISOLATE / BOX off. The selected clash stays
    if (!S.model) return;
    S.xrayOwn = S.xray = S.marks = true;
    S.iso = S.box = false;
    S.cut = null;
    for (const [id, on] of [['btn-marks', true], ['btn-iso', false], ['btn-box', false]]) $(id).classList.toggle('on', on);
    select(S.sel, false);                       // redraws circles, card, focus, x-ray
    zoomOut();
};
$('btn-marks').onclick = e => { S.marks = e.currentTarget.classList.toggle('on'); if (S.model) select(S.sel, false); };
$('btn-iso').onclick   = e => { S.iso   = e.currentTarget.classList.toggle('on'); if (S.model) select(S.sel, false); };
$('btn-box').onclick   = e => { S.box   = e.currentTarget.classList.toggle('on'); if (S.model) select(S.sel, false); };
$('btn-clear').onclick = e => {                 // CLEAR: no clashes, no list, whole model in view. 1st click = CLEAR ALL?, 2nd = do it
    const btn = e.currentTarget;
    if (!btn.classList.contains('ask')) return btn.classList.add('ask');
    btn.classList.remove('ask');
    S.tested = false;
    S.status.clear();
    S.open = {};
    setClashes([]);
    $('inspect').hidden = true;
    zoomOut();
};

// left panel: fold to a rail. Inspector: drag its left border
$('btn-side').onclick = () => $('side').classList.toggle('closed');
$('btn-fold').onclick = () => $('inspect').classList.toggle('closed');
$('grip').onpointerdown = e => {
    e.preventDefault();                                                         // no text selection while dragging
    e.target.setPointerCapture(e.pointerId);
    e.target.onpointermove = ev => {
        $('inspect').style.width = Math.min(Math.max(window.innerWidth - 8 - ev.clientX, 340),window.innerWidth * 0.6) + 'px';   // 8 = panel margin
    };
};
$('grip').onpointerup = e => { e.target.onpointermove = null; };

// letter keys = a click on that button. Viewer letters are shown in the button corner (index.html)
const KEYS = {r: 'btn-default', z: 'btn-zoom', x: 'btn-xray', c: 'btn-iso', b: 'btn-box', m: 'btn-marks', q: 'btn-side', e: 'btn-fold', i: 'chk-isolate', o: 'chk-color', a: 'btn-archive'};   // Z X C B M: one row on the keyboard. R = reset viewer, Q / E = left / right panel, I / O = isolate / colour in Revit, A = archive
document.addEventListener('keydown', e => {
    if (!S.model || !$('setup').hidden || !$('busy').hidden) return;
    if (e.target.matches('#tol, #cat-find, #type-find')) return;                 // typing the tolerance, a category or a type name
    const key = !e.ctrlKey && !e.altKey && KEYS[e.key.toLowerCase()];
    if      (e.key === 'ArrowDown') step(1);
    else if (e.key === 'ArrowUp')   step(-1);
    else if (e.key === 'Enter')     showInRevit();       // always SHOW, same as the button. Not the last clicked button (▼, isolate, MARK...)
    else if (e.key === 'Escape')    leave();
    else if (key)                   $(key).click();
    else if (['1', '2', '3'].includes(e.key) && S.clashes[S.sel]) setStatus(S.sel, ACTS[e.key - 1][0]);   // MARK / SOLVED / IGNORE of the selected clash (card keys)
    else return;
    e.preventDefault();
});


// ╔═╗╔═╗╔═╗╔╦╗╔╗ ╔═╗╔═╗╦╔═
// ╠╣ ║╣ ║╣  ║║╠╩╗╠═╣║  ╠╩╗
// ╚  ╚═╝╚═╝═╩╝╚═╝╩ ╩╚═╝╩ ╩   busy overlay + toast
//░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░
function busy(text, onCancel) {                 // text null = hide. onCancel = show a CANCEL button
    $('busy').hidden = !text;
    if (!text) return;
    $('busy-text').textContent = text;
    $('busy-bar').style.width  = '';
    $('busy-bar').parentNode.classList.add('wait');
    $('btn-cancel').hidden  = !onCancel;
    $('btn-cancel').onclick = onCancel || null;
}

function busyProgress(part) {
    $('busy-bar').parentNode.classList.remove('wait');
    $('busy-bar').style.width = (part * 100).toFixed(1) + '%';
}

let toastTimer = 0;
function toast(text, isError) {
    $('toast').textContent = text;
    $('toast').classList.toggle('err', !!isError);
    $('toast').hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $('toast').hidden = true; }, isError ? 8000 : 4000);
}

post({type: 'ready'});
