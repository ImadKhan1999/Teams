"""Pool Max 1.1.27 (versionCode 30) physics, ported from res://scripts/pool_engine.gd.

Units: table units (1000 x 500 playing surface), seconds, table units per second.
Ball mass is 1 (the game never uses a mass), so impulse == velocity change.
Every Vector2 in Godot is 32-bit, scalars are 64-bit; f() reproduces that rounding.
"""
import json, math, os
from ctypes import c_float

STEP = 1.0 / 240.0
W, H = 1000.0, 500.0
EPS = 0.001
MAX_CONTACTS = 128
_PROFILES = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "profiles.json")))


def f(x):
    return c_float(x).value


def dot(ax, ay, bx, by):
    return f(f(ax * bx) + f(ay * by))


def cross(ax, ay, bx, by):
    return f(f(ax * by) - f(ay * bx))


def length(x, y):
    return f(math.sqrt(f(f(x * x) + f(y * y))))


def normalized(x, y):
    l = f(f(x * x) + f(y * y))
    if l == 0.0:
        return 0.0, 0.0
    l = f(math.sqrt(l))
    return f(x / l), f(y / l)


def lerp(a, b, t):
    return a + (b - a) * t


def clamp(x, a, b):
    return a if x < a else b if x > b else x


def smoothstep(a, b, x):
    if abs(a - b) <= max(1e-5 * abs(a), 1e-5):
        if a <= b:
            return 0.0 if x <= a else 1.0
        return 1.0 if x <= b else 0.0
    s = clamp((x - a) / (b - a), 0.0, 1.0)
    return s * s * (3.0 - 2.0 * s)


def sign(x):
    return 1.0 if x > 0 else -1.0 if x < 0 else 0.0


# ---------------------------------------------------------------- geometry

TABLES = {
    "pool": dict(
        radius=15.0, measured=True, snooker=False,
        pockets=[(-16, -16), (500, -25), (1016, -16), (-16, 516), (500, 525), (1016, 516)],
        capture=[30, 24, 30, 30, 24, 30],
        rails=[(36, 0, 470, 0), (470, 0, 476, -21), (36, 0, 16, -21), (530, 0, 964, 0), (530, 0, 524, -21), (964, 0, 984, -21),
               (36, 500, 470, 500), (470, 500, 476, 521), (36, 500, 16, 521), (530, 500, 964, 500), (530, 500, 524, 521), (964, 500, 984, 521),
               (0, 36, 0, 464), (0, 36, -21, 16), (0, 464, -21, 484), (1000, 36, 1000, 464), (1000, 36, 1021, 16), (1000, 464, 1021, 484)],
        joints=[(36, 0), (470, 0), (530, 0), (964, 0), (36, 500), (470, 500), (530, 500), (964, 500), (0, 36), (0, 464), (1000, 36), (1000, 464)]),
    "snooker": dict(
        radius=12.0, measured=False, snooker=True,
        pockets=[(-14, -14), (500, -21), (1014, -14), (-14, 514), (500, 521), (1014, 514)],
        capture=[25, 20, 25, 25, 20, 25],
        rails=[(31, 0, 473, 0), (473, 0, 478, -21), (31, 0, 14, -21), (527, 0, 969, 0), (527, 0, 522, -21), (969, 0, 986, -21),
               (31, 500, 473, 500), (473, 500, 478, 521), (31, 500, 14, 521), (527, 500, 969, 500), (527, 500, 522, 521), (969, 500, 986, 521),
               (0, 31, 0, 469), (0, 31, -21, 14), (0, 469, -21, 486), (1000, 31, 1000, 469), (1000, 31, 1021, 14), (1000, 469, 1021, 486)],
        joints=[(31, 0), (473, 0), (527, 0), (969, 0), (31, 500), (473, 500), (527, 500), (969, 500), (0, 31), (0, 469), (1000, 31), (1000, 469)]),
}


LAYOUT_SEEDS = [4120361251, 387276917, 177749663, 2353484640, 3345807417, 2366824400, 2001128932, 1888123616, 1500846699, 430439815, 2275400533,
                1578930806, 739632625, 4085440042, 2993451709, 1422762592, 3254383550, 782795523, 2401745609, 1844960718, 452021264, 21581449,
                3162959683, 1648773224, 260931841, 1923044825, 226010632, 2528090685, 4042277144, 3576916120, 1761778540, 2014468692]


def _rng(state):
    while True:
        state = (state * 1664525 + 1013904223) & 0xFFFFFFFF
        yield state / 4294967296.0


def _relax(P, fixed):
    n = len(P)
    for _ in range(96):
        for i in range(n):
            for j in range(i + 1, n):
                dx, dy = P[j][0] - P[i][0], P[j][1] - P[i][1]; d = math.sqrt(dx * dx + dy * dy)
                if d >= 30.02: continue
                c = (30.02 - d) / d
                hi, hj = (0.0, 1.0) if i == fixed else (1.0, 0.0) if j == fixed else (0.5, 0.5)
                P[i][0] -= dx * c * hi; P[i][1] -= dy * c * hi; P[j][0] += dx * c * hj; P[j][1] += dy * c * hj


