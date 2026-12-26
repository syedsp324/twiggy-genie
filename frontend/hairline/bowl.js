/**
 * Bowl: a tapered bowl on a rounded tray, three wisps of steam rising from it.
 * The pointer is projected onto a fixed plane at mid-steam height; each wisp leans away from it on
 * its own spring, the nearest one most, and takes the bright stroke. At rest the
 * wisps sway a little differently from one another and the middle one is bright.
 * The slider is how tall the steam climbs.
 *
 * The pattern: a continuous field (springs, falloff by distance, ground hit test).
 */
const {
  Cam, clamp, facing, fit, hull, open, poly, proj, prism, rings, ringAt, run, circ, spring, stepS, unproj,
  disposer, mk, pointer, put, register, solid,
} = HL;

const TRAY = 40, TZ = -5, FOOT = 17, TOP = 31, BH = 26, STEPS = 28, SEG = 8, LEAN_MAX = 36;
// where each wisp leaves the surface of the soup, and how it sways at rest
const WISPS = [{ x: -11, y: -6, rest: -7 }, { x: 2, y: 6, rest: 4 }, { x: 13, y: -7, rest: -2 }];
const RIM = BH + 1.5;

function mount({ stage, svg, read }, value) {
  const bag = disposer();
  let climb = value, over = null, act = -1;
  const C = Cam(45, 0.5, 2.05);
  fit(C, [[-TRAY, -TRAY, TZ], [TRAY, TRAY, TZ], [TRAY, -TRAY, TZ], [-TRAY, TRAY, TZ], [0, 0, RIM + 64 + 4], [LEAN_MAX + 13, 0, RIM + 64]], 200, 160);
  const P = proj(C), front = facing(C);

  const g = mk("g", {}, svg);
  const [tr, ti] = rings(-TRAY, -TRAY, TRAY, TRAY, 12, 2);
  put(solid(g), prism(P, front, tr, ti, TZ, 0));

  // the bowl: its foot is narrower than its lip, so the body is the hull of two rings (rule 09)
  const foot = circ(FOOT, 26), lip = circ(TOP, 26), belt = circ(FOOT + (TOP - FOOT) * 0.36, 26), soup = circ(TOP - 4, 26);
  mk("path", { d: poly(hull(ringAt(P, foot, 0).concat(ringAt(P, lip, BH)))), class: "sil" }, g);
  mk("path", { d: open(ringAt(P, run(belt, front), BH * 0.36)), class: "nf lo" }, g);
  mk("path", { d: poly(ringAt(P, lip, BH)), class: "nf" }, g);
  mk("path", { d: poly(ringAt(P, soup, BH - 2)), class: "nf lo" }, g);

  const wisps = WISPS.map((w) => ({ ...w, sp: spring(w.rest, { eps: 0.05 }), el: mk("path", { class: "nf" }, g), drawn: NaN, dh: NaN }));
  const bright = (i) => wisps.forEach((w, k) => w.el.classList.toggle("hi", k === i));

  /** One wisp: an S-curve whose lean grows with height, so its root stays on the soup. */
  function draw(w) {
    if (w.sp.x === w.drawn && climb === w.dh) return;
    w.drawn = w.sp.x; w.dh = climb;
    const pts = [];
    for (let k = 0; k <= SEG; k++) {
      const t = k / SEG;
      pts.push(P(w.x + Math.sin(t * 5.2 + w.x) * 4.2 * t + w.sp.x * t * t, w.y, RIM + t * climb));
    }
    w.el.setAttribute("d", open(pts));
  }

  const B = register(stage, (dt) => {
    let m = false;
    for (const w of wisps) { if (stepS(w.sp, dt)) m = true; draw(w); }
    return m;
  });
  bag.add(B.unregister);

  function retarget() {
    wisps.forEach((w) => {
      if (!over) { w.sp.t = w.rest; return; }
      const d = Math.hypot(w.x - over[0], w.y - over[1]), away = Math.sign(w.x - over[0]) || 1;
      w.sp.t = clamp(w.rest + away * LEAN_MAX * Math.exp(-(d * d) / 2600), -LEAN_MAX, LEAN_MAX);
    });
    // the choice reads the wisps' fixed roots, never their moving tips (rule 01)
    let a = -1;
    if (over && Math.hypot(over[0], over[1]) < TRAY + 6) a = wisps.reduce((b, w, i) => (Math.hypot(w.x - over[0], w.y - over[1]) < Math.hypot(wisps[b].x - over[0], wisps[b].y - over[1]) ? i : b), 0);
    if (a !== act) { act = a; bright(a < 0 ? 1 : a); }
    read.textContent = a < 0 ? "rest" : "steam " + (a + 1);
    B.wake();
  }

  bright(1);
  wisps.forEach(draw);
  bag.add(pointer(stage, {
    move: (p) => { over = unproj(C, p[0], p[1], RIM + 18); retarget(); },
    leave: () => { over = null; retarget(); },
  }));
  bag.add(() => svg.replaceChildren());

  return { set: (v) => { climb = v; B.wake(); }, destroy: bag.dispose };
}

hairline({
  name: "bowl",
  means: "A bowl of something hot: three wisps of steam lean away from the pointer, the nearest one most.",
  rules: [1, 3, 5, 9],
  range: [30, 50, 66],
  tour: [[176, 140], [229, 145], [200, 188], null],
  mount,
});
