"""Shoot one shot with the Pool Max model. Examples (run inside this folder):
  python simulate.py --break --angle 0 --power 1 --svg break.svg --csv break.csv
  python simulate.py --balls "0,300,250;1,500,265" --angle 0 --power 0.6 --tip 0,-1 --svg draw.svg
  python simulate.py --break --power 0.9 --debug      (Enter = next contact, s = single step, q = run on)
Angle in degrees, 0 = +x (towards the rack), positive = down the screen. Tip = x right, y up, -1..1.
Power/tip are the values after cue stats; use --cue P,S to apply power and spin stats (1..10) first."""
import argparse, csv, math
from poolmax_physics import *

COL = ["#fff", "#f5c518", "#1f5fd0", "#d62828", "#6a3fb5", "#f77f00", "#1b8a4b", "#7b2020", "#222"]


def svg(T, paths, path):
    o = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="-60 -60 1120 620"><rect x="-60" y="-60" width="1120" height="620" fill="#4a2f1b"/>'
         '<rect x="-21" y="-21" width="1042" height="542" fill="#0f5c4a"/><rect width="1000" height="500" fill="#13795f"/>']
    o += [f'<circle cx="{x}" cy="{y}" r="{r+1}" fill="#111"/>' for (x, y), r in zip(T.pockets, T.capture)]
    o += [f'<path d="M{a} {b}L{c} {d}" stroke="#d9f2e6" stroke-width="2"/>' for a, b, c, d in T.rails]
    for b in T.balls:
        c = COL[b.n % 9 if b.n < 9 else (b.n - 1) % 8 + 1]; p = paths[b.n]
        if len(p) > 1: o.append(f'<polyline fill="none" stroke="{c}" stroke-width="2.5" points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in p)}"/>')
        o.append(f'<circle cx="{p[0][0]:.1f}" cy="{p[0][1]:.1f}" r="{T.R}" fill="none" stroke="{c}" stroke-dasharray="4 3"/>')
        if b.active: o.append(f'<circle cx="{b.x:.1f}" cy="{b.y:.1f}" r="{T.R}" fill="{c}" stroke="#000"/><text x="{b.x:.1f}" y="{b.y+5:.1f}" font-size="14" font-family="sans-serif" text-anchor="middle" fill="{"#000" if b.n in (0,1,9) else "#fff"}">{b.n or ""}</text>')
    open(path, "w").write("\n".join(o) + "</svg>")


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); A = a.add_argument
    A("--angle", type=float, default=0); A("--power", type=float, default=.5); A("--tip", default="0,0"); A("--cue")
    A("--profile", default="v2", choices=list(_names())); A("--game", default="eight_ball", choices=["eight_ball", "nine_ball", "snooker"])
    A("--seed", type=int, default=1, help="rack seed; 0 = perfect rack, matches use a random one"); A("--balls", help='"number,x,y;..." instead of a rack'); A("--break", dest="brk", action="store_true"); A("--csv"); A("--svg"); A("--debug", action="store_true")
    v = a.parse_args(); tip = tuple(float(q) for q in v.tip.split(",")); p = v.power
    if v.cue: ps, ss = map(int, v.cue.split(",")); p = cue_power(p, ps); tip = cue_spin(*tip, ss)
    balls = [(int(n), float(x), float(y)) for n, x, y in (b.split(",") for b in v.balls.split(";"))] if v.balls else None
    T = Table(Tuning(v.profile), "snooker" if v.game == "snooker" else "pool", balls, v.game, v.seed)
    if not T.shoot(math.radians(v.angle), p, tip, v.brk): print("Below the minimum speed: no shot."); return
    paths = {b.n: [(b.x, b.y)] for b in T.balls}; rows = []; seen = 0; mode = "contact" if v.debug else ""
    print(f"cue speed {length(T.balls[0].vx, T.balls[0].vy):.1f} u/s ({length(T.balls[0].vx, T.balls[0].vy)/T.t.units_per_meter:.2f} m/s)")
    while T.rolling:
        T.step()
        for b in T.balls:
            if b.active and (b.x, b.y) != paths[b.n][-1]: paths[b.n].append((b.x, b.y))
            if v.csv: rows.append((round(T.elapsed, 6), b.n, int(b.active), b.x, b.y, b.vx, b.vy, *b.omega(T.R)))
        new = T.events[seen:]; seen = len(T.events)
        for e in new: print(f"{e[0]:7.4f}s {e[1]:6} ball {e[2]:2} {'-> ball ' + str(e[3]) if e[1]=='ball' else 'normal (%.2f, %.2f)' % e[3] if e[1]=='rail' else 'pocket ' + str(e[3])}  {'' if e[1]=='pocket' else 'impulse %.1f' % e[4] if e[1]=='ball' else 'approach %.1f' % e[4]}")
        if mode == "step" or (mode and new):
            for b in T.balls:
                if b.active and (b.vx or b.vy or b.spin): print(f"    {b.n:2} pos ({b.x:.2f}, {b.y:.2f}) vel ({b.vx:.1f}, {b.vy:.1f}) omega ({b.omega(T.R)[0]:.1f}, {b.omega(T.R)[1]:.1f}, {b.omega(T.R)[2]:.1f}) rad/s")
            k = input("> ").strip(); mode = "step" if k == "s" else "" if k == "q" else "contact"
    print(f"stopped after {T.elapsed:.2f}s; potted {[b.n for b in T.balls if not b.active]}")
    if v.csv:
        with open(v.csv, "w", newline="") as h: w = csv.writer(h); w.writerow("t ball active x y vx vy wx wy wz".split()); w.writerows(rows)
    if v.svg: svg(T, paths, v.svg)


def _names():
    import poolmax_physics as P
    return P._PROFILES


if __name__ == "__main__": main()
