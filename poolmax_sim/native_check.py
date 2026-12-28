"""Run the shipped ARM64 solver (libpoolnative.so, PoolSolver step function at 0x53ad0) in the
Unicorn emulator and compare it, step by step, with poolmax_physics.py.
usage: native_check.py <libpoolnative.so> <profile> <shots> <seed> [pool|snooker]"""
import sys, os, struct, math, random, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from poolmax_physics import *
from unicorn import *
from unicorn.arm64_const import *
from unicorn.unicorn_const import *
STEP_FN = 0x53ad0; BASE = 0; HEAP = 0x10000000; STACK = 0x20000000; STOP = 0x30000000
S = HEAP; BALLS = HEAP + 0x2000; VEC = HEAP + 0x8000
APPEND, CLEAR = 0x90804, 0x909c0


class Native:
    def __init__(self, path):
        d = open(path, "rb").read(); u = self.u = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        u.mem_map(0, 0x200000)
        phoff, = struct.unpack_from("<Q", d, 32); n, = struct.unpack_from("<H", d, 56)
        for i in range(n):
            ty, fl, off, va, pa, fs, ms, al = struct.unpack_from("<IIQQQQQQ", d, phoff + 56 * i)
            if ty == 1: u.mem_write(va, d[off:off + fs])
        u.mem_map(HEAP, 0x1000000); u.mem_map(STACK, 0x100000); u.mem_map(STOP, 0x1000)
        self.top = HEAP + 0x100000; self.events = []; ret = struct.pack("<I", 0xD65F03C0)
        self.imp = {0xd40c0: self.nop, 0xd4210: self.new, 0xd41c0: self.copy, 0xd4250: self.copy, 0xd4220: self.set,
                    0xd42d0: self.atan2, 0xd42e0: self.sincos, 0xd43b0: self.sin, APPEND: self.append, CLEAR: self.nop}
        for a in range(0xd4070, 0xd4410, 16): u.mem_write(a, ret)
        for a in self.imp: u.mem_write(a, ret); u.hook_add(UC_HOOK_CODE, self.hook, begin=a, end=a)
        self.unknown = collections.Counter()
        u.hook_add(UC_HOOK_CODE, self.other, begin=0xd4070, end=0xd4410)
        u.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
    r = lambda s, i: s.u.reg_read(UC_ARM64_REG_X0 + i)
    def d(s, i): return struct.unpack("<d", struct.pack("<Q", s.u.reg_read(UC_ARM64_REG_D0 + i)))[0]
    def sd(s, i, v): s.u.reg_write(UC_ARM64_REG_D0 + i, struct.unpack("<Q", struct.pack("<d", v))[0])
    def hook(s, u, a, *_): s.imp[a]()
    def other(s, u, a, *_):
        if a not in s.imp: s.unknown[hex(a)] += 1
    def nop(s): pass
    def new(s):
        n = (s.r(0) + 31) & ~15
        if s.top + n > HEAP + 0xF00000: raise MemoryError
        s.u.reg_write(UC_ARM64_REG_X0, s.top); s.top += n
    def copy(s):
        if s.r(2): s.u.mem_write(s.r(0), bytes(s.u.mem_read(s.r(1), s.r(2))))
    def set(s):
        if s.r(2): s.u.mem_write(s.r(0), bytes([s.r(1) & 255]) * s.r(2))
    def atan2(s): s.sd(0, math.atan2(s.d(0), s.d(1)))
    def sin(s): s.sd(0, math.sin(s.d(0)))
    def sincos(s):
        v = s.d(0); s.u.mem_write(s.r(0), struct.pack("<d", math.sin(v))); s.u.mem_write(s.r(1), struct.pack("<d", math.cos(v)))
    def append(s): s.events.append(s.d(0))

    def load(s, T):
        w = s.u.mem_write; t = T.t; w(S, bytes(0x1000)); s.events = []; s.top = HEAP + 0x100000
        def D(o, v): w(S + o, struct.pack("<d", v))
        def vec(o, blob, k):
            a = VEC + k * 0x800; w(a, blob); w(S + o, struct.pack("<QQQ", a, a + len(blob), a + len(blob)))
        ff = lambda L: b"".join(struct.pack("<ff", *p) for p in L); dd = lambda L: b"".join(struct.pack("<d", v) for v in L)
        vec(0x10, ff(T.pockets), 0); vec(0x28, dd(T.capture), 1)
        vec(0x40, ff([r[:2] for r in T.rails]), 2); vec(0x58, ff([r[2:] for r in T.rails]), 3)
        vec(0x70, dd([v for r in T.rails for v in (min(r[0], r[2]), max(r[0], r[2]), min(r[1], r[3]), max(r[1], r[3]))]), 4)
        vec(0x88, ff(T.joints), 5)
        w(S + 0xa0, bytes([T.g["snooker"], T.g["measured"]])); D(0xa8, T.R); w(S + 0xb8, struct.pack("<ii", -1, -1))
        slide = t.cloth_sliding_friction * t.gravity * t.units_per_meter
        n = {0x110: "slip_lock_speed", 0x118: "cloth_rolling_speed_drag", 0x120: "sleep_velocity_threshold", 0x130: "spin_friction_deceleration",
             0x140: "cue_contact_spin_grip", 0x148: "soft_spin_slow", 0x150: "soft_spin_draw_ease", 0x158: "soft_spin_draw", 0x160: "soft_spin_follow", 0x168: "soft_spin_grip",
             0x170: "cushion_hard_loss", 0x178: "cushion_hard_loss_start", 0x180: "cushion_hard_loss_full", 0x188: "cushion_hard_loss_roll", 0x190: "cushion_pace_gain",
             0x1b0: "cloth_rolling_base_deceleration", 0x1b8: "cloth_rolling_tail_deceleration", 0x1c0: "cloth_stop_ease_rate", 0x1c8: "cloth_stop_final_ease_rate", 0x1d0: "cloth_stop_blend_speed",
             0x1d8: "cloth_progressive_deceleration", 0x1e0: "cloth_progressive_seconds", 0x1f0: "sleep_delay", 0x1f8: "maximum_shot_seconds", 0x200: "pocket_radius",
             0x208: "ball_ball_restitution", 0x210: "ball_friction_a", 0x218: "ball_friction_b", 0x220: "ball_friction_c", 0x228: "units_per_meter", 0x230: "cushion_contact_sine",
             0x238: "physical_cushion_restitution", 0x240: "cushion_restitution_peak_speed", 0x248: "cushion_restitution_slow", 0x250: "pocket_facing_restitution",
             0x258: "cushion_bed_roll_retention", 0x260: "cushion_bed_roll_head_on", 0x268: "cushion_angle_keep", 0x270: "cushion_mirror_speed_start", 0x278: "cushion_mirror_speed_full",
             0x280: "cushion_mirror_angle_start", 0x288: "cushion_mirror_angle_end", 0x290: "cushion_mirror_later", 0x298: "cushion_reverse_grip", 0x2a0: "later_rail_english_degrees",
             0x2a8: "cushion_wide_exit_degrees", 0x2b0: "cushion_exit_floor_degrees", 0x2b8: "ball_side_spin_transfer", 0x2c8: "cushion_spin_pickup", 0x2d0: "cushion_spin_keep", 0x2d8: "physical_cushion_friction"}
        for o, k in n.items(): D(o, getattr(t, k))
        D(0x128, slide); D(0x138, slide * t.tip_spin_wear); D(0x198, T.opening); D(0x1a0, T.soft); D(0x1a8, T.follow)
        w(S + 0x320, struct.pack("<i", T.first)); s.n = len(T.balls)
        w(S + 0x2e0, struct.pack("<QQQ", BALLS, BALLS + 0xd0 * s.n, BALLS + 0xd0 * s.n))
        for i, b in enumerate(T.balls):
            r = bytearray(0xd0); P = lambda f, o, *v: struct.pack_into("<" + f, r, o, *v)
            P("i", 8, b.n); P("ffff", 0xc, b.x, b.y, b.vx, b.vy); r[0x1c] = b.active; P("i", 0x28, -1); P("d", 0x38, 0.3)
            P("ffd", 0x48, b.sx, b.sy, b.spin); r[0x68] = b.tip; P("ffff", 0x6c, b.tsx, b.tsy, b.tvx, b.tvy); P("ff", 0x98, b.lnx, b.lny); P("ffff", 0xa0, 0, 0, 0, 1)
            w(BALLS + 0xd0 * i, bytes(r))

    def step(s, dt=STEP):
        u = s.u; s.sd(0, dt); u.reg_write(UC_ARM64_REG_X0, S); u.reg_write(UC_ARM64_REG_X1, 1)
        u.reg_write(UC_ARM64_REG_SP, STACK + 0xF0000); u.reg_write(UC_ARM64_REG_LR, STOP)
        u.emu_start(STEP_FN, STOP); return u.reg_read(UC_ARM64_REG_X0) & 1

    def state(s):
        m = bytes(s.u.mem_read(BALLS, 0xd0 * s.n)); o = []
        for i in range(s.n):
            q = 0xd0 * i; x, y, vx, vy = struct.unpack_from("<ffff", m, q + 0xc); sx, sy, w = struct.unpack_from("<ffd", m, q + 0x48)
            o.append((bool(m[q + 0x1c]), x, y, vx, vy, sx, sy, w))
        return o