def rack(game="eight_ball", seed=0):
    """Opening layout: break_rack.gd / nine_ball_rules.gd / snooker_rules.gd.
    Matches use a random seed 1..2147483647 (32 distinct jittered eight-ball shapes); seed 0 is the perfect rack."""
    s3 = math.sqrt(3.0) * 0.5; rnd = lambda v: math.copysign(math.floor(abs(v) * 1000.0 + 0.5), v) / 1000.0
    if game == "eight_ball":
        order = [1, 10, 2, 3, 8, 11, 12, 4, 13, 5, 6, 14, 7, 15, 9]; r = _rng(seed & 0xFFFFFFFF); P = []
        q = _rng(LAYOUT_SEEDS[int(next(r) * 32)] if seed else 0); gap = 30.2 if seed else 30.12
        an = (next(q) - 0.5) * 0.04 if seed else 0.0
        for row in range(5):
            for c in range(row + 1):
                x, y = float(row) * gap * math.sqrt(3.0) * 0.5, (float(c) - float(row) * 0.5) * gap
                if seed and P: x += (next(q) - 0.5) * 3.0; y += (next(q) - 0.5) * 3.0
                P.append([730.0 + x * math.cos(an) - y * math.sin(an), 250.0 + x * math.sin(an) + y * math.cos(an)])
        if seed:
            _relax(P, 0); P = [[rnd(a), rnd(b)] for a, b in P]
            rem = [n for n in order if n not in (1, 8)]
            for i in range(len(rem) - 1, 0, -1):
                j = int(next(r) * (i + 1)); rem[i], rem[j] = rem[j], rem[i]
            it = iter(rem); order = [order[i] if i in (0, 4) else next(it) for i in range(15)]
            if (order[10] < 8) == (order[14] < 8):
                k = next(i for i in range(15) if i not in (0, 4, 10, 14) and (order[i] < 8) != (order[10] < 8)); order[14], order[k] = order[k], order[14]
        return [(0, 250.0, 250.0)] + [(n, x, y) for n, (x, y) in zip(order, P)]
    if game == "nine_ball":
        r = _rng(seed & 0xFFFFFFFF); o = [2, 3, 4, 5, 6, 7, 8]; P = []; gap = 30.2 if seed else 30.02
        for i in range(6, 0, -1):
            j = int(next(r) * (i + 1)); o[i], o[j] = o[j], o[i]
        for row in range(5):
            cnt = 3 - abs(2 - row)
            for c in range(cnt):
                x, y = float(row - 2) * gap * math.sqrt(3.0) / 2.0, (float(c) - float(cnt - 1) / 2.0) * gap
                if seed and len(P) != 4: x += (next(r) - 0.5) * 3.0; y += (next(r) - 0.5) * 3.0
                P.append([730.0 + x, 250.0 + y])
        if seed: _relax(P, 4); P = [[rnd(a), rnd(b)] for a, b in P]
        return [(0, 250.0, 250.0)] + [(n, x, y) for n, (x, y) in zip([1] + o[:3] + [9] + o[3:], P)]
    out = [(0, 165.0, 285.0)]; n = 1
    for r in range(5):
        for c in range(r + 1):
            out.append((n, 750.0 + 24.05 + r * 24.05 * s3, 250.0 + (c - r / 2.0) * 24.05)); n += 1
    return out + [(16, 206.5, 331.8), (17, 206.5, 168.2), (18, 206.5, 250.0), (19, 500.0, 250.0), (20, 750.0, 250.0), (21, 909.2, 250.0)]


class Ball:
    __slots__ = ("n", "x", "y", "vx", "vy", "sx", "sy", "spin", "active", "pocket", "tip",
                 "tsx", "tsy", "tvx", "tvy", "lnx", "lny")

    def __init__(self, n, x, y):
        self.n, self.x, self.y = n, f(x), f(y)
        self.vx = self.vy = self.sx = self.sy = 0.0   # velocity; surface (rolling) velocity
        self.spin = 0.0                                # side spin as surface speed R*omega_z
        self.active, self.pocket, self.tip = True, -1, False
        self.tsx = self.tsy = self.tvx = self.tvy = 0.0  # stored tip spin / velocity offset
        self.lnx = self.lny = 0.0                      # last cushion normal

    def omega(self, radius):
        """(wx, wy, wz) rad/s. s = R * omega x z_hat, matching _move_live's rotation vector."""
        return -(self.sy + self.tsy) / radius, (self.sx + self.tsx) / radius, self.spin / radius


