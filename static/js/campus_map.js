/* Interactive 3D campus map (Three.js) + 2D plan (SVG) + optional street map (Leaflet).
   All data comes from /campus/api/*. Positions are on a schematic plan, never invented GPS. */
(function () {
  "use strict";
  var root = document.getElementById("cm");
  if (!root) return;
  var $ = function (id) { return document.getElementById(id); };
  var FLOOR_H = 3.4;
  var state = { data: null, building: null, room: null, route: [], view: "3d" };
  var three = null;

  function esc(s) { var d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
  function getJSON(url) { return fetch(url, { credentials: "same-origin" }).then(function (r) { return r.json(); }); }
  function atParam() { return "at=" + encodeURIComponent($("cm-at").value || root.dataset.now); }
  function bById(id) { return state.data.buildings.filter(function (b) { return b.id === id; })[0]; }
  function rById(id) { return state.data.rooms.filter(function (r) { return r.id === id; })[0]; }
  function icons() { if (window.lucide && window.lucide.createIcons) window.lucide.createIcons(); }

  /* ------------------------------------------------------------ data */
  function load(keepSelection) {
    return getJSON(root.dataset.api + "?" + atParam()).then(function (d) {
      state.data = d;
      if (!state.decor) state.decor = buildDecor();
      if (!keepSelection) { state.building = null; state.room = null; }
      $("cm-status").textContent = (d.has_timetable ? "" : "No timetable published yet. ") + "Showing " + d.at.replace("T", " ") +
        " - " + d.rooms.filter(function (r) { return r.state === "busy"; }).length + " room(s) in session.";
      if (!three) buildScene(); else refreshScene();
      renderPlan(); renderList(); renderInfo(); renderGeoButton();
      icons();
    });
  }

  /* ------------------------------------------------------------ shared geometry helpers */
  function mulberry(a) { return function () { a |= 0; a = a + 0x6D2B79F5 | 0; var t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
  function roadPoints(list) { // [[x,z],...] with a right-angle elbow between consecutive buildings
    var pts = [[list[0].x, list[0].z]];
    for (var i = 1; i < list.length; i++) { var p = list[i - 1], q = list[i]; pts.push([q.x, p.z]); pts.push([q.x, q.z]); }
    var out = [pts[0]];
    for (var j = 1; j < pts.length; j++) if (Math.hypot(pts[j][0] - out[out.length - 1][0], pts[j][1] - out[out.length - 1][1]) > 0.05) out.push(pts[j]);
    return out;
  }
  function offsetPolyline(pts, off) { // shift a right-angled polyline sideways (for sidewalks / lanes)
    var n = pts.length, dirs = [];
    for (var i = 0; i < n - 1; i++) { var dx = pts[i + 1][0] - pts[i][0], dz = pts[i + 1][1] - pts[i][1], l = Math.hypot(dx, dz) || 1; dirs.push([dx / l, dz / l]); }
    return pts.map(function (p, i) {
      var a = dirs[i - 1], b = dirs[i], px = 0, pz = 0;
      function perp(d) { return [-d[1], d[0]]; }
      if (a && b) { if (a[0] * b[0] + a[1] * b[1] > 0.99) { var q = perp(a); px = q[0]; pz = q[1]; } else { var q1 = perp(a), q2 = perp(b); px = q1[0] + q2[0]; pz = q1[1] + q2[1]; } }
      else { var q3 = perp(a || b); px = q3[0]; pz = q3[1]; }
      return [p[0] + px * off, p[1] + pz * off];
    });
  }
  function pathLen(pts) { var t = 0; for (var i = 1; i < pts.length; i++) t += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]); return t; }
  function segHitsBuilding(x, z, pad) { return state.data.buildings.some(function (b) { return Math.abs(x - b.x) < b.w / 2 + pad && Math.abs(z - b.z) < b.d / 2 + pad; }); }
  function onRoad(x, z, pad) {
    return state.data.paths.some(function (p) {
      var a = bById(p[0]), b = bById(p[1]); if (!a || !b) return false;
      return (Math.abs(z - a.z) < pad && x >= Math.min(a.x, b.x) - pad && x <= Math.max(a.x, b.x) + pad) || (Math.abs(x - b.x) < pad && z >= Math.min(a.z, b.z) - pad && z <= Math.max(a.z, b.z) + pad);
    });
  }

  /* decorations shared by the 3D scene and the 2D map: trees, lamps, parked cars, plaza */
  function buildDecor() {
    var d = state.data, rnd = mulberry(7), trees = [], lamps = [], cars = [], seen = {};
    var plaza = { x: -16, z: -12, r: 8 }, lot = { x: 2, z: 53, w: 16, d: 9 };
    for (var n = 0, tries = 0; n < 90 && tries < 1500; tries++) {
      var x = (rnd() - 0.5) * 190, z = (rnd() - 0.5) * 150 + 10;
      if (segHitsBuilding(x, z, 4) || onRoad(x, z, 4.2)) continue;
      if (Math.hypot(x - plaza.x, z - plaza.z) < plaza.r + 2) continue;
      if (d.buildings.some(function (b) { return b.kind !== "gate" && Math.abs(x - (b.x + 2)) < b.w / 2 + 3 && z > b.z + b.d / 2 && z < b.z + b.d / 2 + 11; })) continue;
      if (Math.abs(x - lot.x) < lot.w / 2 + 3 && Math.abs(z - lot.z) < lot.d / 2 + 3) continue;
      trees.push({ x: x, z: z, s: 0.8 + rnd() * 0.7, kind: rnd() > 0.78 ? "pine" : "oak", tint: Math.floor(rnd() * 3) }); n++;
    }
    d.paths.forEach(function (p) {
      var a = bById(p[0]), b = bById(p[1]); if (!a || !b) return;
      var pts = roadPoints([a, b]);
      for (var i = 1; i < pts.length; i++) {
        var ax = pts[i - 1][0], az = pts[i - 1][1], bx = pts[i][0], bz = pts[i][1], len = Math.hypot(bx - ax, bz - az), dx = (bx - ax) / len, dz = (bz - az) / len;
        for (var t = 8; t < len - 4; t += 16) {
          var lx = ax + dx * t + (-dz) * 3.1, lz = az + dz * t + dx * 3.1, key = Math.round(lx) + "," + Math.round(lz);
          if (seen[key] || segHitsBuilding(lx, lz, 1)) continue; seen[key] = 1; lamps.push({ x: lx, z: lz, rot: Math.atan2(-dx, -dz) });
        }
      }
    });
    var colors = [0xc0392b, 0x2c3e50, 0xecf0f1, 0x27ae60, 0xf1c40f, 0x7f8c8d, 0x2980b9, 0x8e44ad];
    for (var c = 0; c < 8; c++) { if (rnd() > 0.82) continue; cars.push({ x: lot.x - lot.w / 2 + 2 + (c % 4) * 3.8 + 0.4, z: lot.z + (c < 4 ? -1.9 : 1.9), rot: c < 4 ? 0 : Math.PI, color: colors[Math.floor(rnd() * colors.length)] }); }
    return { trees: trees, lamps: lamps, cars: cars, plaza: plaza, lot: lot };
  }

  /* ------------------------------------------------------------ 3D scene */
  function buildScene() {
    var canvas = $("cm-canvas"), renderer;
    try { renderer = new THREE.WebGLRenderer({ canvas: canvas, antialias: true, alpha: false }); }
    catch (e) { $("cm-fallback").style.display = "grid"; setView("plan"); return; }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    var scene = new THREE.Scene();
    var sky = document.createElement("canvas"); sky.width = 4; sky.height = 256; var sg = sky.getContext("2d"), grd = sg.createLinearGradient(0, 0, 0, 256);
    grd.addColorStop(0, "#5c9be0"); grd.addColorStop(0.55, "#a9d0f2"); grd.addColorStop(1, "#e6f1fb"); sg.fillStyle = grd; sg.fillRect(0, 0, 4, 256);
    scene.background = new THREE.CanvasTexture(sky);
    scene.fog = new THREE.Fog(0xd6e8f7, 280, 560);
    var camera = new THREE.PerspectiveCamera(45, 1, 0.5, 900);
    camera.position.set(0, 112, 124);
    var controls = new THREE.OrbitControls(camera, canvas);
    controls.enableDamping = true; controls.dampingFactor = 0.08; controls.maxPolarAngle = Math.PI * 0.47;
    controls.minDistance = 14; controls.maxDistance = 240; controls.target.set(0, 0, 8); controls.autoRotateSpeed = 0.7;

    scene.add(new THREE.HemisphereLight(0xeaf2ff, 0x6a8157, 0.62));
    var sun = new THREE.DirectionalLight(0xfff1d6, 0.8);
    sun.position.set(-80, 120, 70); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048); sun.shadow.bias = -0.0004;
    var sc = sun.shadow.camera; sc.left = -120; sc.right = 120; sc.top = 110; sc.bottom = -110; sc.near = 10; sc.far = 360;
    scene.add(sun);

    three = { renderer: renderer, scene: scene, camera: camera, controls: controls, buildings: {}, pickables: [], texCache: {},
              roads: new THREE.Group(), routeGroup: new THREE.Group(), world: new THREE.Group(), agents: [], people: new THREE.Group(),
              classGroup: new THREE.Group(), roomSprites: new THREE.Group(), fly: null, beacon: null, floorGlow: null, clock: new THREE.Clock(), peopleHit: [] };
    scene.add(three.world, three.roads, three.routeGroup, three.roomSprites, three.people, three.classGroup);
    buildWorld();
    sizeRenderer();
    window.addEventListener("resize", sizeRenderer);
    bindPointer(canvas);
    animate();
  }
  function sizeRenderer() {
    if (!three) return;
    var st = $("cm-stage"), w = st.clientWidth, h = st.clientHeight;
    three.renderer.setSize(w, h, false); three.camera.aspect = w / h; three.camera.updateProjectionMatrix();
  }
  function lam(c, extra) { var m = new THREE.MeshLambertMaterial(Object.assign({ color: c }, extra || {})); return m; }
  function box(w, h, d, mat, x, y, z, parent, shadow) { var m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat); m.position.set(x, y, z); if (shadow) { m.castShadow = true; m.receiveShadow = true; } if (parent) parent.add(m); return m; }
  function cyl(rt, rb, h, seg, mat, x, y, z, parent) { var m = new THREE.Mesh(new THREE.CylinderGeometry(rt, rb, h, seg), mat); m.position.set(x, y, z); if (parent) parent.add(m); return m; }
  function roundRect(g, x, y, w, h, r) { g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r); g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath(); }

  function grassTexture() {
    var c = document.createElement("canvas"); c.width = c.height = 256; var g = c.getContext("2d"), rnd = mulberry(3);
    g.fillStyle = "#4a8a45"; g.fillRect(0, 0, 256, 256);
    for (var i = 0; i < 2600; i++) { g.fillStyle = ["#3f7a3c", "#549a50", "#4a8a45", "#5aa457"][Math.floor(rnd() * 4)]; g.fillRect(rnd() * 256, rnd() * 256, 2 + rnd() * 3, 2 + rnd() * 3); }
    var t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(70, 60); t.anisotropy = 4; return t;
  }
  function wallColor(hex) { return new THREE.Color(hex).lerp(new THREE.Color(0xf2ece0), 0.32); }
  function facadeTexture(hex, repeatX, ground) {
    var key = hex + "|" + repeatX + "|" + (ground ? 1 : 0);
    if (three.texCache[key]) return three.texCache[key];
    var c = document.createElement("canvas"); c.width = 256; c.height = 128; var g = c.getContext("2d");
    var wall = wallColor(hex), shade = wall.clone().multiplyScalar(0.88);
    g.fillStyle = "#" + wall.getHexString(); g.fillRect(0, 0, 256, 128);
    g.fillStyle = "rgba(0,0,0,.06)"; for (var x = 0; x < 256; x += 32) g.fillRect(x, 0, 2, 128);
    g.fillStyle = "#" + shade.getHexString(); g.fillRect(0, 118, 256, 10); g.fillRect(0, 0, 256, 6);
    for (var i = 0; i < 4; i++) {
      var x0 = 14 + i * 60, y0 = ground ? 26 : 20, w = 40, h = 70;
      g.fillStyle = "#2b3442"; g.fillRect(x0 - 3, y0 - 3, w + 6, h + 6);
      var gl = g.createLinearGradient(0, y0, 0, y0 + h); gl.addColorStop(0, "#b9dcf5"); gl.addColorStop(0.5, "#6ea6d4"); gl.addColorStop(1, "#3f6f9f");
      g.fillStyle = gl; g.fillRect(x0, y0, w, h);
      g.fillStyle = "rgba(255,255,255,.3)"; g.beginPath(); g.moveTo(x0, y0 + h * 0.6); g.lineTo(x0 + w * 0.7, y0); g.lineTo(x0 + w, y0); g.lineTo(x0, y0 + h * 0.95); g.fill();
      g.fillStyle = "#2b3442"; g.fillRect(x0 + w / 2 - 1.2, y0, 2.4, h); g.fillRect(x0, y0 + h * 0.42, w, 2.4);
      g.fillStyle = "#e8e4da"; g.fillRect(x0 - 5, y0 + h + 3, w + 10, 5);
    }
    var t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(Math.max(1, Math.round(repeatX / 4.2)), 1); t.anisotropy = 4;
    three.texCache[key] = t; return t;
  }
  function labelSprite(text, color, scale) {
    var c = document.createElement("canvas"); c.width = 512; c.height = 128; var g = c.getContext("2d");
    g.font = "bold 46px Figtree, Segoe UI, sans-serif"; var w = Math.min(500, g.measureText(text).width + 56);
    g.fillStyle = "rgba(10,16,34,.86)"; roundRect(g, (512 - w) / 2, 24, w, 80, 40); g.fill();
    g.strokeStyle = color; g.lineWidth = 5; roundRect(g, (512 - w) / 2, 24, w, 80, 40); g.stroke();
    g.fillStyle = "#fff"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(text, 256, 66);
    var s = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthTest: false })); s.scale.set(scale || 15, (scale || 15) / 4, 1); s.renderOrder = 10; return s;
  }

  /* ---------- people: low-poly humans (head, hair, torso, arms, legs) that really walk ---------- */
  var SKINS = [0xffdcc2, 0xf0c29b, 0xd9a273, 0xa8744a, 0x7b4e2e], HAIRS = [0x1b1620, 0x3a2416, 0x6b4423, 0xa0522d, 0xd8b45a, 0x2a2a35];
  var STU_SHIRT = [0xe74c3c, 0x3498db, 0x2ecc71, 0xf39c12, 0x9b59b6, 0x1abc9c, 0xec7ba5, 0xf4f1e8], STU_PANTS = [0x2c3e50, 0x34495e, 0x4a5568, 0x6b4f3a, 0x1f2a44];
  function makePerson(role, female, rnd) {
    var g = new THREE.Group(), skin = SKINS[Math.floor(rnd() * SKINS.length)], hair = HAIRS[Math.floor(rnd() * HAIRS.length)];
    var teacher = role === "teacher";
    var shirt = teacher ? [0x23304d, 0x3b3b4f, 0x5b3a29, 0x1d4a46, 0x6a2b3f][Math.floor(rnd() * 5)] : STU_SHIRT[Math.floor(rnd() * STU_SHIRT.length)];
    var pants = teacher ? 0x232733 : STU_PANTS[Math.floor(rnd() * STU_PANTS.length)];
    var skinM = lam(skin), shirtM = lam(shirt), pantsM = lam(pants), hairM = lam(hair), shoeM = lam(0x1a1a1f);
    function limb(r, len, mat, x, y, pivot) { var p = new THREE.Group(); p.position.set(x, y, 0); var m = cyl(r, r * 0.9, len, 8, mat, 0, -len / 2, 0, p); m.castShadow = true; g.add(p); return p; }
    var legL = limb(0.13, 0.95, pantsM, -0.14, 0.97), legR = limb(0.13, 0.95, pantsM, 0.14, 0.97);
    box(0.24, 0.12, 0.36, shoeM, 0, -0.98, 0.07, legL); box(0.24, 0.12, 0.36, shoeM, 0, -0.98, 0.07, legR);
    var hips = female && !teacher ? cyl(0.22, 0.34, 0.5, 10, lam(pants), 0, 1.05, 0, g) : null;
    var torso = cyl(0.27, 0.22, 0.78, 10, shirtM, 0, 1.38, 0, g); torso.castShadow = true;
    if (teacher) { cyl(0.285, 0.235, 0.5, 10, lam(shirt), 0, 1.5, 0, g); box(0.1, 0.4, 0.04, lam(0xc0392b), 0, 1.5, 0.26, g); box(0.1, 0.3, 0.02, lam(0xf5f5f5), 0, 1.58, 0.255, g); }
    var armL = limb(0.085, 0.72, teacher ? shirtM : shirtM, -0.36, 1.68), armR = limb(0.085, 0.72, teacher ? shirtM : shirtM, 0.36, 1.68);
    var handL = new THREE.Mesh(new THREE.SphereGeometry(0.095, 8, 8), skinM); handL.position.y = -0.74; armL.add(handL);
    var handR = handL.clone(); armR.add(handR);
    cyl(0.07, 0.08, 0.14, 8, skinM, 0, 1.8, 0, g);
    var head = new THREE.Mesh(new THREE.SphereGeometry(0.23, 16, 14), skinM); head.position.y = 2.0; head.castShadow = true; g.add(head);
    var cap = new THREE.Mesh(new THREE.SphereGeometry(0.245, 16, 12, 0, Math.PI * 2, 0, Math.PI * 0.52), hairM); cap.position.set(0, 2.02, -0.015); g.add(cap);
    if (female) { box(0.44, 0.62, 0.16, hairM, 0, 1.78, -0.17, g); } else if (rnd() > 0.5) { box(0.4, 0.1, 0.1, hairM, 0, 2.1, 0.17, g); }
    box(0.05, 0.05, 0.03, lam(0x222222), -0.08, 2.0, 0.22, g); box(0.05, 0.05, 0.03, lam(0x222222), 0.08, 2.0, 0.22, g);
    if (teacher) { // glasses + lanyard + book/briefcase
      var gm = new THREE.MeshBasicMaterial({ color: 0x222222 }); box(0.15, 0.04, 0.02, gm, -0.09, 2.02, 0.23, g); box(0.15, 0.04, 0.02, gm, 0.09, 2.02, 0.23, g);
      box(0.05, 0.5, 0.03, lam(0xf5c542), 0, 1.5, 0.28, g);
      var br = box(0.1, 0.34, 0.46, lam(0x5a3a24), 0, -0.9, 0.05, armR); br.castShadow = true;
    } else { // student backpack
      var bp = box(0.46, 0.56, 0.22, lam([0xe67e22, 0x2980b9, 0x16a085, 0xc0392b, 0x8e44ad][Math.floor(rnd() * 5)]), 0, 1.38, -0.3, g); bp.castShadow = true;
      box(0.06, 0.45, 0.04, lam(0x222222), -0.17, 1.45, 0.24, g); box(0.06, 0.45, 0.04, lam(0x222222), 0.17, 1.45, 0.24, g);
    }
    var sc = (0.9 + rnd() * 0.2) * (teacher ? 1.04 : (female ? 0.96 : 1.0)); g.scale.setScalar(sc * 1.05);
    g.userData = { role: role, legL: legL, legR: legR, armL: armL, armR: armR, phase: rnd() * 6.28 };
    return g;
  }
  function poseWalk(g, time, moving) {
    var u = g.userData, s = moving ? Math.sin(time * 6 + u.phase) : 0;
    u.legL.rotation.x = s * 0.75; u.legR.rotation.x = -s * 0.75; u.armL.rotation.x = -s * 0.6; u.armR.rotation.x = s * 0.6;
    g.children[0].parent.position.y = moving ? Math.abs(Math.cos(time * 6 + u.phase)) * 0.04 : 0;
  }
  function makeCar(color) {
    var g = new THREE.Group(), body = lam(color), glass = lam(0x2b3d52), dark = lam(0x15151a);
    box(2.1, 0.7, 4.4, body, 0, 0.7, 0, g, true); box(1.8, 0.62, 2.3, glass, 0, 1.3, -0.1, g, true); box(1.7, 0.1, 2.0, body, 0, 1.64, -0.1, g);
    [[-1.05, 1.4], [1.05, 1.4], [-1.05, -1.4], [1.05, -1.4]].forEach(function (p) { var w = cyl(0.42, 0.42, 0.3, 14, dark, p[0], 0.42, p[1], g); w.rotation.z = Math.PI / 2; });
    box(0.5, 0.18, 0.05, new THREE.MeshBasicMaterial({ color: 0xfff1b0 }), -0.65, 0.78, 2.2, g); box(0.5, 0.18, 0.05, new THREE.MeshBasicMaterial({ color: 0xfff1b0 }), 0.65, 0.78, 2.2, g);
    return g;
  }
  function makeTree(t, rnd) {
    var g = new THREE.Group(), trunk = lam(0x6b4a2b);
    if (t.kind === "pine") {
      cyl(0.3, 0.4, 2.2, 6, trunk, 0, 1.1, 0, g);
      for (var i = 0; i < 3; i++) { var c = new THREE.Mesh(new THREE.ConeGeometry(2.1 - i * 0.55, 2.6, 9), lam([0x2e7d4f, 0x2a7048, 0x347f55][t.tint])); c.position.y = 3 + i * 1.5; c.castShadow = true; g.add(c); }
    } else {
      cyl(0.3, 0.42, 2.6, 7, trunk, 0, 1.3, 0, g);
      var mats = [lam(0x3f9a4a), lam(0x4aa955), lam(0x358a43)];
      [[0, 3.9, 0, 2.3], [1.1, 3.4, 0.5, 1.6], [-1.0, 3.5, -0.4, 1.7], [0.2, 4.7, -0.6, 1.5]].forEach(function (p, i) { var s = new THREE.Mesh(new THREE.IcosahedronGeometry(p[3], 1), mats[(i + t.tint) % 3]); s.position.set(p[0], p[1], p[2]); s.castShadow = true; g.add(s); });
    }
    g.position.set(t.x, 0, t.z); g.scale.setScalar(t.s); return g;
  }
  function makeLamp(l) {
    var g = new THREE.Group(), m = lam(0x30343f);
    cyl(0.13, 0.18, 5, 8, m, 0, 2.5, 0, g); box(0.12, 0.12, 1.3, m, 0, 5, 0.55, g);
    var head = new THREE.Mesh(new THREE.SphereGeometry(0.34, 10, 8), new THREE.MeshBasicMaterial({ color: 0xffe9a8 })); head.position.set(0, 4.85, 1.15); g.add(head);
    g.position.set(l.x, 0, l.z); g.rotation.y = l.rot; return g;
  }

  /* ---------- roads: sidewalks, asphalt, lane markings, crosswalks ---------- */
  function buildRoads() {
    var T = three, d = state.data, walk = lam(0xcfcbc0), asph = lam(0x3b3f4b), line = new THREE.MeshBasicMaterial({ color: 0xf2d472 }), zebra = new THREE.MeshBasicMaterial({ color: 0xf5f5f5 });
    var done = {};
    function seg(ax, az, bx, bz) {
      var key = [ax, az, bx, bz].map(function (v) { return v.toFixed(1); }).join("|"), key2 = [bx, bz, ax, az].map(function (v) { return v.toFixed(1); }).join("|");
      if (done[key] || done[key2]) return; done[key] = 1;
      var horiz = Math.abs(bz - az) < 0.01, len = Math.hypot(bx - ax, bz - az), cx = (ax + bx) / 2, cz = (az + bz) / 2;
      function strip(w, h, mat, y, dz) { var m = new THREE.Mesh(new THREE.BoxGeometry(horiz ? len + w : w, h, horiz ? w : len + w), mat); m.position.set(cx, y, cz); m.receiveShadow = true; T.roads.add(m); }
      strip(6.2, 0.2, walk, 0.1); strip(3.8, 0.16, asph, 0.18);
      for (var t = 1; t < len; t += 3.4) { var f = t / len, px = ax + (bx - ax) * f, pz = az + (bz - az) * f; var dm = new THREE.Mesh(new THREE.BoxGeometry(horiz ? 1.7 : 0.2, 0.03, horiz ? 0.2 : 1.7), line); dm.position.set(px, 0.275, pz); T.roads.add(dm); }
    }
    d.paths.forEach(function (p) {
      var a = bById(p[0]), b = bById(p[1]); if (!a || !b) return;
      var pts = roadPoints([a, b]);
      for (var i = 1; i < pts.length; i++) seg(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1]);
      pts.forEach(function (q) { if (!segHitsBuilding(q[0], q[1], 0)) { var j = new THREE.Mesh(new THREE.CylinderGeometry(3.4, 3.4, 0.16, 24), asph); j.position.set(q[0], 0.19, q[1]); T.roads.add(j); } });
      // zebra crossings just outside each building
      [[a, pts[0], pts[1]], [b, pts[pts.length - 1], pts[pts.length - 2]]].forEach(function (e) {
        var bd = e[0], from = e[1], toward = e[2]; if (!toward) return;
        var dx = toward[0] - from[0], dz = toward[1] - from[1], l = Math.hypot(dx, dz); if (l < 14) return; dx /= l; dz /= l;
        var off = (Math.abs(dx) > 0.5 ? bd.w / 2 : bd.d / 2) + 4.5;
        for (var s = -2; s <= 2; s++) { var zx = from[0] + dx * off + (-dz) * s * 0.75, zz = from[1] + dz * off + dx * s * 0.75; var zm = new THREE.Mesh(new THREE.BoxGeometry(Math.abs(dx) > 0.5 ? 0.45 : 0.55, 0.03, Math.abs(dx) > 0.5 ? 0.55 : 0.45), zebra); zm.position.set(zx, 0.275, zz); T.roads.add(zm); }
      });
    });
  }

  function buildBuilding(b) {
    var T = three, grp = new THREE.Group(); grp.position.set(b.x, 0, b.z); grp.userData = { bid: b.id };
    var mats = [], wall = wallColor(b.color), trim = wall.clone().lerp(new THREE.Color(0xffffff), 0.3), roofM = lam(0x59606d), darkM = lam(0x252c3a);
    function mark(m) { m.userData.bid = b.id; T.pickables.push(m); return m; }
    if (b.kind === "gate") {
      var pm = lam(b.color); [-b.w / 2 - 1, b.w / 2 + 1].forEach(function (x) { mark(box(1.8, 7.5, 1.8, pm, x, 3.75, 0, grp, true)); });
      mark(box(b.w + 5, 1.8, 2.2, pm, 0, 7.6, 0, grp, true)); mats.push(pm);
      box(b.w + 3, 0.5, 0.4, lam(0x1b2334), 0, 7.6, 1.2, grp);
      box(4.6, 0.3, 0.3, lam(0xd63031), -b.w / 2 + 3, 1.2, 4, grp); box(0.5, 1.4, 0.5, lam(0x555555), -b.w / 2 - 0.6, 0.7, 4, grp);
      mark(box(2.6, 2.8, 2.6, lam(0xe9e4d8), b.w / 2 + 4, 1.4, 3, grp, true)); box(3.2, 0.3, 3.2, darkM, b.w / 2 + 4, 2.9, 3, grp);
    } else {
      var H = b.floors * FLOOR_H;
      for (var f = 0; f < b.floors; f++) {
        var sideX = lam(0xffffff, { map: facadeTexture(b.color, b.d, f === 0) }), sideZ = lam(0xffffff, { map: facadeTexture(b.color, b.w, f === 0) });
        var top = lam(0x5a616d);
        var m = new THREE.Mesh(new THREE.BoxGeometry(b.w, FLOOR_H - 0.12, b.d), [sideX, sideX, top, top, sideZ, sideZ]);
        m.position.y = f * FLOOR_H + FLOOR_H / 2; m.castShadow = m.receiveShadow = true; m.userData.floor = f; grp.add(mark(m));
        mats.push(sideX, sideZ, top);
        var slab = box(b.w + 0.5, 0.26, b.d + 0.5, lam(trim.getHex()), 0, (f + 1) * FLOOR_H - 0.05, 0, grp, true);
      }
      // entrance: glass doors, canopy, steps, path
      var fz = b.d / 2;
      box(3.6, 2.7, 0.3, darkM, 0, 1.35, fz + 0.08, grp); box(1.5, 2.4, 0.32, lam(0x7db6e4, { emissive: 0x16324a }), -0.8, 1.25, fz + 0.12, grp); box(1.5, 2.4, 0.32, lam(0x7db6e4, { emissive: 0x16324a }), 0.8, 1.25, fz + 0.12, grp);
      box(5.4, 0.3, 2.4, lam(trim.getHex()), 0, 3.0, fz + 1.1, grp, true); [-2.4, 2.4].forEach(function (x) { cyl(0.16, 0.16, 3, 8, lam(0xf1ede4), x, 1.5, fz + 2.0, grp); });
      box(5.6, 0.18, 1.5, lam(0xc9c5ba), 0, 0.09, fz + 1.5, grp); box(5.0, 0.36, 0.9, lam(0xd3cfc4), 0, 0.18, fz + 1.2, grp);
      box(3.2, 0.06, 5, lam(0xcfcbc0), 0, 0.03, fz + 4.2, grp);
      // roof: parapet, plant room, units
      [[b.w + 0.3, 0.5, 0.35, 0, b.d / 2], [b.w + 0.3, 0.5, 0.35, 0, -b.d / 2], [0.35, 0.5, b.d, b.w / 2, 0], [0.35, 0.5, b.d, -b.w / 2, 0]].forEach(function (p) { box(p[0], p[1], p[2], lam(trim.getHex()), p[3], H + 0.3, p[4], grp, true); });
      box(b.w * 0.94, 0.14, b.d * 0.94, roofM, 0, H + 0.05, 0, grp);
      box(b.w * 0.26, 1.3, b.d * 0.3, lam(0x9aa3b4), b.w * 0.2, H + 0.8, -b.d * 0.18, grp, true);
      for (var u = 0; u < 3; u++) { box(1.6, 0.8, 1.2, lam(0xb8bfcc), -b.w * 0.3 + u * 2.2, H + 0.5, b.d * 0.22, grp, true); cyl(0.5, 0.5, 0.2, 10, darkM, -b.w * 0.3 + u * 2.2, H + 1.0, b.d * 0.22, grp); }
      // landmarks
      var code = b.code;
      if (b.kind === "auditorium") {
        var dome = new THREE.Mesh(new THREE.SphereGeometry(Math.min(b.w, b.d) / 2.15, 40, 18, 0, Math.PI * 2, 0, Math.PI / 2), lam(0xe9eef8)); dome.scale.set(b.w / Math.min(b.w, b.d) * 0.95, 0.85, b.d / Math.min(b.w, b.d) * 0.95); dome.position.y = H; dome.castShadow = true; grp.add(mark(dome));
        for (var r = 0; r < 12; r++) { var rib = new THREE.Mesh(new THREE.TorusGeometry(Math.min(b.w, b.d) / 2.15, 0.07, 6, 28, Math.PI), lam(0xb9c4d8)); rib.rotation.y = r * Math.PI / 12; rib.scale.set(b.w / Math.min(b.w, b.d) * 0.95, 0.85, b.d / Math.min(b.w, b.d) * 0.95); rib.position.y = H; grp.add(rib); }
      }
      if (code === "LIB" || code === "LWB") { // classical portico with pediment
        for (var i = -3; i <= 3; i++) { var col = cyl(0.42, 0.46, FLOOR_H * 1.9, 14, lam(0xf5f2ea), i * (b.w / 7.2), FLOOR_H * 0.95, fz + 2.6, grp); col.castShadow = true; }
        box(b.w * 0.92, 0.7, 2.4, lam(0xece8de), 0, FLOOR_H * 1.9 + 0.35, fz + 2.3, grp, true);
        var sh = new THREE.Shape(); sh.moveTo(-b.w * 0.46, 0); sh.lineTo(b.w * 0.46, 0); sh.lineTo(0, 2.4); sh.lineTo(-b.w * 0.46, 0);
        var ped = new THREE.Mesh(new THREE.ExtrudeGeometry(sh, { depth: 2.2, bevelEnabled: false }), lam(0xf0ece2)); ped.position.set(0, FLOOR_H * 1.9 + 0.7, fz + 1.2); ped.castShadow = true; grp.add(ped);
        box(b.w * 0.95, 0.3, 2.6, lam(0xd8d4c8), 0, 0.15, fz + 3.0, grp); box(b.w * 0.85, 0.3, 1.8, lam(0xd8d4c8), 0, 0.45, fz + 3.0, grp);
      }
      if (code === "ADM") { // clock tower
        box(3.4, 6, 3.4, lam(trim.getHex()), 0, H + 3, -b.d * 0.15, grp, true);
        var ck = cyl(1.1, 1.1, 0.2, 24, lam(0xf8f6ee), 0, H + 4.4, -b.d * 0.15 + 1.75, grp); ck.rotation.x = Math.PI / 2; box(0.1, 0.9, 0.05, darkM, 0, H + 4.7, -b.d * 0.15 + 1.9, grp); box(0.7, 0.1, 0.05, darkM, 0.3, H + 4.4, -b.d * 0.15 + 1.9, grp);
        var tp = new THREE.Mesh(new THREE.ConeGeometry(2.6, 3.2, 4), lam(0x7a3b30)); tp.rotation.y = Math.PI / 4; tp.position.set(0, H + 7.6, -b.d * 0.15); tp.castShadow = true; grp.add(tp);
      }
      if (code === "MAB") { cyl(0.08, 0.08, 7, 6, lam(0xdddddd), b.w * 0.36, H + 4, b.d * 0.3, grp); box(2.4, 1.4, 0.06, lam(0xe74c3c), b.w * 0.36 + 1.2, H + 6.4, b.d * 0.3, grp); box(2.4, 0.7, 0.06, lam(0xf5f5f5), b.w * 0.36 + 1.2, H + 5.4, b.d * 0.3, grp); }
      if (code === "CSB") { var dish = new THREE.Mesh(new THREE.SphereGeometry(1.5, 14, 8, 0, Math.PI * 2, 0, Math.PI / 2), lam(0xf0f0f0)); dish.rotation.x = -0.9; dish.position.set(-b.w * 0.3, H + 1.6, -b.d * 0.2); grp.add(dish); cyl(0.12, 0.12, 1.6, 6, darkM, -b.w * 0.3, H + 0.8, -b.d * 0.2, grp); }
      if (code === "ECB") { cyl(0.1, 0.18, 9, 6, lam(0xd9d9d9), -b.w * 0.3, H + 4.6, 0, grp); for (var a = 0; a < 4; a++) box(2.2 - a * 0.4, 0.08, 0.08, lam(0xd9d9d9), -b.w * 0.3, H + 3 + a * 1.5, 0, grp); }
      if (code === "MEB") { [-1, 1].forEach(function (s) { cyl(0.7, 0.9, 6.5, 12, lam(0xa05a3a), b.w * 0.3 + s * 1.6, H + 3.2, -b.d * 0.2, grp); }); }
      if (code === "LAB") { [-1, 0, 1].forEach(function (s) { cyl(0.5, 0.6, 4, 10, lam(0xb0b7c4), s * 4, H + 2, -b.d * 0.25, grp); }); }
      if (code === "BTB") { var gh = new THREE.Mesh(new THREE.SphereGeometry(3.4, 20, 10, 0, Math.PI * 2, 0, Math.PI / 2), lam(0x9fe3d0, { transparent: true, opacity: 0.7 })); gh.position.set(-b.w * 0.18, H, b.d * 0.05); gh.scale.set(1.3, 0.8, 1); grp.add(gh); }
      if (code === "PHB") { box(1.2, 4, 0.5, lam(0x2ecc71, { emissive: 0x0a5c2a }), 0, H + 2.8, b.d * 0.2, grp); box(4, 1.2, 0.5, lam(0x2ecc71, { emissive: 0x0a5c2a }), 0, H + 2.8, b.d * 0.2, grp); }
      if (b.kind === "cafeteria") {
        for (var s = 0; s < 8; s++) box(b.w / 8, 0.2, 3.4, lam(s % 2 ? 0xf8f4ea : 0xd8453b), -b.w / 2 + (s + 0.5) * b.w / 8, FLOOR_H - 0.3, fz + 1.7, grp);
        for (var t = 0; t < 3; t++) { var tx = -b.w * 0.3 + t * b.w * 0.3; cyl(0.9, 0.9, 0.1, 14, lam(0xf5f5f5), tx, 1.0, fz + 6, grp); cyl(0.08, 0.08, 1, 6, darkM, tx, 0.5, fz + 6, grp); var um = new THREE.Mesh(new THREE.ConeGeometry(2, 0.9, 10), lam([0xe67e22, 0x2980b9, 0xc0392b][t])); um.position.set(tx, 3.1, fz + 6); grp.add(um); cyl(0.05, 0.05, 2.1, 5, darkM, tx, 2.0, fz + 6, grp); }
      }
      // hedges
      box(b.w + 3, 0.7, 1, lam(0x2f7d46), 0, 0.35, -fz - 1.2, grp); box(1, 0.7, b.d + 2, lam(0x2f7d46), -b.w / 2 - 1.2, 0.35, 0, grp); box(1, 0.7, b.d + 2, lam(0x2f7d46), b.w / 2 + 1.2, 0.35, 0, grp);
    }
    var label = labelSprite(b.name, b.color, 15); label.position.set(0, (b.kind === "gate" ? 8 : b.floors * FLOOR_H) + 8, 0); grp.add(label);
    grp.userData.mats = mats; T.buildings[b.id] = grp; T.scene.add(grp);
  }

  function buildWorld() {
    var T = three, d = state.data, dc = state.decor, rnd = mulberry(21);
    var ground = new THREE.Mesh(new THREE.PlaneGeometry(420, 360), lam(0xffffff, { map: grassTexture() })); ground.rotation.x = -Math.PI / 2; ground.position.set(0, -0.05, 8); ground.receiveShadow = true; T.world.add(ground);
    // plaza with fountain
    var pl = dc.plaza, pm = lam(0xd8d0bd);
    var pz = new THREE.Mesh(new THREE.CircleGeometry(pl.r, 48), pm); pz.rotation.x = -Math.PI / 2; pz.position.set(pl.x, 0.1, pl.z); pz.receiveShadow = true; T.world.add(pz);
    var ring = new THREE.Mesh(new THREE.RingGeometry(pl.r * 0.55, pl.r * 0.6, 48), lam(0xb9b09a)); ring.rotation.x = -Math.PI / 2; ring.position.set(pl.x, 0.12, pl.z); T.world.add(ring);
    cyl(3.2, 3.4, 0.9, 28, lam(0xaaa89f), pl.x, 0.5, pl.z, T.world); var water = cyl(2.8, 2.8, 0.2, 28, lam(0x4fa8e0, { emissive: 0x0b3a63 }), pl.x, 0.95, pl.z, T.world); T.water = water;
    cyl(0.35, 0.5, 2.4, 10, lam(0xbfbdb4), pl.x, 1.8, pl.z, T.world); var jet = new THREE.Mesh(new THREE.ConeGeometry(0.5, 2.2, 10), lam(0xcfeaff, { transparent: true, opacity: 0.7 })); jet.position.set(pl.x, 3.6, pl.z); T.world.add(jet); T.jet = jet;
    for (var i = 0; i < 6; i++) { var an = i * Math.PI / 3 + 0.3, bx = pl.x + Math.cos(an) * (pl.r - 1.3), bz = pl.z + Math.sin(an) * (pl.r - 1.3); var bn = new THREE.Group(); box(2, 0.12, 0.7, lam(0x8a5a35), 0, 0.55, 0, bn); box(2, 0.7, 0.1, lam(0x8a5a35), 0, 0.95, -0.3, bn); box(0.12, 0.55, 0.6, darkMat(), -0.9, 0.28, 0, bn); box(0.12, 0.55, 0.6, darkMat(), 0.9, 0.28, 0, bn); bn.position.set(bx, 0, bz); bn.rotation.y = -an + Math.PI / 2; T.world.add(bn); }
    // parking lot
    var lot = dc.lot; box(lot.w, 0.12, lot.d, lam(0x3b3f4b), lot.x, 0.07, lot.z, T.world); for (var s = 0; s <= 4; s++) box(0.15, 0.03, 3.4, new THREE.MeshBasicMaterial({ color: 0xf5f5f5 }), lot.x - lot.w / 2 + 1.5 + s * 3.8, 0.15, lot.z + (s % 2 ? 0 : 0) - 1.9, T.world), box(0.15, 0.03, 3.4, new THREE.MeshBasicMaterial({ color: 0xf5f5f5 }), lot.x - lot.w / 2 + 1.5 + s * 3.8, 0.15, lot.z + 1.9, T.world);
    dc.cars.forEach(function (c) { var car = makeCar(c.color); car.position.set(c.x, 0, c.z); car.rotation.y = c.rot; car.scale.setScalar(0.62); T.world.add(car); });
    buildRoads();
    d.buildings.forEach(buildBuilding);
    dc.trees.forEach(function (t) { T.world.add(makeTree(t, rnd)); });
    dc.lamps.forEach(function (l) { T.world.add(makeLamp(l)); });
    // walkers on the sidewalks (students and teachers)
    var rnd2 = mulberry(11), types = ["student", "student", "student", "teacher"];
    for (var k = 0; k < 34 && d.paths.length; k++) {
      var p = d.paths[Math.floor(rnd2() * d.paths.length)], a2 = bById(p[0]), b2 = bById(p[1]); if (!a2 || !b2) continue;
      var raw = roadPoints([a2, b2]), side = rnd2() > 0.5 ? 2.5 : -2.5, pts = offsetPolyline(raw, side).map(function (q) { return new THREE.Vector3(q[0], 0.2, q[1]); });
      var role = types[k % 4], person = makePerson(role, rnd2() > 0.5, rnd2); T.people.add(person); person.traverse(function (o) { o.userData.person = role; });
      var cum = [0]; for (var q = 1; q < pts.length; q++) cum.push(cum[q - 1] + pts[q].distanceTo(pts[q - 1]));
      T.agents.push({ obj: person, pts: pts, cum: cum, total: cum[cum.length - 1], d: rnd2() * cum[cum.length - 1], speed: 2 + rnd2() * 1.2, dir: rnd2() > 0.5 ? 1 : -1, kind: "person" });
      T.peopleHit.push(person);
    }
    // a few cars drive along the roads
    for (var c = 0; c < 3 && d.paths.length; c++) {
      var pc = d.paths[(c * 5 + 1) % d.paths.length], ac = bById(pc[0]), bc = bById(pc[1]); if (!ac || !bc) continue;
      var cp = offsetPolyline(roadPoints([ac, bc]), 0.95).map(function (q) { return new THREE.Vector3(q[0], 0.28, q[1]); }), car2 = makeCar([0xd63031, 0x0984e3, 0xfdcb6e][c]); car2.scale.setScalar(0.6); T.people.add(car2);
      var cum2 = [0]; for (var m = 1; m < cp.length; m++) cum2.push(cum2[m - 1] + cp[m].distanceTo(cp[m - 1]));
      T.agents.push({ obj: car2, pts: cp, cum: cum2, total: cum2[cum2.length - 1], d: 0, speed: 7, dir: 1, kind: "car" });
    }
    refreshClassGroups();
  }
  function darkMat() { return lam(0x2a2d36); }

  /* teachers and students standing outside buildings that have a class in session right now */
  function refreshClassGroups() {
    var T = three; if (!T) return;
    while (T.classGroup.children.length) T.classGroup.remove(T.classGroup.children[0]);
    T.classPeople = [];
    var rnd = mulberry(5);
    state.data.buildings.forEach(function (b) {
      if (!b.busy) return;
      var cx = b.x + 5.8, cz = b.z + b.d / 2 + 6.5;
      var teacher = makePerson("teacher", rnd() > 0.5, rnd); teacher.position.set(cx, 0.1, cz); teacher.rotation.y = Math.PI * 0.95; T.classGroup.add(teacher); T.classPeople.push(teacher);
      teacher.traverse(function (o) { o.userData.person = "teacher"; });
      var n = Math.min(5, 2 + b.busy * 2);
      for (var i = 0; i < n; i++) { var st = makePerson("student", rnd() > 0.5, rnd), an = -0.9 + i * (1.8 / Math.max(1, n - 1)); st.position.set(cx + Math.sin(an) * 2.6, 0.1, cz - Math.cos(an) * 2.6 - 0.2); st.rotation.y = Math.atan2(cx - st.position.x, cz - st.position.z); st.traverse(function (o) { o.userData.person = "student"; }); T.classGroup.add(st); T.classPeople.push(st); }
    });
  }

  function refreshScene() { refreshClassGroups(); updateRoomSprites(); }

  /* selection visuals */
  var COLORS = { free: "#34d399", busy: "#f87171", closed: "#94a3b8" };
  function roomPin(text, color) {
    var c = document.createElement("canvas"); c.width = 160; c.height = 80; var g = c.getContext("2d");
    g.fillStyle = color; roundRect(g, 4, 8, 152, 56, 28); g.fill(); g.strokeStyle = "#fff"; g.lineWidth = 4; roundRect(g, 4, 8, 152, 56, 28); g.stroke();
    g.fillStyle = "#08101f"; g.font = "bold 30px Figtree, Segoe UI, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText(text, 80, 37);
    var s = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthTest: false })); s.scale.set(4.4, 2.2, 1); s.renderOrder = 12; return s;
  }
  function setGlow(grp, hex) { grp.userData.mats.forEach(function (m) { if (m.emissive) m.emissive.setHex(hex); }); }
  function updateRoomSprites() {
    var T = three; if (!T) return;
    while (T.roomSprites.children.length) { var o = T.roomSprites.children.pop(); if (o.material) { o.material.map && o.material.map.dispose(); o.material.dispose(); } }
    if (T.floorGlow) { T.scene.remove(T.floorGlow); T.floorGlow = null; }
    if (T.beacon) { T.scene.remove(T.beacon); T.beacon = null; }
    Object.keys(T.buildings).forEach(function (id) { setGlow(T.buildings[id], 0x000000); });
    var bid = state.building; if (!bid) return;
    var b = bById(bid), rooms = state.data.rooms.filter(function (r) { return r.building_id === bid; });
    var perFloor = {}; rooms.forEach(function (r) { (perFloor[r.floor] = perFloor[r.floor] || []).push(r); });
    Object.keys(perFloor).forEach(function (f) {
      var list = perFloor[f].sort(function (a, c) { return a.number < c.number ? -1 : 1; });
      list.forEach(function (r, i) {
        var s = roomPin(r.number, COLORS[r.state]), span = b.w - 4;
        s.position.set(b.x - span / 2 + (list.length === 1 ? span / 2 : i * span / (list.length - 1)), f * FLOOR_H + FLOOR_H / 2, b.z + b.d / 2 + 3.4);
        s.userData.rid = r.id; if (state.room === r.id) s.scale.set(6.2, 3.1, 1); T.roomSprites.add(s);
      });
    });
    setGlow(T.buildings[bid], 0x1d2f5e);
    if (state.room) {
      var rm = rById(state.room);
      var glow = new THREE.Mesh(new THREE.BoxGeometry(b.w + 1, FLOOR_H - 0.05, b.d + 1), new THREE.MeshBasicMaterial({ color: 0xfacc15, transparent: true, opacity: 0.35, depthWrite: false }));
      glow.position.set(b.x, rm.floor * FLOOR_H + FLOOR_H / 2, b.z); T.floorGlow = glow; T.scene.add(glow);
    }
    var tipY = (b.kind === "gate" ? 9 : b.floors * FLOOR_H) + 4;
    var cone = new THREE.Mesh(new THREE.ConeGeometry(1.3, 3, 16), new THREE.MeshBasicMaterial({ color: 0xfacc15 })); cone.rotation.x = Math.PI;
    cone.position.set(b.x, tipY + 4, b.z); cone.userData.baseY = tipY + 4; T.beacon = cone; T.scene.add(cone);
  }

  function flyTo(x, y, z, dist) {
    var T = three; if (!T) return;
    var dir = new THREE.Vector3().subVectors(T.camera.position, T.controls.target).normalize();
    dir.y = Math.max(dir.y, 0.75); dir.normalize();
    T.fly = { t: 0, fromT: T.controls.target.clone(), toT: new THREE.Vector3(x, y, z), fromP: T.camera.position.clone(), toP: new THREE.Vector3(x, y, z).add(dir.multiplyScalar(dist)) };
  }

  function drawRoute(ids) {
    var T = three; state.route = ids || [];
    if (T) {
      while (T.routeGroup.children.length) T.routeGroup.remove(T.routeGroup.children[0]);
      T.routePts = null;
      if (ids && ids.length > 1) {
        var pts = roadPoints(ids.map(bById)), mat = new THREE.MeshBasicMaterial({ color: 0x22d3ee });
        for (var i = 1; i < pts.length; i++) {
          var ax = pts[i - 1][0], az = pts[i - 1][1], bx = pts[i][0], bz = pts[i][1], len = Math.hypot(bx - ax, bz - az), horiz = Math.abs(bz - az) < 0.01;
          var m = new THREE.Mesh(new THREE.BoxGeometry(horiz ? len + 1 : 1, 0.1, horiz ? 1 : len + 1), mat); m.position.set((ax + bx) / 2, 0.45, (az + bz) / 2); T.routeGroup.add(m);
        }
        T.routePts = pts.map(function (q) { return new THREE.Vector3(q[0], 1.6, q[1]); });
        T.routeBall = new THREE.Mesh(new THREE.SphereGeometry(1, 16, 16), new THREE.MeshBasicMaterial({ color: 0xffffff })); T.routeGroup.add(T.routeBall); T.routeT = 0;
      }
    }
    renderPlan();
  }

  function stepAgent(a, dt, time) {
    a.d += a.dir * a.speed * dt;
    if (a.d > a.total) { a.d = a.total; a.dir = -1; } if (a.d < 0) { a.d = 0; a.dir = 1; }
    var i = 1; while (i < a.cum.length - 1 && a.cum[i] < a.d) i++;
    var segLen = a.cum[i] - a.cum[i - 1] || 1, f = (a.d - a.cum[i - 1]) / segLen, p0 = a.pts[i - 1], p1 = a.pts[i];
    a.obj.position.lerpVectors(p0, p1, Math.min(1, Math.max(0, f)));
    a.obj.rotation.y = Math.atan2((p1.x - p0.x) * a.dir, (p1.z - p0.z) * a.dir);
    if (a.kind === "person") { poseWalk(a.obj, time, true); a.obj.position.y = 0.2 + Math.abs(Math.cos(time * 6 + a.obj.userData.phase)) * 0.05; }
  }

  function animate() {
    var T = three; requestAnimationFrame(animate);
    if (document.hidden || state.view !== "3d") return;
    var dt = Math.min(T.clock.getDelta(), 0.05), time = T.clock.elapsedTime;
    if (T.fly) {
      T.fly.t = Math.min(1, T.fly.t + dt / 1.1); var e = 1 - Math.pow(1 - T.fly.t, 3);
      T.controls.target.lerpVectors(T.fly.fromT, T.fly.toT, e); T.camera.position.lerpVectors(T.fly.fromP, T.fly.toP, e); if (T.fly.t >= 1) T.fly = null;
    }
    T.controls.update();
    T.agents.forEach(function (a) { stepAgent(a, dt, time); });
    (T.classPeople || []).forEach(function (p, i) { poseWalk(p, time * 0.5, false); p.userData.armR.rotation.x = -0.5 + Math.sin(time * 2 + i) * 0.35; });
    if (T.jet) { T.jet.scale.y = 0.85 + Math.sin(time * 5) * 0.15; T.water.material.emissive.setHex(0x0b3a63); }
    if (T.beacon) T.beacon.position.y = T.beacon.userData.baseY + Math.sin(time * 3) * 0.8;
    if (T.floorGlow) T.floorGlow.material.opacity = 0.22 + 0.2 * (Math.sin(time * 4) * 0.5 + 0.5);
    if (T.routePts && T.routeBall) {
      T.routeT = (T.routeT + dt * 0.12) % 1; var n2 = T.routePts.length - 1, f2 = T.routeT * n2, i2 = Math.min(n2 - 1, Math.floor(f2));
      T.routeBall.position.lerpVectors(T.routePts[i2], T.routePts[i2 + 1], f2 - i2);
    }
    T.renderer.render(T.scene, T.camera);
  }

  /* picking and hover */
  function bindPointer(canvas) {
    var T = three, ray = new THREE.Raycaster(), mouse = new THREE.Vector2(), down = null, tip = $("cm-tip");
    function setMouse(e) { var r = canvas.getBoundingClientRect(); mouse.x = ((e.clientX - r.left) / r.width) * 2 - 1; mouse.y = -((e.clientY - r.top) / r.height) * 2 + 1; ray.setFromCamera(mouse, T.camera); }
    function personAt() {
      var groups = T.peopleHit.concat(T.classPeople || []), h = ray.intersectObjects(groups, true);
      if (!h.length) return null; var o = h[0].object; while (o && !(o.userData && o.userData.person)) o = o.parent; return o ? o.userData.person : null;
    }
    function hit(e) {
      setMouse(e);
      var pins = ray.intersectObjects(T.roomSprites.children, false); if (pins.length) return { rid: pins[0].object.userData.rid };
      var h = ray.intersectObjects(T.pickables, false);
      var per = personAt(), dPer = per ? ray.intersectObjects((T.peopleHit.concat(T.classPeople || [])), true)[0].distance : 1e9;
      if (per && (!h.length || dPer < h[0].distance)) return { person: per };
      return h.length ? { bid: h[0].object.userData.bid, floor: h[0].object.userData.floor } : null;
    }
    canvas.addEventListener("pointerdown", function (e) { down = { x: e.clientX, y: e.clientY }; canvas.classList.add("dragging"); });
    window.addEventListener("pointerup", function (e) {
      canvas.classList.remove("dragging"); if (!down) return;
      var moved = Math.hypot(e.clientX - down.x, e.clientY - down.y); down = null;
      if (moved > 5 || e.target !== canvas) return;
      var h = hit(e); if (!h || h.person) return;
      if (h.rid) selectRoom(rById(h.rid).id); else selectBuilding(h.bid);
    });
    canvas.addEventListener("pointermove", function (e) {
      if (down) { tip.style.display = "none"; return; }
      var h = hit(e), text = "";
      if (h && h.person) text = h.person === "teacher" ? "Teacher" : "Student";
      else if (h && h.rid) { var r = rById(h.rid); text = "Room " + r.number + " - " + r.state; }
      else if (h) { var b = bById(h.bid); text = b.name + " (" + b.rooms + " rooms)"; if (h.floor != null) text += " - floor " + h.floor; }
      canvas.style.cursor = h && !h.person ? "pointer" : "grab";
      if (text) { var st = $("cm-stage").getBoundingClientRect(); tip.textContent = text; tip.style.left = (e.clientX - st.left) + "px"; tip.style.top = (e.clientY - st.top) + "px"; tip.style.display = "block"; } else tip.style.display = "none";
    });
    canvas.addEventListener("pointerleave", function () { tip.style.display = "none"; });
  }

  /* ------------------------------------------------------------ selection + panels */
  function selectBuilding(id, noFly) {
    state.building = id; state.room = null; var b = bById(id);
    if (three && !noFly && b) flyTo(b.x, (b.floors * FLOOR_H) / 2, b.z + 2, Math.max(b.w, b.d) * 1.9 + 28);
    updateRoomSprites(); renderInfo(); renderPlan(); renderList();
  }
  function selectRoom(id, noFly) {
    var r = rById(id); if (!r) return;
    state.building = r.building_id; state.room = id; var b = bById(r.building_id);
    if (three && !noFly && b) flyTo(b.x, r.floor * FLOOR_H + FLOOR_H / 2, b.z + 2, Math.max(b.w, b.d) * 1.6 + 24);
    updateRoomSprites(); renderInfo(); renderPlan(); renderList();
  }

  function pill(state_) { var m = { free: ["Free", "ok"], busy: ["Class in session", "warn"], closed: ["Out of service", "muted"] }[state_]; return '<span class="pill pill-' + m[1] + '">' + m[0] + "</span>"; }
  function classBlock(title, c) {
    if (!c) return "";
    return '<div class="row"><span>' + title + '</span><span style="text-align:right"><b>' + esc(c.code) + " " + esc(c.course) + "</b><br><small>" + esc(c.teacher) + " &middot; " + esc(c.section) + "<br>" + esc(c.day) + " " + c.start + "-" + c.end + "</small></span></div>";
  }
  function renderList() {
    var el = $("cm-blist"); if (!el || !state.data) return;
    el.innerHTML = state.data.buildings.map(function (b) {
      return '<button type="button" class="cm-room ' + (state.building === b.id ? "sel" : "") + '" data-b="' + b.id + '"><span><i class="dot" style="background:' + esc(b.color) + '"></i>' + esc(b.name) + '</span><small class="muted">' + (b.rooms ? b.busy + "/" + b.rooms + " busy" : b.kind) + "</small></button>";
    }).join("");
  }
  function renderInfo() {
    var box = $("cm-info"); if (!state.data) return;
    if (!state.building) { box.innerHTML = '<h3>Buildings</h3><div class="cm-rooms" id="cm-blist"></div>'; renderList(); return; }
    var b = bById(state.building), rooms = state.data.rooms.filter(function (r) { return r.building_id === b.id; });
    var html = '<button type="button" class="link-btn" id="cm-back">&larr; All buildings</button><h3>' + esc(b.name) + "</h3>" +
      '<p class="muted"><small>' + esc(b.description) + (b.department ? "<br>" + esc(b.department) : "") + "<br>" + b.floors + " floor(s) &middot; " + b.rooms + " room(s), " + b.busy + " in session</small></p>" +
      '<button type="button" class="btn btn-ghost btn-sm" id="cm-routebtn"><i data-lucide="route"></i> Route from main gate</button><div id="cm-route"></div>';
    if (state.room) {
      var r = rById(state.room), occ = r.occupancy, pct = Math.min(100, Math.round(100 * occ / r.capacity));
      html += '<div class="room-detail" style="margin-top:.8rem"><h3 style="margin:0">Room ' + esc(r.number) + " " + pill(r.state) + "</h3>" +
        '<div class="row"><span>Building</span><b>' + esc(b.name) + "</b></div><div class=\"row\"><span>Floor</span><b>" + (r.floor === 0 ? "Ground (0)" : r.floor) + "</b></div>" +
        '<div class="row"><span>Capacity</span><b>' + r.capacity + " seats (" + esc(r.type) + ")</b></div>" +
        '<div class="row"><span>Occupancy now</span><b>' + occ + " / " + r.capacity + "</b></div><div class=\"occ-bar\"><span style=\"width:" + pct + '%"></span></div>' +
        (classBlock("Current class", r.current) || '<div class="row"><span>Current class</span><b>None</b></div>') + (classBlock("Next class", r.next) || '<div class="row"><span>Next class</span><b>None in the next 8 days</b></div>') +
        "<small class=\"muted\">Occupancy = students enrolled in the class in session (no sensors).</small></div>";
    }
    html += '<div class="cm-rooms" style="margin-top:.6rem">';
    var floors = {}; rooms.forEach(function (r) { (floors[r.floor] = floors[r.floor] || []).push(r); });
    Object.keys(floors).sort(function (a, c) { return c - a; }).forEach(function (f) {
      html += '<div class="cm-floor">' + (f == 0 ? "Ground floor" : "Floor " + f) + "</div>";
      floors[f].forEach(function (r) { html += '<button type="button" class="cm-room ' + (state.room === r.id ? "sel" : "") + '" data-r="' + r.id + '"><span><i class="dot dot-' + r.state + '"></i>' + esc(r.number) + '</span><small class="muted">' + r.capacity + " seats" + (r.current ? " - " + esc(r.current.code) : "") + "</small></button>"; });
    });
    box.innerHTML = html + "</div>"; icons();
    if (state.route.length) showRouteSteps();
  }
  function showRouteSteps() {
    getJSON(root.dataset.route + "?to=" + state.building).then(function (d) {
      var el = $("cm-route"); if (!el) return;
      el.innerHTML = d.steps && d.steps.length ? '<ol class="route-steps">' + d.steps.map(function (s) { return "<li>" + esc(s) + "</li>"; }).join("") + "</ol><small class=\"muted\">About " + d.distance + " map units</small>" : "<small class=\"muted\">" + esc(d.message || "No route found.") + "</small>";
    });
  }
  function showRoute(bid) {
    return getJSON(root.dataset.route + "?to=" + bid).then(function (d) { drawRoute(d.route || []); var el = $("cm-route"); if (el) showRouteSteps(); });
  }

  /* side panel clicks */
  $("cm-info").addEventListener("click", function (e) {
    var t = e.target.closest("[data-b],[data-r],#cm-back,#cm-routebtn"); if (!t) return;
    if (t.dataset.b) selectBuilding(+t.dataset.b); else if (t.dataset.r) selectRoom(+t.dataset.r);
    else if (t.id === "cm-back") { state.building = state.room = null; drawRoute([]); updateRoomSprites(); renderInfo(); renderPlan(); if (three) flyTo(0, 0, 6, 150); }
    else if (t.id === "cm-routebtn") showRoute(state.building);
  });

  /* ------------------------------------------------------------ search + find my classroom */
  var searchTimer = null, results = [];
  $("cm-q").addEventListener("input", function () {
    clearTimeout(searchTimer); var q = this.value.trim(), box = $("cm-results");
    if (q.length < 2) { box.hidden = true; return; }
    searchTimer = setTimeout(function () {
      getJSON(root.dataset.search + "?q=" + encodeURIComponent(q) + "&" + atParam()).then(function (d) {
        results = d.results; box.hidden = false;
        box.innerHTML = results.length ? results.map(function (r, i) { return '<li data-i="' + i + '"><b>' + esc(r.label) + "</b><small>" + esc(r.type) + " - " + esc(r.sub) + "</small></li>"; }).join("") : '<li class="muted">Nothing found</li>';
      });
    }, 220);
  });
  function pickResult(r) {
    $("cm-results").hidden = true;
    if (r.room_id) selectRoom(r.room_id); else if (r.building_id) selectBuilding(r.building_id);
  }
  $("cm-results").addEventListener("click", function (e) { var li = e.target.closest("li[data-i]"); if (li) pickResult(results[+li.dataset.i]); });
  $("cm-q").addEventListener("keydown", function (e) { if (e.key === "Enter" && results.length) { e.preventDefault(); pickResult(results[0]); } if (e.key === "Escape") $("cm-results").hidden = true; });
  document.addEventListener("click", function (e) { if (!e.target.closest(".cm-search")) $("cm-results").hidden = true; });

  var mine = [];
  function loadMine() {
    getJSON(root.dataset.mine + "?" + atParam()).then(function (d) {
      mine = d.classes; var el = $("cm-mine");
      el.innerHTML = mine.length ? mine.map(function (c, i) { return '<button type="button" class="mine-item" data-i="' + i + '"><b>' + esc(c.label) + "</b><small>" + esc(c.when) + " - room " + esc(c.room) + ", " + esc(c.building) + "</small></button>"; }).join("") : '<span class="muted">' + esc(d.note || "No upcoming classes.") + "</span>";
    });
  }
  $("cm-mine").addEventListener("click", function (e) {
    var b = e.target.closest("[data-i]"); if (!b) return; var c = mine[+b.dataset.i];
    selectRoom(c.room_id); showRoute(c.building_id);
  });

  /* time controls */
  $("cm-at").addEventListener("change", function () { load(true).then(loadMine); });
  $("cm-now").addEventListener("click", function () { $("cm-at").value = root.dataset.now; load(true).then(loadMine); });
  $("cm-reset").addEventListener("click", function () { state.building = state.room = null; drawRoute([]); updateRoomSprites(); renderInfo(); renderPlan(); if (three) { three.controls.autoRotate = false; flyTo(0, 0, 6, 150); } });
  $("cm-spin").addEventListener("click", function () { if (three) { three.controls.autoRotate = !three.controls.autoRotate; this.classList.toggle("on", three.controls.autoRotate); } });

  /* ------------------------------------------------------------ 2D map (SVG): zoom, pan, roads, buildings, people */
  var vb = null, planBound = null;
  function planBounds() {
    var d = state.data, minX = 1e9, maxX = -1e9, minZ = 1e9, maxZ = -1e9;
    d.buildings.forEach(function (b) { minX = Math.min(minX, b.x - b.w / 2); maxX = Math.max(maxX, b.x + b.w / 2); minZ = Math.min(minZ, b.z - b.d / 2); maxZ = Math.max(maxZ, b.z + b.d / 2); });
    var dc = state.decor; maxZ = Math.max(maxZ, dc.lot.z + dc.lot.d / 2); minX = Math.min(minX, dc.plaza.x - dc.plaza.r); 
    return { x: minX - 12, y: minZ - 12, w: maxX - minX + 24, h: maxZ - minZ + 24 };
  }
  function applyVB() { $("cm-plan").setAttribute("viewBox", vb.x + " " + vb.y + " " + vb.w + " " + vb.h); }
  function fitVB() {
    planBound = planBounds(); var st = $("cm-stage"), ar = st.clientWidth / Math.max(1, st.clientHeight), w = planBound.w, h = planBound.h;
    if (w / h < ar) { var nw = h * ar; vb = { x: planBound.x - (nw - w) / 2, y: planBound.y, w: nw, h: h }; } else { var nh = w / ar; vb = { x: planBound.x, y: planBound.y - (nh - h) / 2, w: w, h: nh }; }
    applyVB();
  }
  function zoomVB(f, cx, cy) {
    var nw = Math.min(planBound.w * 1.4, Math.max(18, vb.w * f)), k = nw / vb.w, nh = vb.h * k;
    var px = cx == null ? vb.x + vb.w / 2 : cx, py = cy == null ? vb.y + vb.h / 2 : cy;
    vb = { x: px - (px - vb.x) * k, y: py - (py - vb.y) * k, w: nw, h: nh }; applyVB();
  }
  function focusVB(b) { vb = { x: b.x - vb.w / 4, y: b.z - vb.h / 4, w: vb.w / 2, h: vb.h / 2 }; if (vb.w < 30) { vb.w = 30; } applyVB(); }
  function esc2(s) { return esc(s); }

  function renderPlan() {
    var svg = $("cm-plan"), d = state.data; if (!d) return;
    if (!vb) fitVB();
    var dc = state.decor, rnd = mulberry(4), s = "";
    s += '<defs>' +
      '<pattern id="grass" width="6" height="6" patternUnits="userSpaceOnUse"><rect width="6" height="6" fill="#62ad5a"/><circle cx="1.2" cy="1.5" r=".35" fill="#56a04f"/><circle cx="4.4" cy="3.6" r=".4" fill="#6db865"/><circle cx="2.8" cy="5.2" r=".3" fill="#58a251"/></pattern>' +
      '<radialGradient id="treeg"><stop offset="0" stop-color="#6fcf7b"/><stop offset="1" stop-color="#2f8a46"/></radialGradient>' +
      '<radialGradient id="treep"><stop offset="0" stop-color="#3b9d62"/><stop offset="1" stop-color="#1f6a40"/></radialGradient>' +
      '<filter id="blur"><feGaussianBlur stdDeviation=".7"/></filter>' +
      '<linearGradient id="water" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#8fd3ff"/><stop offset="1" stop-color="#3f93d6"/></linearGradient></defs>';
    s += '<rect x="' + (planBound.x - 200) + '" y="' + (planBound.y - 200) + '" width="' + (planBound.w + 400) + '" height="' + (planBound.h + 400) + '" fill="url(#grass)"/>';
    // lawns
    d.buildings.forEach(function (b) { if (b.kind !== "gate") s += '<rect x="' + (b.x - b.w / 2 - 3) + '" y="' + (b.z - b.d / 2 - 3) + '" width="' + (b.w + 6) + '" height="' + (b.d + 6) + '" rx="3" fill="#74bd6b" opacity=".55"/>'; });
    // roads
    var seen = {}, roadLines = [];
    d.paths.forEach(function (p) { var a = bById(p[0]), b = bById(p[1]); if (!a || !b) return; var pts = roadPoints([a, b]), str = pts.map(function (q) { return q[0] + "," + q[1]; }).join(" "); if (seen[str]) return; seen[str] = 1; roadLines.push(str); });
    roadLines.forEach(function (l) { s += '<polyline points="' + l + '" fill="none" stroke="#d8d4c8" stroke-width="6.2" stroke-linejoin="round" stroke-linecap="round"/>'; });
    roadLines.forEach(function (l) { s += '<polyline points="' + l + '" fill="none" stroke="#434856" stroke-width="3.8" stroke-linejoin="round" stroke-linecap="round"/>'; });
    roadLines.forEach(function (l) { s += '<polyline points="' + l + '" fill="none" stroke="#f2d472" stroke-width=".22" stroke-dasharray="1.7 1.7" stroke-linejoin="round"/>'; });
    // plaza + fountain
    var pl = dc.plaza;
    s += '<circle cx="' + pl.x + '" cy="' + pl.z + '" r="' + pl.r + '" fill="#d9d1be" stroke="#b9b09a" stroke-width=".4"/><circle cx="' + pl.x + '" cy="' + pl.z + '" r="' + (pl.r * 0.58) + '" fill="none" stroke="#b9b09a" stroke-width=".35"/>' +
      '<circle cx="' + pl.x + '" cy="' + pl.z + '" r="3.3" fill="#aaa89f"/><circle cx="' + pl.x + '" cy="' + pl.z + '" r="2.8" fill="url(#water)"><animate attributeName="r" values="2.7;2.9;2.7" dur="2.4s" repeatCount="indefinite"/></circle><circle cx="' + pl.x + '" cy="' + pl.z + '" r=".5" fill="#fff"/>';
    for (var i = 0; i < 6; i++) { var an = i * Math.PI / 3 + 0.3; s += '<rect x="' + (pl.x + Math.cos(an) * (pl.r - 1.3) - 1) + '" y="' + (pl.z + Math.sin(an) * (pl.r - 1.3) - .35) + '" width="2" height=".7" rx=".2" fill="#8a5a35" transform="rotate(' + ((an * 180 / Math.PI) + 90) + ' ' + (pl.x + Math.cos(an) * (pl.r - 1.3)) + ' ' + (pl.z + Math.sin(an) * (pl.r - 1.3)) + ')"/>'; }
    // parking lot
    var lot = dc.lot; s += '<rect x="' + (lot.x - lot.w / 2) + '" y="' + (lot.z - lot.d / 2) + '" width="' + lot.w + '" height="' + lot.d + '" rx=".6" fill="#3d414d"/>';
    for (var l = 0; l <= 4; l++) { var lx = lot.x - lot.w / 2 + 1.5 + l * 3.8; s += '<line x1="' + lx + '" y1="' + (lot.z - lot.d / 2 + .5) + '" x2="' + lx + '" y2="' + (lot.z - 0.4) + '" stroke="#f5f5f5" stroke-width=".18"/><line x1="' + lx + '" y1="' + (lot.z + 0.4) + '" x2="' + lx + '" y2="' + (lot.z + lot.d / 2 - .5) + '" stroke="#f5f5f5" stroke-width=".18"/>'; }
    dc.cars.forEach(function (c) { var col = "#" + ("000000" + c.color.toString(16)).slice(-6); s += '<g transform="translate(' + c.x + ' ' + c.z + ') rotate(' + (c.rot ? 180 : 0) + ')"><rect x="-.7" y="-1.35" width="1.4" height="2.7" rx=".35" fill="' + col + '"/><rect x="-.55" y="-.6" width="1.1" height="1.1" rx=".2" fill="#243447" opacity=".85"/></g>'; });
    // trees (shadow + canopy)
    dc.trees.forEach(function (t) { var r = (t.kind === "pine" ? 1.5 : 2.1) * t.s; s += '<circle cx="' + (t.x + 0.9) + '" cy="' + (t.z + 0.9) + '" r="' + r + '" fill="#000" opacity=".2"/><circle cx="' + t.x + '" cy="' + t.z + '" r="' + r + '" fill="url(#' + (t.kind === "pine" ? "treep" : "treeg") + ')"/>' + (t.kind === "oak" ? '<circle cx="' + (t.x - r * .3) + '" cy="' + (t.z - r * .3) + '" r="' + (r * .45) + '" fill="#8be092" opacity=".45"/>' : ""); });
    // lamps
    dc.lamps.forEach(function (l) { s += '<circle cx="' + l.x + '" cy="' + l.z + '" r=".45" fill="#ffe9a8" stroke="#8c7b3a" stroke-width=".12"/>'; });
    // route
    if (state.route.length > 1) { var rp = roadPoints(state.route.map(bById)).map(function (q) { return q[0] + "," + q[1]; }).join(" "); s += '<polyline points="' + rp + '" fill="none" stroke="#0b3b4a" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round" opacity=".5"/><polyline points="' + rp + '" fill="none" stroke="#22d3ee" stroke-width="1.2" stroke-dasharray="2 1.5" stroke-linejoin="round" stroke-linecap="round"><animate attributeName="stroke-dashoffset" from="0" to="-7" dur="1s" repeatCount="indefinite"/></polyline>'; }
    // buildings
    d.buildings.forEach(function (b) {
      var sel = state.building === b.id, x0 = b.x - b.w / 2, z0 = b.z - b.d / 2, col = b.color, code = b.code;
      s += '<g class="plan-b" data-b="' + b.id + '" style="cursor:pointer">';
      if (b.kind === "gate") {
        s += '<rect x="' + (b.x - b.w / 2 - 1) + '" y="' + (b.z - 1) + '" width="1.8" height="2" fill="#c98b1a"/><rect x="' + (b.x + b.w / 2 - .8) + '" y="' + (b.z - 1) + '" width="1.8" height="2" fill="#c98b1a"/><rect x="' + (b.x - b.w / 2 - 1) + '" y="' + (b.z - .6) + '" width="' + (b.w + 2) + '" height="1.2" fill="#f59e0b" stroke="#fff" stroke-width=".2"/><rect x="' + (b.x + b.w / 2 + 2) + '" y="' + (b.z + 1.5) + '" width="2.6" height="2.6" fill="#e9e4d8" stroke="#8a8578" stroke-width=".2"/>';
      } else {
        s += '<rect x="' + (x0 + 1.3) + '" y="' + (z0 + 1.3) + '" width="' + b.w + '" height="' + b.d + '" rx=".8" fill="#000" opacity=".28" filter="url(#blur)"/>';
        s += '<rect x="' + x0 + '" y="' + z0 + '" width="' + b.w + '" height="' + b.d + '" rx=".8" fill="' + col + '" stroke="' + (sel ? "#facc15" : "#2b3345") + '" stroke-width="' + (sel ? 1 : .35) + '"/>';
        s += '<rect x="' + (x0 + .9) + '" y="' + (z0 + .9) + '" width="' + (b.w - 1.8) + '" height="' + (b.d - 1.8) + '" rx=".5" fill="#fff" opacity=".28"/><rect x="' + (x0 + 1.4) + '" y="' + (z0 + 1.4) + '" width="' + (b.w - 2.8) + '" height="' + (b.d - 2.8) + '" fill="#4f5766" opacity=".78"/>';
        s += '<rect x="' + (x0 + b.w * .55) + '" y="' + (z0 + 2.2) + '" width="' + (b.w * .22) + '" height="' + (b.d * .26) + '" fill="#9aa3b4"/><rect x="' + (x0 + 2.4) + '" y="' + (z0 + b.d - 4.6) + '" width="2.2" height="1.6" fill="#bcc3cf"/><rect x="' + (x0 + 5.2) + '" y="' + (z0 + b.d - 4.6) + '" width="2.2" height="1.6" fill="#bcc3cf"/>';
        s += '<rect x="' + (b.x - 1.8) + '" y="' + (z0 + b.d - .1) + '" width="3.6" height="1.3" fill="#cfcbc0" stroke="#8a8578" stroke-width=".12"/><rect x="' + (b.x - .9) + '" y="' + (z0 + b.d - .8) + '" width="1.8" height=".8" fill="#2b3442"/>';
        if (b.kind === "auditorium") s += '<ellipse cx="' + b.x + '" cy="' + b.z + '" rx="' + (b.w * .38) + '" ry="' + (b.d * .38) + '" fill="#eef2fa" stroke="#b9c4d8" stroke-width=".3"/>' + [0, 1, 2, 3, 4, 5].map(function (r) { var an = r * Math.PI / 6; return '<line x1="' + (b.x - Math.cos(an) * b.w * .38) + '" y1="' + (b.z - Math.sin(an) * b.d * .38) + '" x2="' + (b.x + Math.cos(an) * b.w * .38) + '" y2="' + (b.z + Math.sin(an) * b.d * .38) + '" stroke="#b9c4d8" stroke-width=".18"/>'; }).join("");
        if (code === "LIB" || code === "LWB") s += '<polygon points="' + (b.x - b.w * .32) + ',' + (z0 + b.d + 2.6) + ' ' + (b.x + b.w * .32) + ',' + (z0 + b.d + 2.6) + ' ' + b.x + ',' + (z0 + b.d - .4) + '" fill="#f2eee4" stroke="#a9a493" stroke-width=".2"/>' + [-3, -2, -1, 0, 1, 2, 3].map(function (i) { return '<circle cx="' + (b.x + i * b.w / 7.2) + '" cy="' + (z0 + b.d + 2.4) + '" r=".42" fill="#fff" stroke="#999" stroke-width=".1"/>'; }).join("");
        if (code === "ADM") s += '<rect x="' + (b.x - 1.7) + '" y="' + (b.z - 3) + '" width="3.4" height="3.4" fill="#8a4a3c" stroke="#fff" stroke-width=".2"/><circle cx="' + b.x + '" cy="' + (b.z - 1.3) + '" r="1" fill="#f8f6ee" stroke="#333" stroke-width=".12"/>';
        if (code === "PHB") s += '<path d="M' + (b.x - .6) + ' ' + (b.z - 2) + 'h1.2v1.4h1.4v1.2h-1.4v1.4h-1.2v-1.4h-1.4v-1.2h1.4z" fill="#2ecc71" stroke="#fff" stroke-width=".15"/>';
        if (b.kind === "cafeteria") s += [0, 1, 2].map(function (t) { return '<circle cx="' + (b.x - b.w * .3 + t * b.w * .3) + '" cy="' + (z0 + b.d + 6) + '" r="1.5" fill="' + ["#e67e22", "#2980b9", "#c0392b"][t] + '" opacity=".9"/>'; }).join("");
      }
      s += '<g style="pointer-events:none"><rect x="' + (b.x - Math.max(5, b.name.length * .62)) + '" y="' + (b.z + b.d / 2 + (b.kind === "gate" ? 2 : 3.2)) + '" width="' + (Math.max(5, b.name.length * .62) * 2) + '" height="2.8" rx="1.4" fill="#0a1022" opacity=".85" stroke="' + col + '" stroke-width=".25"/><text x="' + b.x + '" y="' + (b.z + b.d / 2 + (b.kind === "gate" ? 2 : 3.2) + 1.95) + '" text-anchor="middle" font-size="1.7" font-weight="700" fill="#fff" font-family="Figtree, Segoe UI, sans-serif">' + esc2(b.name) + '</text>';
      if (b.kind !== "gate") s += '<text x="' + b.x + '" y="' + (b.z + .7) + '" text-anchor="middle" font-size="2.4" font-weight="800" fill="#fff" stroke="#10182c" stroke-width=".35" paint-order="stroke" font-family="Figtree, Segoe UI, sans-serif">' + esc2(b.code) + '</text>';
      s += '</g>';
      if (b.rooms) s += '<g style="pointer-events:none"><circle cx="' + (b.x + b.w / 2 - 1.5) + '" cy="' + (b.z - b.d / 2 + 1.5) + '" r="1.25" fill="' + (b.busy ? "#ef4444" : "#22c55e") + '" stroke="#fff" stroke-width=".25"/><text x="' + (b.x + b.w / 2 - 1.5) + '" y="' + (b.z - b.d / 2 + 2.05) + '" text-anchor="middle" font-size="1.45" font-weight="800" fill="#fff">' + b.busy + '</text></g>';
      if (sel) s += '<rect x="' + (x0 - .8) + '" y="' + (z0 - .8) + '" width="' + (b.w + 1.6) + '" height="' + (b.d + 1.6) + '" rx="1" fill="none" stroke="#facc15" stroke-width=".6" stroke-dasharray="2 1.2" style="pointer-events:none"><animate attributeName="stroke-dashoffset" from="0" to="-6.4" dur="1.2s" repeatCount="indefinite"/></rect>';
      if (sel && state.room) s += '<g style="pointer-events:none"><circle cx="' + b.x + '" cy="' + (b.z + 4) + '" r="2.4" fill="#facc15" stroke="#fff" stroke-width=".4"><animate attributeName="r" values="2.2;3.4;2.2" dur="1.2s" repeatCount="indefinite"/></circle><text x="' + b.x + '" y="' + (b.z + 4.6) + '" text-anchor="middle" font-size="1.6" font-weight="800" fill="#10182c">' + esc2((rById(state.room) || {}).number || "") + '</text></g>';
      s += '</g>';
    });
    // people walking the sidewalks: students (blue) and teachers (orange)
    var rr = mulberry(9);
    d.paths.forEach(function (p, i) {
      var a = bById(p[0]), b = bById(p[1]); if (!a || !b || i % 2) return;
      var raw = roadPoints([a, b]), side = i % 4 ? 2.5 : -2.5, pts = offsetPolyline(raw, side), len = pathLen(pts);
      var forward = pts.map(function (q) { return q[0] + " " + q[1]; }), path = "M" + forward.join(" L") + " L" + forward.slice(0, -1).reverse().join(" L");
      for (var k = 0; k < 2; k++) {
        var teacher = (i + k) % 4 === 0, dur = (len * 2 / (2.2 + rr() * 1)).toFixed(1);
        s += '<g style="pointer-events:none"><circle r=".72" fill="#000" opacity=".25" cx=".25" cy=".25"/><circle r=".7" fill="' + (teacher ? "#f59e0b" : "#3b82f6") + '" stroke="#fff" stroke-width=".18"/><circle r=".28" cy="-.1" fill="#ffe0c4"/><animateMotion dur="' + dur + 's" begin="-' + (rr() * dur).toFixed(1) + 's" repeatCount="indefinite" path="' + path + '"/></g>';
      }
    });
    svg.innerHTML = s;
  }
  (function bindPlan() {
    var svg = $("cm-plan"), drag = null;
    function toWorld(e) { var r = svg.getBoundingClientRect(); return { x: vb.x + (e.clientX - r.left) / r.width * vb.w, y: vb.y + (e.clientY - r.top) / r.height * vb.h }; }
    svg.addEventListener("wheel", function (e) { e.preventDefault(); var p = toWorld(e); zoomVB(e.deltaY > 0 ? 1.15 : 0.87, p.x, p.y); }, { passive: false });
    svg.addEventListener("pointerdown", function (e) { drag = { x: e.clientX, y: e.clientY, vx: vb.x, vy: vb.y, moved: false }; svg.setPointerCapture && svg.setPointerCapture(e.pointerId); });
    svg.addEventListener("pointermove", function (e) {
      if (!drag) return; var r = svg.getBoundingClientRect(), dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.hypot(dx, dy) > 4) drag.moved = true;
      if (drag.moved) { vb.x = drag.vx - dx / r.width * vb.w; vb.y = drag.vy - dy / r.height * vb.h; applyVB(); }
    });
    svg.addEventListener("pointerup", function (e) {
      var wasDrag = drag && drag.moved; drag = null; if (wasDrag) return;
      var el = document.elementFromPoint(e.clientX, e.clientY), g = el && el.closest ? el.closest("[data-b]") : null; if (g) selectBuilding(+g.dataset.b, true);
    });
    $("cm-zin").addEventListener("click", function () { zoomVB(0.75); }); $("cm-zout").addEventListener("click", function () { zoomVB(1.3); });
    $("cm-zfit").addEventListener("click", function () { fitVB(); });
    window.addEventListener("resize", function () { if (state.view === "plan" && state.data) fitVB(); });
  })();

  /* ------------------------------------------------------------ street map (only with real coordinates) */
  var geo = null;
  function renderGeoButton() {
    var withGps = state.data.buildings.filter(function (b) { return b.lat != null && b.lng != null; });
    $("cm-geo-btn").hidden = !(withGps.length && window.L);
  }
  function renderGeo() {
    var pts = state.data.buildings.filter(function (b) { return b.lat != null && b.lng != null; });
    if (!pts.length || !window.L) return;
    if (!geo) { geo = L.map("cm-geo"); L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "&copy; OpenStreetMap contributors" }).addTo(geo); geo.markers = L.layerGroup().addTo(geo); }
    geo.markers.clearLayers();
    pts.forEach(function (b) { L.marker([b.lat, b.lng]).addTo(geo.markers).bindPopup("<b>" + esc(b.name) + "</b><br>" + b.rooms + " rooms").on("click", function () { selectBuilding(b.id, true); }); });
    geo.fitBounds(pts.map(function (b) { return [b.lat, b.lng]; }), { padding: [40, 40], maxZoom: 18 }); setTimeout(function () { geo.invalidateSize(); }, 50);
  }

  /* view switching */
  function setView(v) {
    state.view = v;
    $("cm-canvas").hidden = v !== "3d"; if (v === "plan") $("cm-plan").removeAttribute("hidden"); else $("cm-plan").setAttribute("hidden", ""); $("cm-geo").hidden = v !== "geo";
    document.querySelectorAll("[data-view]").forEach(function (b) { b.classList.toggle("on", b.dataset.view === v); });
    $("cm-hint").style.display = v === "3d" ? "" : "none"; $("cm-zoom").hidden = v !== "plan";
    if (v === "plan") { vb = null; renderPlan(); } if (v === "geo") renderGeo(); if (v === "3d") sizeRenderer();
  }
  document.querySelectorAll("[data-view]").forEach(function (b) { b.addEventListener("click", function () { setView(b.dataset.view); }); });

  load(false).then(loadMine);
  window.__campus = { get three() { return three; }, state: state, selectBuilding: selectBuilding, selectRoom: selectRoom, setView: setView };
})();