def port_state(T): return [(b.active, b.x, b.y, b.vx, b.vy, b.sx, b.sy, b.spin) for b in T.balls]


def random_table(rng, prof, table):
    t = Tuning(prof); mode = rng.random(); game = "snooker" if table == "snooker" else rng.choice(["eight_ball", "nine_ball"])
    if mode < float(os.environ.get("BREAKS", 0.25)): return Table(t, table, game=game, seed=rng.randrange(1, 2**31)), True
    R = TABLES[table]["radius"]; pts = []; n = rng.choice([1, 2, 4, 9, 16]); 
    while len(pts) < n:
        x, y = rng.uniform(R + 2, W - R - 2), rng.uniform(R + 2, H - R - 2)
        if all((x - a) ** 2 + (y - b) ** 2 > (2 * R + 1) ** 2 for a, b in pts): pts.append((x, y))
    return Table(t, table, [(i, *p) for i, p in enumerate(pts)]), False


if __name__ == "__main__":
    lib, prof, shots, seed = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]); table = sys.argv[5] if len(sys.argv) > 5 else "pool"
    N = Native(lib); rng = random.Random(seed); exact = steps = 0; worst = [0, 0, 0]; ev = collections.Counter(); bad = []
    for k in range(shots):
        T, brk = random_table(rng, prof, table)
        ang = rng.uniform(-.03, .03) if brk else rng.uniform(-math.pi, math.pi); p = rng.uniform(.6, 1) if brk else rng.uniform(.03, 1)
        r, q = math.sqrt(rng.random()), rng.uniform(-math.pi, math.pi); tip = (0, 0) if rng.random() < .15 else (r * math.cos(q), r * math.sin(q))
        if not T.shoot(ang, p, tip, brk): continue
        N.load(T); same = True; n = 0
        while T.rolling and n < 8000:
            T.step(); done = N.step(); n += 1; a, b = port_state(T), N.state()
            if a != b:
                same = False; worst[0] = max(worst[0], max(math.hypot(x[1] - y[1], x[2] - y[2]) for x, y in zip(a, b) if x[0] or y[0]))
                bad.append((k, n, T.events[-1:] , [(i, x, y) for i, (x, y) in enumerate(zip(a, b)) if x != y][:1])); break
            if bool(done) == T.rolling: same = False; bad.append((k, n, "end flag", done, T.rolling)); break
        exact += same; steps += n; ev.update(e[1] for e in T.events)
    print(f"{table:7} {prof:18} shots {shots:3} bit-exact {exact:3} steps {steps:6} contacts {dict(ev)} unknown calls {dict(N.unknown)}")
    for b in bad[:3]: print("   first difference:", b)