class Tuning:
    def __init__(self, name="v2", **over):
        self.__dict__.update(_PROFILES[name]); self.__dict__.update(over); self.name = name

    # -------- power -> speed
    def shot_speed(self, power):
        x = clamp(power, 0.0, 1.0); k = self.shot_speed_knots
        if len(k) >= 2:
            n = len(k) - 1; u = x * n; i = min(n - 1, int(math.floor(u))); t = u - i
            def tan(j):
                if j <= 0: return k[1] - k[0]
                if j >= n: return k[n] - k[n - 1]
                a, b = k[j] - k[j - 1], k[j + 1] - k[j]
                return 0.0 if a * b <= 0.0 else 2.0 * a * b / (a + b)
            t2 = t * t; t3 = t2 * t
            return (2.0 * t3 - 3.0 * t2 + 1.0) * k[i] + (t3 - 2.0 * t2 + t) * tan(i) + (-2.0 * t3 + 3.0 * t2) * k[i + 1] + (t3 - t2) * tan(i + 1)
        shaped = lerp(x ** self.shot_power_curve, x, self.shot_linear_blend)
        gain = 1.0 + self.soft_shot_boost * (1.0 - smoothstep(0.0, self.soft_shot_boost_end, x))
        firm = smoothstep(self.firm_shot_power_start, max(self.firm_shot_power_start + 1e-4, self.firm_shot_power_full), x)
        return self.max_linear_velocity * shaped * gain * (1.0 + self.firm_shot_speed_boost * firm)

    def opening_strength(self, power):
        return smoothstep(self.break_power_start, self.break_power_full, power)

    def break_speed(self, power):
        top = lerp(self.break_speed_floor, self.break_max_speed, smoothstep(self.break_power_full, 1.0, power))
        return lerp(self.shot_speed(power), top, self.opening_strength(power))

    def rolling_decel(self, v):
        v = max(0.0, v)
        d = self.cloth_rolling_base_deceleration + self.cloth_rolling_speed_drag * v + self.cloth_rolling_tail_deceleration * (1.0 - smoothstep(80.0, 240.0, v))
        if self.cloth_stop_ease_rate <= 0.0: return d
        final = min(self.cloth_stop_ease_rate, self.cloth_stop_final_ease_rate)
        return min(d, v * lerp(final, self.cloth_stop_ease_rate, smoothstep(0.0, max(0.001, self.cloth_stop_blend_speed), v)))


def cue_power(raw, power_stat):
    """pool_table.gd _effective_shot_power_for: slider 0..1 and cue power stat 1..10 -> power."""
    s = int(clamp(power_stat, 1, 10))
    top = 0.8 + (s - 1) * (0.2 / 9.0)
    if s < 7: top = lerp(0.705, 0.8 + 6.0 * (0.2 / 9.0), (s - 1) / 6.0)
    return clamp(min(raw * (1.0 - 0.04 * max(0, 7 - s)), top), 0.0, 1.0)


def cue_spin(x, y, spin_stat):
    """pool_table.gd _effective_spin: UI disc offset and cue spin stat -> tip offset."""
    s = int(clamp(spin_stat, 1, 10)); m = math.hypot(x, y)
    if m > 1.0: x, y = x / m, y / m
    top = 0.5 + s * 0.05 if s >= 7 else lerp(0.5, 0.85, (s - 1) / 6.0)
    return x * top, y * top


class Table:
    def __init__(self, tuning=None, table="pool", balls=None, game="eight_ball", seed=0):
        self.t = tuning or Tuning(); g = TABLES[table]; self.g = g; self.R = g["radius"]
        self.balls = [Ball(*b) for b in (balls or rack(game, seed))]
        self.rails = g["rails"]; self.pockets = g["pockets"]; self.capture = g["capture"]; self.joints = g["joints"]
        self.elapsed = self.quiet = 0.0; self.first = -1; self.rolling = False
        self.opening = self.soft = self.follow = 0.0; self.events = []

    # ---------------------------------------------------------------- strike
    def shoot(self, angle, power, tip=(0.0, 0.0), is_break=False):
        t, c = self.t, self.balls[0]
        dx, dy = f(math.cos(angle)), f(math.sin(angle))
        if abs(dx) < 1e-7: dx = 0.0
        if abs(dy) < 1e-7: dy = 0.0
        dx, dy = normalized(dx, dy)
        tx, ty = f(tip[0]), f(tip[1]); m = length(tx, ty)
        if m > 1.0: tx, ty = f(tx / m), f(ty / m)
        into = is_break and not self.g["snooker"] and self._aims_at_ball(angle)
        speed = t.break_speed(power) if into else t.shot_speed(power)
        if speed < t.sleep_velocity_threshold: return False
        p = clamp(power, 0.0, 1.0)
        self.opening = t.opening_strength(power) if into else 0.0
        self.follow = ty; self.soft = self._soft_share(p, tx, ty)
        side, vert = self.tip_offsets(tx, ty, p)
        roll = 2.5 * vert * speed
        c.vx, c.vy = f(dx * speed), f(dy * speed)
        share = t.launch_roll * (1.0 - smoothstep(t.launch_roll_start, t.launch_roll_end, p))
        c.sx, c.sy = (f(c.vx * f(share)), f(c.vy * f(share))) if share > 0.0 else (0.0, 0.0)
        c.spin = 2.5 * side * speed
        c.tsx, c.tsy, c.tvx, c.tvy = f(dx * roll), f(dy * roll), 0.0, 0.0
        if t.draw_on_cloth and ty < 0.0:
            c.sx, c.sy = f(c.sx + c.tsx), f(c.sy + c.tsy); c.tsx = c.tsy = 0.0
        c.tip = c.tsx != 0.0 or c.tsy != 0.0
        c.lnx = c.lny = 0.0
        if t.cushion_mirror_later > 0.0:
            for b in self.balls: b.lnx = b.lny = 0.0
        self.elapsed = self.quiet = 0.0; self.first = -1; self.rolling = True; self.events = []
        return True

    def _aims_at_ball(self, angle):
        c = self.balls[0]; dx, dy = f(math.cos(angle)), f(math.sin(angle))
        for b in self.balls[1:]:
            ox, oy = f(b.x - c.x), f(b.y - c.y)
            if b.active and dot(ox, oy, dx, dy) > 0.0 and abs(cross(ox, oy, dx, dy)) < self.R * 2.0: return True
        return False

    def tip_offsets(self, tx, ty, power):
        """UI tip position -> (side, vertical) strike offsets in ball radii."""
        t, low = self.t, self.t.low_power_tip_spin
        soft = (1.0 - power) * (1.0 - power)
        cut = t.hard_spin_cut + (t.soft_spin_cut - t.hard_spin_cut) * soft
        m = math.sqrt(tx * tx + ty * ty)
        reach = clamp((m - 0.5) / 0.5, 0.0, 1.0)
        if cut < 1.0: cut = cut + (1.0 - cut) * t.spin_cut_relief * reach
        scale = t.tip_spin_scale * (low + (1.0 - low) * math.sqrt(power)) * cut
        scale = scale * (1.0 + t.high_tip_spin_boost * clamp((m - 0.85) / 0.15, 0.0, 1.0))
        scale = scale * (1.0 + t.low_power_reach_boost * reach * soft * soft)
        top = t.cue_tip_max_offset * scale
        side = tx * top * t.side_tip_scale * (1.0 + t.side_tip_ease * power * (1.0 - abs(tx)))
        return side, ty * top * (t.forward_tip_scale if ty > 0.0 else 1.0)

    def _soft_share(self, power, tx, ty):
        t = self.t; span = t.soft_spin_end - t.soft_spin_start
        if span <= 0.0: return 0.0
        x = min(1.0, max(0.0, (power - t.soft_spin_start) / span))
        m = min(1.0, math.sqrt(tx * tx + ty * ty) / 0.5)
        return (1.0 - x * x * (3.0 - 2.0 * x)) * (m * m * (3.0 - 2.0 * m))

    # ---------------------------------------------------------------- loop
    def run(self, max_seconds=40.0, on_step=None):
        while self.rolling and self.elapsed < max_seconds:
            self.step()
            if on_step: on_step(self)
        return self

    def step(self, dt=STEP):
        t = self.t; self.elapsed += dt; left = dt; n = 0
        while left > 1e-8:
            hit = self._next_contact(left)
            travel = hit[0] if hit else left
            d = f(travel)
            if travel > 0.0:
                for b in self.balls:
                    if b.active: b.x, b.y = f(b.x + f(b.vx * d)), f(b.y + f(b.vy * d))
            left = max(0.0, left - travel)
            if not hit: break
            kind = hit[1]
            if kind == "ball": self._ball_hit(hit[2], hit[3])
            elif kind == "rail": self._rail_hit(*hit[2:])
            else: self._pot(hit[2], hit[3])
            n += 1
            if n >= MAX_CONTACTS: break
        for b in self.balls:
            if b.active and (b.vx or b.vy or b.sx or b.sy or b.spin or b.tip): self._cloth(b, dt)
        z = t.sleep_velocity_threshold
        moving = any(b.active and (length(b.vx, b.vy) > z or length(b.sx, b.sy) > z) for b in self.balls)
        self.quiet = 0.0 if moving else self.quiet + dt
        if self.quiet > t.sleep_delay or self.elapsed > t.maximum_shot_seconds:
            for b in self.balls: b.vx = b.vy = b.sx = b.sy = b.spin = 0.0
            self.rolling = False

    # ---------------------------------------------------------------- cloth
    def _cloth(self, b, dt):
        t = self.t; lock = t.slip_lock_speed; drag_k = t.cloth_rolling_speed_drag
        slide = t.cloth_sliding_friction * t.gravity * t.units_per_meter
        vx, vy, sx, sy = b.vx, b.vy, b.sx, b.sy
        px, py = vx - sx, vy - sy; slip = math.sqrt(px * px + py * py)
        if slip > lock:
            grip = t.cue_contact_spin_grip + (t.soft_spin_grip - t.cue_contact_spin_grip) * self.soft if b.n == 0 and self.first >= 0 else 1.0
            total = min(slide * grip * dt * 3.5, slip); lin = total / 3.5
            ux, uy = px / slip, py / slip; drag = max(0.0, 1.0 - drag_k * dt)
            b.vx, b.vy = f((vx - ux * lin) * drag), f((vy - uy * lin) * drag)
            b.sx, b.sy = f((sx + ux * (total - lin)) * drag), f((sy + uy * (total - lin)) * drag)
        else:
            v = length(vx, vy)
            if v > 0.0:
                k = f(max(0.0, v - t.rolling_decel(v) * dt) / v)
                b.vx, b.vy = f(vx * k), f(vy * k); b.sx, b.sy = b.vx, b.vy
            else: b.sx = b.sy = 0.0
        if b.spin:
            ds = t.spin_friction_deceleration * dt
            b.spin = max(0.0, b.spin - ds) if b.spin > 0.0 else min(0.0, b.spin + ds)
        if b.tip:  # shadow ball: how the stored tip spin would have evolved
            wx, wy, ox, oy = vx + b.tvx, vy + b.tvy, sx + b.tsx, sy + b.tsy
            qx, qy = wx - ox, wy - oy; ts = math.sqrt(qx * qx + qy * qy)
            if ts > lock:
                total = min(slide * t.tip_spin_wear * dt * 3.5, ts); lin = total / 3.5
                drag = max(0.0, 1.0 - drag_k * dt); dx, dy = qx / ts, qy / ts
                ox, oy = (ox + dx * (total - lin)) * drag, (oy + dy * (total - lin)) * drag
                wx, wy = (wx - dx * lin) * drag, (wy - dy * lin) * drag
            else:
                v = math.sqrt(wx * wx + wy * wy)
                k = max(0.0, v - t.rolling_decel(v) * dt) / v if v > 0.0 else 0.0
                wx *= k; wy *= k; ox, oy = wx, wy
            b.tsx, b.tsy, b.tvx, b.tvy = f(ox - b.sx), f(oy - b.sy), f(wx - b.vx), f(wy - b.vy)
            b.tip = bool(b.tsx or b.tsy or b.tvx or b.tvy)
        z = t.sleep_velocity_threshold
        if length(b.vx, b.vy) <= z and length(b.sx, b.sy) <= z:
            b.vx = b.vy = b.sx = b.sy = b.tsx = b.tsy = b.tvx = b.tvy = 0.0; b.tip = False
            if abs(b.spin) < z: b.spin = 0.0

    @staticmethod
    def _merge_tip(b):
        if b.tip:
            b.sx, b.sy = f(b.sx + b.tsx), f(b.sy + b.tsy)
            b.tsx = b.tsy = b.tvx = b.tvy = 0.0; b.tip = False

    # ---------------------------------------------------------------- ball-ball
    def restitution(self, vn, vt):
        full = 1.0 - smoothstep(0.0, 0.12, abs(vt) / max(abs(vn), 1e-6))
        return lerp(self.t.ball_ball_restitution, 1.0, full)

    def ball_mu(self, slip):
        g = 1.0 + self.t.ball_friction_c * slip / self.t.units_per_meter / 256.0
        for _ in range(8): g *= g
        return self.t.ball_friction_a + self.t.ball_friction_b / g   # ~ a + b*exp(-c*slip_m/s)

    def _one_axis(self, slip, j):
        a = abs(slip)
        if a <= 1e-6: return 0.0
        lim = self.ball_mu(a) * j
        return -slip / 5.0 if lim * 5.0 >= a else -sign(slip) * lim

    def _ball_hit(self, a, b):
        ox, oy = f(b.x - a.x), f(b.y - a.y); d = length(ox, oy); R2 = self.R * 2.0
        if d > R2 + EPS: return
        if d < 1e-5: ox, oy, d = 1.0, 0.0, 1.0
        nx, ny = f(ox / f(d)), f(oy / f(d))
        lap = f(max(0.0, R2 - d) * 0.5)
        a.x, a.y = f(a.x - f(nx * lap)), f(a.y - f(ny * lap)); b.x, b.y = f(b.x + f(nx * lap)), f(b.y + f(ny * lap))
        if dot(f(b.vx - a.vx), f(b.vy - a.vy), nx, ny) >= 0.0: return
        cue = a if a.n == 0 else b if b.n == 0 else None
        if cue: inc = (cue.vx, cue.vy); self._merge_tip(cue)
        j = self._ball_impulse(a, b, nx, ny)
        self.events.append((self.elapsed, "ball", a.n, b.n, j))
        if cue and self.first < 0:
            self.first = b.n if a.n == 0 else a.n
            self._soft_spin(cue, *inc)

    def _ball_impulse(self, a, b, nx, ny):
        t = self.t; tx, ty = -ny, nx
        avn, avt = a.vx * nx + a.vy * ny, a.vx * tx + a.vy * ty
        bvn, bvt = b.vx * nx + b.vy * ny, b.vx * tx + b.vy * ty
        app = avn - bvn
        if app <= 0.0: return 0.0
        asn, ast = a.sx * nx + a.sy * ny, a.sx * tx + a.sy * ty
        bsn, bst = b.sx * nx + b.sy * ny, b.sx * tx + b.sy * ty
        j = app * (1.0 + self.restitution(bvn - avn, bvt - avt)) * 0.5
        k = t.ball_side_spin_transfer
        su = avt - bvt - k * (a.spin + b.spin); sv = asn + bsn; slip = math.sqrt(su * su + sv * sv)
        ju = jv = 0.0
        if slip > 1e-6:
            lim = self.ball_mu(slip) * j
            if lim * 5.0 >= slip: ju, jv = -su / 5.0, -sv / 5.0
            else: ju, jv = -su / slip * lim, -sv / slip * lim
        jo = jv
        if k <= 0.0: ju = self._one_axis(su, j); jo = self._one_axis(bsn, j)
        avn -= j; bvn += j; asn += 2.5 * jv; bsn += 2.5 * jo
        if k > 0.0: a.spin -= 2.5 * ju; b.spin -= 2.5 * ju
        # NB: ju never changes avt/bvt -> no throw in the shipped game
        a.vx, a.vy = f(nx * avn + tx * avt), f(ny * avn + ty * avt)
        b.vx, b.vy = f(nx * bvn + tx * bvt), f(ny * bvn + ty * bvt)
        a.sx, a.sy = f(nx * asn + tx * ast), f(ny * asn + ty * ast)
        b.sx, b.sy = f(nx * bsn + tx * bst), f(ny * bsn + ty * bst)
        return j

    def _soft_spin(self, b, vx, vy):
        t, share, fo = self.t, self.soft, self.follow; v = math.sqrt(vx * vx + vy * vy)
        if share <= 0.0 or v <= 1e-6: return
        dx, dy = vx / v, vy / v; along = b.sx * dx + b.sy * dy
        target = v * (1.0 + fo * (t.soft_spin_draw if fo < 0.0 else t.soft_spin_follow)); turn = 0.0
        if (fo < 0.0 and target < along) or (fo > 0.0 and target > along): turn = (target - along) * share
        keep = 1.0 - (t.soft_spin_slow - t.soft_spin_draw_ease * max(0.0, -fo)) * share
        b.sx, b.sy = f((b.sx + dx * turn) * keep), f((b.sy + dy * turn) * keep)
        b.vx, b.vy = f(b.vx * keep), f(b.vy * keep)

    # ---------------------------------------------------------------- cushion
    def _rail_hit(self, b, nx, ny, pen):
        vn = dot(b.vx, b.vy, nx, ny)
        if vn >= -1e-5: return
        self._merge_tip(b); self._cushion(b, nx, ny); b.lnx, b.lny = nx, ny
        k = f(pen + EPS); b.x, b.y = f(b.x + f(nx * k)), f(b.y + f(ny * k))
        self.events.append((self.elapsed, "rail", b.n, (nx, ny), -vn))

    @staticmethod
    def _rail_friction(vn, vt, sn, st, w, reb, mu, sq, si, co, rev):
        up = vn * si + sn; sd = vt + co * w + si * st; slip = math.sqrt(up * up + sd * sd)
        if slip <= 1e-6: return 0.0, 0.0
        lim = mu * reb / co; gu, gs = -up / 3.5, -sd / 3.5
        if lim * 3.5 >= slip: return gu, gs
        ju, js = -up / slip * lim, -sd / slip * lim
        if co * w * (vt + si * st) > 0.0:
            k = math.sqrt(sq) * rev; ju += (gu - ju) * k; js += (gs - js) * k
        return ju, js

    def _cushion(self, b, nx, ny):
        t, op = self.t, self.opening; tx, ty = -ny, nx; D = 180.0 / math.pi
        vn = b.vx * nx + b.vy * ny
        if vn >= 0.0: return
        vt = b.vx * tx + b.vy * ty; sn = b.sx * nx + b.sy * ny; st = b.sx * tx + b.sy * ty
        roll_in, w = sn, b.spin; si = t.cushion_contact_sine; co = math.sqrt(1.0 - si * si)
        off = min(abs(nx), abs(ny)); straight = 1.0 - smoothstep(0.0, 0.03, off)  # 1 on long faces, 0 on jaws
        fast = t.physical_cushion_restitution
        short = 1.0 - min(1.0, -vn / (t.cushion_restitution_peak_speed * t.units_per_meter))
        e = fast - (fast - t.cushion_restitution_slow) * short * short
        e *= 1.0 + (t.pocket_facing_restitution - 1.0) * smoothstep(0.0, 0.2, off)
        reb = -(1.0 + e) * vn; sq = vn * vn / (vn * vn + vt * vt)
        mu = t.physical_cushion_friction * (0.198 + 0.802 * sq); rev = t.cushion_reverse_grip
        ju, js = self._rail_friction(vn, vt, sn, st, w, reb, mu, sq, si, co, rev)
        vni, vti = vn, vt; vn += reb + ju * si; vt += js
        mir = 0.0
        if t.cushion_mirror_speed_full > 0.0:
            mir = smoothstep(t.cushion_mirror_speed_start, t.cushion_mirror_speed_full, math.sqrt(vni * vni + vti * vti)) * (1.0 - smoothstep(t.cushion_mirror_angle_start, t.cushion_mirror_angle_end, math.atan2(abs(vti), -vni) * 180.0 / math.pi)) * (1.0 - op)
        later = dot(b.lnx, b.lny, b.lnx, b.lny) > 0.5
        if t.cushion_mirror_later > 0.0 and later: mir = max(mir, t.cushion_mirror_later * (1.0 - op))
        keep_a = (t.cushion_angle_keep + (1.0 - t.cushion_angle_keep) * mir) * straight
        if keep_a > 0.0:
            pu, ps = self._rail_friction(vni, vti, sn, st, 0.0, reb, mu, sq, si, co, rev)
            pn, pt = vni + reb + pu * si, vti + ps
            pl, il = math.sqrt(pn * pn + pt * pt), math.sqrt(vni * vni + vti * vti)
            if pl > 1e-6 and il > 1e-6:
                un, ut = pn / pl, pt / pl
                dn, d_t = un + keep_a * (-vni / il - un), ut + keep_a * (vti / il - ut)
                dl = math.sqrt(dn * dn + d_t * d_t); dn /= dl; d_t /= dl
                c, s = un * dn + ut * d_t, un * d_t - ut * dn; old = vt
                vn, vt = vn * c - vt * s, vn * s + vt * c; st += vt - old
        sn += 2.5 * ju; st += 2.5 * js * si
        ho = t.cushion_bed_roll_head_on
        k = 1.0 + (t.cushion_bed_roll_retention - 1.0) * (ho + (1.0 - ho) * math.sqrt(1.0 - sq))
        sn = vn + (sn - vn) * k
        if mir > 0.0 and keep_a > 0.0:
            p2 = vn * vn + vt * vt
            if p2 > 1e-6:
                al = (sn * vn + st * vt) / p2; sn += (al * vn - sn) * keep_a; st += (al * vt - st) * keep_a
        face = off < 0.03; itan = abs(vti) / max(-vni, 1e-6); sg = sign(vti)
        if vn > 0.0 and itan > 0.05 and face:
            fl = sg * vn * itan * 0.25
            if (vt - fl) * sg < 0.0: st += fl - vt; vt = fl
            if (st - vt) * sg < 0.0: st = vt
        cap = t.later_rail_english_degrees
        if cap >= 0.0 and b.n == 0 and later and vn > 0.0 and face:
            q = sg if abs(vti) > 1e-6 else sign(vt)
            if q:
                mi, out = math.atan2(abs(vti), -vni), math.atan2(vt * q, vn); cr = cap * math.pi / 180.0
                want = clamp(out, max(0.0, mi - cr), mi + cr)
                if want != out:
                    p = math.sqrt(vn * vn + vt * vt); nv = q * p * math.sin(want); vn = p * math.cos(want); st += nv - vt; vt = nv
        ex = t.cushion_exit_floor_degrees
        if ex >= 0.0 and vn > 0.0 and face and abs(vti) > 1e-6:
            p = math.sqrt(vn * vn + vt * vt); going = math.atan2(abs(vti), -vni); r = 0.0
            if b.n == 0 and not later: r = min(1.0, max(0.0, w * sg / math.sqrt(vni * vni + vti * vti) / 0.3))
            if r <= 0.0 or abs(vti) > -vni * 0.05:
                least = going - ex * math.pi / 180.0 * r
                if math.atan2(vt * sg, vn) < least:
                    nv = sg * p * math.sin(least); vn = p * math.cos(least); st += nv - vt; vt = nv
        wd = t.cushion_wide_exit_degrees
        if wd > 0.0 and vn > 0.0 and face and abs(vti) > 1e-6:
            inc, w0 = math.atan2(abs(vti), -vni), 35.0 * math.pi / 180.0
            if inc > w0:
                sh = (inc - w0) / (math.pi * 0.5 - w0); out = math.atan2(vt * sg, vn)
                if out > 0.0:
                    op_ = min(out + wd * math.pi / 180.0 * sh * math.sqrt(sh), max(out, 86.0 * math.pi / 180.0))
                    if op_ > out:
                        p = math.sqrt(vn * vn + vt * vt); nv = sg * p * math.sin(op_); vn = p * math.cos(op_); st += nv - vt; vt = nv
        o2, i2 = vn * vn + vt * vt, vni * vni + vti * vti
        if o2 > i2 and o2 > 0.0:
            s = math.sqrt(i2 / o2); vn *= s; vt *= s; sn *= s; st *= s; o2 = i2
        r2 = sn * sn + st * st
        if r2 > o2:
            s = math.sqrt(o2 / r2); sn *= s; st *= s
        wo = w + 2.5 * js * co * t.cushion_spin_pickup
        hl = t.cushion_hard_loss * (1.0 - op)
        if hl > 0.0:
            a0, r0 = t.cushion_hard_loss_start, t.cushion_hard_loss_roll
            hd = min(1.0, max(0.0, (-vni - a0) / (t.cushion_hard_loss_full - a0)))
            ro = min(1.0, max(0.0, (roll_in / vni - r0) / (1.0 - r0)))
            p = 1.0 - hl * hd * (2.0 - hd) * ro * sq * sq * straight
            vn *= p; vt *= p; sn *= p; st *= p; wo *= p
        if t.cushion_pace_gain > 0.0:
            l2 = vn * vn + vt * vt
            if l2 > 0.0:
                p = min(1.0 + t.cushion_pace_gain * straight, math.sqrt(i2 / l2))
                if p > 1.0: vn *= p; vt *= p; sn *= p; st *= p; wo *= p
        if b.n == 0: wo *= t.cushion_spin_keep
        b.spin = wo
        b.vx, b.vy = f(nx * vn + tx * vt), f(ny * vn + ty * vt); b.sx, b.sy = f(nx * sn + tx * st), f(ny * sn + ty * st)

    # ---------------------------------------------------------------- pockets
    def _pot(self, b, i):
        b.active, b.pocket = False, i
        b.vx = b.vy = b.sx = b.sy = b.spin = 0.0
        self.events.append((self.elapsed, "pocket", b.n, i, 0.0))

    # ---------------------------------------------------------------- continuous collision search
    @staticmethod
    def ray_circle(x, y, dx, dy, cx, cy, r):
        ox, oy = f(cx - x), f(cy - y); pr = dot(ox, oy, dx, dy); sq = dot(ox, oy, ox, oy)
        if sq <= r * r + 1e-5: return 0.0 if pr > 1e-6 or sq < r * r - EPS else -1.0
        if pr <= 0.0: return -1.0
        pe = cross(ox, oy, dx, dy)
        if abs(pe) >= r - EPS * 0.1: return -1.0
        return max(0.0, pr - math.sqrt(max(0.0, r * r - pe * pe)))

    def _sweep(self, x, y, dx, dy, rail, far):
        ax, ay, bx, by = rail; sx, sy = f(bx - ax), f(by - ay); L = length(sx, sy)
        tx, ty = f(sx / L), f(sy / L); nx, ny = -ty, tx; ap = dot(dx, dy, nx, ny); best, res = far, None; R = self.R
        if abs(ap) <= 1e-6: return None
        ox, oy = f(x - ax), f(y - ay); base = dot(ox, oy, nx, ny)
        for s in (-1.0, 1.0):
            fx, fy = nx * s, ny * s
            if dot(dx, dy, fx, fy) >= -1e-6: continue
            sg = base * s; di = (R * s - base) / ap
            pen = max(0.0, R - sg) if di < 0.0 and sg >= 0.0 else 0.0
            if (di < -EPS and pen <= 0.0) or di > best: continue
            di = max(0.0, di); k = f(di)
            al = dot(f(f(x + f(dx * k)) - ax), f(f(y + f(dy * k)) - ay), tx, ty)
            if 0.0 <= al <= L: best = di; res = (k, fx, fy, pen)  # Vector4 in the game: 32-bit distance
        return res

    def _joint_normal(self, jx, jy, px, py, dx, dy):
        rx, ry = normalized(f(px - jx), f(py - jy))
        if self.g["snooker"]: return rx, ry
        meas = self.g["measured"]; mouth = 30.0 if meas else 38.0
        if (jy != 0.0 and jy != H) or (jx != 500.0 - mouth and jx != 500.0 + mouth): return rx, ry
        side = 1.0 if jx < W * 0.5 else -1.0
        if (px - jx) * side <= 0.0: return rx, ry
        ux, uy = normalized((21.0 if meas else 16.0) * side, (6.0 if meas else 10.0) * (1.0 if jy == 0.0 else -1.0))
        inner = self.R - EPS; qx, qy = f(px - jx), f(py - jy)
        if dot(qx, qy, qx, qy) < inner * inner and dot(dx, dy, ux, uy) >= 0.0: return 0.0, 0.0
        return (rx, ry) if dot(dx, dy, rx, ry) < -1e-6 else (0.0, 0.0)

    def _next_contact(self, left):
        R, best, hit = self.R, left, None; far = max(R, self.t.pocket_radius)
        for b in self.balls:
            if not b.active: continue
            v = length(b.vx, b.vy)
            if v <= 1e-5: continue
            m = far + v * best + EPS
            if m < b.x < W - m and m < b.y < H - m: continue
            dx, dy = f(b.vx / v), f(b.vy / v)
            for i, (px, py) in enumerate(self.pockets):
                r = self.capture[i]; q = r + v * best + 1.0
                if (px - b.x) ** 2 + (py - b.y) ** 2 > q * q: continue
                d = self.ray_circle(b.x, b.y, dx, dy, px, py, r)
                if d >= 0.0 and d / v < best - 1e-7: best = d / v; hit = (best, "pocket", b, i)
            for rl in self.rails:
                k = f(v * best); ex, ey = f(b.x + f(dx * k)), f(b.y + f(dy * k))
                if max(b.x, ex) < min(rl[0], rl[2]) - R or min(b.x, ex) > max(rl[0], rl[2]) + R or max(b.y, ey) < min(rl[1], rl[3]) - R or min(b.y, ey) > max(rl[1], rl[3]) + R: continue
                c = self._sweep(b.x, b.y, dx, dy, rl, v * best)
                if c and c[0] / v < best - 1e-7: best = c[0] / v; hit = (best, "rail", b, c[1], c[2], f(c[3]))
            for jx, jy in self.joints:
                q = R + v * best + 1.0
                if (jx - b.x) ** 2 + (jy - b.y) ** 2 > q * q: continue
                d = self.ray_circle(b.x, b.y, dx, dy, jx, jy, R)
                if d >= 0.0 and d / v < best - 1e-7:
                    ox, oy = f(b.x - jx), f(b.y - jy)
                    if dot(b.lnx, b.lny, b.lnx, b.lny) > 0.5 and dot(ox, oy, ox, oy) <= (R + 2 * EPS) ** 2 and dot(dx, dy, b.lnx, b.lny) >= -1e-6: continue
                    k = f(d); px, py = f(b.x + f(dx * k)), f(b.y + f(dy * k))
                    nx, ny = self._joint_normal(jx, jy, px, py, dx, dy)
                    if dot(nx, ny, dx, dy) < -1e-6:
                        pen = max(0.0, R - dot(f(px - jx), f(py - jy), nx, ny)); best = d / v; hit = (best, "rail", b, nx, ny, pen)
        n = len(self.balls); D = 2.0 * R
        for i, a in enumerate(self.balls):
            if not a.active: continue
            am = a.vx != 0.0 or a.vy != 0.0
            for j in range(i + 1, n):
                b = self.balls[j]
                if not b.active or not (am or b.vx != 0.0 or b.vy != 0.0): continue
                rx, ry = f(a.vx - b.vx), f(a.vy - b.vy)
                if dot(rx, ry, rx, ry) <= 1e-10: continue
                ox, oy = f(b.x - a.x), f(b.y - a.y)
                if abs(ox) > D + EPS + abs(rx) * best or abs(oy) > D + EPS + abs(ry) * best: continue
                rs = length(rx, ry)
                if rs <= 1e-5 or dot(ox, oy, rx, ry) <= 1e-5: continue
                q = D + rs * best + EPS
                if dot(ox, oy, ox, oy) > q * q: continue
                d = self.ray_circle(a.x, a.y, f(rx / rs), f(ry / rs), b.x, b.y, D)
                if d >= 0.0 and d / rs < best - 1e-7: best = d / rs; hit = (best, "ball", a, b)
        return hit
