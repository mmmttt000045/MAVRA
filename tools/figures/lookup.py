"""Fig. 5, the consistency scorer of semantic lookup (Section 4.2), single column.

Glyph-first drawing of the network: few words, the structures drawn. Alias cache, recall, routing and the
catalog-driven training stay in the Section 4.2 text.

(a) the pair input for the walkthrough request and candidate m_i = D01: the request bubble (q), the D01 card
    (header = text(m_i), chips = its attributes A_i), the peer cards of P(m_i) with only the attribute where each
    differs (Delta(m_i), amber); coloured arrows drop each part into its tokens of
    [CLS] q [SEP] text(m_i) A_i Delta(m_i) [SEP];
(b) the cross-encoder s_theta, only the modules bge-reranker-base (XLM-RoBERTa base, num_labels=1) has: token +
    position embedding; 12 post-LN encoder layers, with one layer opened (multi-head self-attention with 12 heads,
    Add & LN, 768-3072-768 feed-forward, Add & LN, residual paths); the classification head on h_[CLS]
    (dense W_p + tanh, linear w_o -> logit z_{theta_l}), a sigmoid per seed and the mean over the 3 seeds,
    scoring every recalled candidate with its own pair.

Values: tools/lookup/ and exp/semantic-lookup/ (bge-reranker-base, 3 seeds, rendered definition = text | attributes | peer
differences, max_len 384); recall cosines and scores of the walkthrough request in RECALL.
Drawn at print size (84.6 mm wide, placed at 0.98 columnwidth) while keeping rendered height <= 202.3 pt.
"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import style  # noqa: E402
from vecfig import PT, measure  # noqa: E402

NAME = 'lookup'
LANGS = ('en',)
W = style.COLUMN

# Placed at 0.98 \columnwidth (241.1475 pt); sizes below are exact printed point sizes.
K = 0.98 * 241.1475 * 25.4 / 72 / W


def P(pt):
    return pt / K


TITLE, F, SUB, MATH_F = P(8.6), P(7.7), P(7.3), P(8.0)

# High-contrast, print-legible palette (eliminates low-contrast pale greys).
INK, SUB_INK, WHITE = '#181C20', '#343C45', '#FFFFFF'
PANEL, PANEL_EDGE = '#F6F7FA', '#8A94A0'
PLATE_EDGE, CARD_EDGE, BOX_EDGE, CONN = '#46505C', '#687380', '#4A5664', '#2F3946'

# Four distinct, high-contrast segment hues: q (midnight navy), text (deep teal), A_i (cerulean blue), Delta (amber).
ACC, ACC_DK, ACC_PALE, NAVY_EDGE = '#193763', '#112647', '#E4ECF8', '#7A95BC'
TXT, TXT_DK, TXT_PALE = '#1F6963', '#13423E', '#DAF0EE'
ATTR, ATTR_DK, ATTR_PALE = '#2E72C4', '#1A4680', '#D9E8FA'
AMBER, AMBER_DK, AMBER_PALE, AMBER_DIV = '#B55E10', '#6E3603', '#FDEBD2', '#D49A62'
SEP_FILL = '#4A5564'
RED, RED_PALE = '#942B2B', '#FDF1F1'

RECALL = (('D07', .504, 0.0), ('D01', .499, 1.0), ('D02', .493, 1.0), ('D04', .470, 0.0),
          ('D08', .470, 0.0), ('D06', .461, 0.0), ('D22', .453, 0.0), ('D12', .450, 0.0))
PEERS = (('D02', 'before coupons'), ('D11', 'Electronics'), ('D12', 'Women’s'))
SEG_COLOR = {'cls': INK, 'q': ACC, 'sep': SEP_FILL, 'txt': TXT, 'A': ATTR, 'D': AMBER}
SEG_DARK = {'cls': INK, 'q': ACC_DK, 'sep': '#2F3742', 'txt': TXT_DK, 'A': ATTR_DK, 'D': AMBER_DK}

# Vertical layout (mm): W=84.6, H=72.4 -> at 0.98\columnwidth prints at 202.24 pt (<= 202.30 pt prior height).
GAP = 1.15
YA, HA = .35, 21.15
YB = YA + HA + GAP
HB = 49.40
H = YB + HB + .35


def bl(yc, size):
    """Baseline that centres capitals on yc."""
    return yc + .34 * size * PT


def tint(hexc, k):
    """Mix a colour with white; k = 0 keeps it, k = 1 is white."""
    r, g, b = (int(hexc[i:i + 2], 16) for i in (1, 3, 5))
    return '#%02X%02X%02X' % tuple(round(v + (255 - v) * k) for v in (r, g, b))


def draw(s, lang):
    def text(x, yc, label, size=F, color=INK, wt='sans', align='left', width=None, dy=0.0):
        return s.text(x, bl(yc + dy, size), label, size, color, wt, align, width)

    def head_wide(x, y, angle, fill, length):
        ux, uy = math.cos(angle), math.sin(angle)
        half = .50 * length
        pts = [(x, y),
               (x - length * ux - half * uy, y - length * uy + half * ux),
               (x - .75 * length * ux, y - .75 * length * uy),
               (x - length * ux + half * uy, y - length * uy - half * ux)]
        s.poly(pts, fill, None)

    def arrow(points, color=ACC, sw=.27, dash=None, heads='end', length=.95, radius=.5):
        pts = [tuple(map(float, p)) for p in points]
        body = list(pts)
        if heads in ('end', 'both'):
            seg = math.hypot(pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1])
            d = min(.72 * length, .48 * seg)
            body[-1] = (pts[-1][0] + (pts[-2][0] - pts[-1][0]) * d / seg,
                        pts[-1][1] + (pts[-2][1] - pts[-1][1]) * d / seg)
        if heads in ('start', 'both'):
            seg = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
            d = min(.72 * length, .48 * seg)
            body[0] = (pts[0][0] + (pts[1][0] - pts[0][0]) * d / seg,
                       pts[0][1] + (pts[1][1] - pts[0][1]) * d / seg)
        c = s.c
        c.saveState()
        s._style(None, color, sw, dash)
        p = c.beginPath()
        p.moveTo(*s._xy(*body[0]))
        for i in range(1, len(body) - 1):
            (ax, ay), (bx, by), (cx, cy) = body[i - 1], body[i], body[i + 1]
            la, lb = math.hypot(bx - ax, by - ay), math.hypot(cx - bx, cy - by)
            r = min(radius, la / 2, lb / 2)
            ix, iy = bx + (ax - bx) * r / la, by + (ay - by) * r / la
            ox, oy = bx + (cx - bx) * r / lb, by + (cy - by) * r / lb
            p.lineTo(*s._xy(ix, iy))
            p.curveTo(*s._xy(ix + (bx - ix) * .5523, iy + (by - iy) * .5523),
                      *s._xy(ox + (bx - ox) * .5523, oy + (by - oy) * .5523),
                      *s._xy(ox, oy))
        p.lineTo(*s._xy(*body[-1]))
        c.drawPath(p, fill=0, stroke=1)
        c.restoreState()
        if heads in ('end', 'both'):
            (ax, ay), (bx, by) = pts[-2], pts[-1]
            head_wide(bx, by, math.atan2(by - ay, bx - ax), color, length)
        if heads in ('start', 'both'):
            (ax, ay), (bx, by) = pts[1], pts[0]
            head_wide(bx, by, math.atan2(by - ay, bx - ax), color, length)

    def panel(y, h, title, note=None):
        s.rect(L, y, R - L, h, PANEL, PANEL_EDGE, .22, r=.9)
        text(L + 1.0, y + 2.0, title, TITLE, INK, 'bold')
        if note:
            text(R - 1.0, y + 2.0, note, SUB, SUB_INK, align='right')

    def chip(x, yc, label, fill, edge, ink, wt='sans', h=2.65, pad=.65, size=F, sw=.22, dy=0.0):
        w = measure(label, size, wt) + 2 * pad
        s.rect(x, yc - h / 2, w, h, fill, edge, sw if edge else 0, r=.5)
        text(x + w / 2, yc, label, size, ink, wt, 'center', dy=dy)
        return w

    def person(x, yc, c='#3D4F66'):
        s.circle(x, yc - .82, .78, c)
        s.rect(x - 1.18, yc + .12, 2.36, 1.4, c, None, r=.65)

    L, R = .6, W - .6
    X0, X1 = L + 1.0, R - 1.0

    # ================= (a) the pair input =================
    panel(YA, HA, '(a) Pair input', 'rendered from $\\mathcal{M}$ at query time')
    ya = YA + 8.95

    # Request bubble q
    person(X0 + 1.15, ya)
    l1, l2 = 'in-store sales', 'in Mar. 2026?'
    bw = max(measure(l1, F), measure(l2, F), 15.9) + 2.3
    bx, bh = X0 + 3.05, 6.6
    s.rect(bx, ya - bh / 2, bw, bh, WHITE, ACC, .28, r=1.35)
    s.poly([(bx + .12, ya - .48), (bx - .95, ya + .1), (bx + .12, ya + .64)], WHITE, None)
    s.line(bx - .95, ya + .1, bx, ya - .50, ACC, .28)
    s.line(bx - .95, ya + .1, bx, ya + .66, ACC, .28)
    text(bx + bw / 2, ya - 1.40, l1, F, ACC_DK, align='center')
    text(bx + bw / 2, ya + 1.42, l2, F, ACC_DK, align='center')

    # Candidate card m_i = D01: header = text(m_i) (teal-tinted), chips = A_i (cerulean-blue)
    cx = bx + bw + 1.85
    head_w = measure('`D01`', F, 'bold') + 1.3 + .65 + measure('store revenue', F, 'bold')
    cw = max(head_w, measure('after coupons', F, 'bold') + 1.3) + 1.65
    ch = 9.8
    cy0 = ya - ch / 2
    s.rect(cx, cy0, cw, ch, WHITE, ACC, .28, r=.7)
    s.rect(cx + .14, cy0 + .14, cw - .28, 3.15, TXT_PALE, None, r=.55)
    s.rect(cx + .14, cy0 + 1.65, cw - .28, 1.64, TXT_PALE, None)
    s.line(cx + .14, cy0 + 3.3, cx + cw - .14, cy0 + 3.3, '#8FBAB6', .18)
    hy = cy0 + 1.72
    w_id = chip(cx + .8, hy, '`D01`', ACC, None, WHITE, 'bold', h=2.3, pad=.62)
    text(cx + .8 + w_id + .65, hy, 'store revenue', F, TXT_DK, 'bold')
    chip(cx + .8, cy0 + 4.95, 'after coupons', ATTR_PALE, ATTR, ATTR_DK, 'bold', h=2.65, pad=.65, sw=.23, dy=-.10)
    chip(cx + .8, cy0 + 7.95, 'all items', ATTR_PALE, ATTR, ATTR_DK, 'bold', h=2.65, pad=.65, sw=.23, dy=-.04)

    # Peer cards: clean split-badge cards (left white ID | right amber difference), flush with D01 height
    px = cx + cw + 1.85
    pw = X1 - px
    id_tab = measure('`D02`', F, 'bold') + 1.55
    ph = 2.80
    p_step = (ch - ph) / 2
    assert pw - id_tab >= measure('before coupons', F, 'bold') + 1.4, pw
    for k, (did, diff) in enumerate(PEERS):
        yc = ya - p_step + k * p_step
        y0p = yc - ph / 2
        # Base amber card, white left ID tab, vertical divider, single crisp outer border
        s.rect(px, y0p, pw, ph, AMBER_PALE, None, r=.55)
        s.rect(px, y0p, id_tab, ph, WHITE, None, r=.55)
        s.rect(px + id_tab / 2, y0p, id_tab / 2, ph, WHITE, None)
        s.line(px + id_tab, y0p + .1, px + id_tab, y0p + ph - .1, AMBER_DIV, .20)
        s.rect(px, y0p, pw, ph, None, AMBER, .23, r=.55)
        text(px + id_tab / 2, yc, f'`{did}`', F, INK, 'bold', 'center')
        dy_diff = -.10 if 'p' in diff else -.03
        text(px + id_tab + .75, yc, diff, F, AMBER_DK, 'bold', dy=dy_diff)

    # Tokens of [CLS] q [SEP] text(m_i), A_i, Delta(m_i) [SEP]
    tok_w, tok_h, gin, spec = 2.22, 2.30, .44, 5.4
    t_y = YA + 15.20

    def group(n, center):
        w = n * tok_w + (n - 1) * gin
        return [center - w / 2 + i * (tok_w + gin) + tok_w / 2 for i in range(n)]

    q_c = group(3, bx + bw / 2 - .6)
    cls_c = q_c[0] - tok_w / 2 - .85 - spec / 2
    t_c = group(2, cx + cw * .25)
    sep1 = (q_c[-1] + t_c[0]) / 2
    a_c = group(2, cx + cw * .66)
    d_c = group(3, a_c[-1] + tok_w / 2 + 1.35 + (3 * tok_w + 2 * gin) / 2)
    sep2 = d_c[-1] + tok_w / 2 + .85 + spec / 2
    assert cls_c - spec / 2 >= X0 + 1.0, ('CLS left overflow', cls_c - spec / 2, X0)
    assert q_c[-1] + tok_w / 2 + .65 < sep1 - spec / 2 and sep1 + spec / 2 + .65 < t_c[0] - tok_w / 2, 'SEP1 squeezed'
    assert t_c[-1] + tok_w / 2 + .7 < a_c[0] - tok_w / 2, 'text/A overlap'
    assert a_c[-1] + tok_w / 2 + .7 < d_c[0] - tok_w / 2, 'A/Delta overlap'

    order = ([('cls', cls_c)] + [('q', c) for c in q_c] + [('sep', sep1)] + [('txt', c) for c in t_c]
             + [('A', c) for c in a_c] + [('D', c) for c in d_c] + [('sep', sep2)])
    for kind, c in order:
        if kind in ('cls', 'sep'):
            s.rect(c - spec / 2, t_y, spec, tok_h, SEG_COLOR[kind], SEG_DARK[kind], .18, r=.42)
            text(c, t_y + tok_h / 2, kind.upper(), SUB, WHITE, 'bold', 'center')
        else:
            s.rect(c - tok_w / 2, t_y, tok_w, tok_h, SEG_COLOR[kind], SEG_DARK[kind], .20, r=.38)

    lab_y = t_y + tok_h + 1.62
    for cs, nm, col, sz in ((q_c, '$q$', ACC_DK, MATH_F),
                            (t_c, 'text', TXT_DK, F),
                            (a_c, '$A_i$', ATTR_DK, MATH_F),
                            (d_c, '$\\Delta(m_i)$', AMBER_DK, MATH_F)):
        text((cs[0] + cs[-1]) / 2, lab_y, nm, sz, col, 'bold', 'center')

    # Coloured drop arrows into token groups
    qx_drop = (q_c[0] + q_c[-1]) / 2
    arrow([(qx_drop, ya + bh / 2 + .06), (qx_drop, t_y - .12)], ACC, sw=.28, length=.95)
    arrow([((t_c[0] + t_c[-1]) / 2, cy0 + ch + .06), ((t_c[0] + t_c[-1]) / 2, t_y - .12)], TXT, sw=.28, length=.95)
    arrow([((a_c[0] + a_c[-1]) / 2, cy0 + ch + .06), ((a_c[0] + a_c[-1]) / 2, t_y - .12)], ATTR, sw=.28, length=.95)
    p_bot = ya + p_step + ph / 2
    dmid = (d_c[0] + d_c[-1]) / 2
    arrow([(px + pw * .52, p_bot + .06), (px + pw * .52, p_bot + .68),
           (dmid, p_bot + .68), (dmid, t_y - .12)], AMBER, sw=.28, length=.92, radius=.40)
    assert lab_y + 1.15 < YA + HA

    # ================= (b) the cross-encoder at tensor level =================
    panel(YB, HB, '(b) Cross-encoder $\\theta_\\ell$')
    xs = [c for _, c in order]
    kinds = [k for k, _ in order]

    # Outer plate: stacked 3-seed back-plates shifted right & DOWN so (b) title above stays completely clear
    px0, px1 = X0 + .6, X1 - 1.3
    py0 = YB + 4.10
    y_x = py0 + .90
    ey0 = y_x + 3.15 + 1.30
    ya_row = ey0 + 6.95
    yb_row = ya_row + 9.75
    ey1 = yb_row + 3.40
    y_h = ey1 + 1.30
    hc = y_h + 3.15 + 2.55
    py1 = hc + 2.35

    s.rect(px0 + 1.10, py0 + .80, px1 - px0, py1 - py0, '#DFE6F0', '#8695AA', .18, r=.8)
    s.rect(px0 + .55, py0 + .40, px1 - px0, py1 - py0, '#ECF0F6', '#6E7F94', .20, r=.8)
    s.rect(px0, py0, px1 - px0, py1 - py0, WHITE, PLATE_EDGE, .28, r=.8)

    # Token columns continue uniformly from Panel (a) into X^(0)
    for c, k in zip(xs, kinds):
        s.line(c, YB + 3.68, c, y_x, tint(SEG_COLOR[k], .25), .22)

    def slab(y0, label, sub=None, ring_cls=False):
        """n x 768 tensor: 3 vivid cells per token column, with a crisp 3D back face."""
        hcell, n_c, wcol, dep = 1.05, 3, 1.92, .58
        xa, xb = xs[0] - spec / 2, xs[-1] + spec / 2
        s.rect(xa + dep, y0 - dep, xb - xa, n_c * hcell, '#DCE3EE', '#788596', .18, r=.32)
        s.rect(xa, y0, xb - xa, n_c * hcell, WHITE, BOX_EDGE, .22, r=.32)
        for c, k in zip(xs, kinds):
            base = SEG_COLOR[k]
            for j_ in range(n_c):
                s.rect(c - wcol / 2, y0 + j_ * hcell, wcol, hcell,
                       tint(base, .04 + .17 * j_), WHITE, .10)
        if ring_cls:
            s.rect(xs[0] - wcol / 2 - .40, y0 - .40, wcol + .80, n_c * hcell + .80,
                   None, INK, .34, r=.35)
        lx = xb + dep + 1.5
        assert lx + measure(label, MATH_F) < px1 - .5, (lx, measure(label, MATH_F), px1)
        text(lx, y0 + (.62 if sub else 1.58), label, MATH_F, INK)
        if sub:
            text(lx, y0 + 2.60, sub, SUB, SUB_INK)
        return y0 + n_c * hcell

    def op_circle(x, y, sym, r=1.0, edge=INK):
        s.circle(x, y, r, WHITE, edge, .24)
        d = .52 * r
        if sym == '+':
            s.line(x - d, y, x + d, y, edge, .25)
            s.line(x, y - d, x, y + d, edge, .25)
        else:
            k = .74 * d
            s.line(x - k, y - k, x + k, y + k, edge, .25)
            s.line(x - k, y + k, x + k, y - k, edge, .25)

    def ln_box(x0, y, w=4.6, h=2.45):
        s.rect(x0, y - h / 2, w, h, '#E1E8F2', BOX_EDGE, .22, r=.5)
        text(x0 + w / 2, y, 'LN', SUB, INK, 'bold', 'center')

    slab(y_x, '$X^{(0)} \\in \\mathbb{R}^{n \\times 768}$', 'token + position')

    # Encoder layer, repeated 12 times
    ex0, ex1 = px0 + .9, px1 - .9
    s.rect(ex0, ey0, ex1 - ex0, ey1 - ey0, '#F1F5FC', ACC, .26, r=.6)
    text(ex1 - .9, ey0 + 1.55, 'Transformer layer $\\times 12$', F, ACC_DK, 'bold', 'right')

    xin = xs[0] - 1.1
    assert xin > ex0 + 1.0, (xin, ex0)
    arrow([(xin, y_x + 3.15 + .1), (xin, ya_row - .12)], CONN, .25, length=.85)

    # Row A: multi-head self-attention (generous top clearance for Q/K/V/W^O labels)
    qx = (xin + 1.65, xin + 4.1, xin + 6.55)
    mw_, mh_ = 1.95, 4.9
    s.line(xin, ya_row, qx[2] + .2, ya_row, CONN, .25)
    for x_, lab, col in zip(qx, ('$Q$', '$K$', '$V$'), ('#193763', '#2B5B9E', '#487BBF')):
        s.rect(x_, ya_row - mh_ / 2, mw_, mh_, col, ACC_DK, .18, r=.28)
        text(x_ + mw_ / 2, ya_row - mh_ / 2 - 1.55, lab, F, ACC_DK, 'bold', 'center')

    hx0 = qx[2] + mw_ + 2.55
    n = len(xs)
    hm = 9.36
    cell = hm / n
    hy0 = ya_row - hm / 2
    arrow([(qx[2] + mw_ + .08, ya_row), (hx0 - .95, ya_row)], CONN, .25, length=.82)

    # Attention matrix: bold segment axes + vivid cross-attention blocks
    for r_, kr in enumerate(kinds):
        for c_, kc in enumerate(kinds):
            if kr == 'q' and kc in ('txt', 'A', 'D'):
                col = tint(SEG_COLOR[kc], .16)
            elif r_ == 0:
                col = tint(ACC, .50)
            elif r_ == c_:
                col = '#A2B0C0'
            else:
                col = '#DFE5EE'
            s.rect(hx0 + c_ * cell, hy0 + r_ * cell, cell, cell, col, WHITE, .06)
    for c_, kc in enumerate(kinds):
        col = SEG_COLOR[kc]
        s.rect(hx0 + c_ * cell, hy0 - .76, cell, .60, col, WHITE, .05)
        s.rect(hx0 - .76, hy0 + c_ * cell, .60, cell, col, WHITE, .05)
    qr = [i_ for i_, k in enumerate(kinds) if k == 'q']
    for kc, col in (('txt', TXT_DK), ('A', ATTR_DK), ('D', AMBER_DK)):
        cc = [i_ for i_, k in enumerate(kinds) if k == kc]
        s.rect(hx0 + cc[0] * cell, hy0 + qr[0] * cell, len(cc) * cell, len(qr) * cell, None, col, .36)
    s.rect(hx0, hy0, n * cell, n * cell, None, BOX_EDGE, .20)

    ox = hx0 + n * cell + 2.05
    arrow([(hx0 + n * cell + .08, ya_row), (ox - 1.05, ya_row)], CONN, .25, length=.80)
    op_circle(ox, ya_row, 'x', r=1.0, edge=ACC_DK)

    vx = qx[2] + mw_ / 2
    arrow([(vx, ya_row + mh_ / 2), (vx, ya_row + hm / 2 + .80),
           (ox, ya_row + hm / 2 + .80), (ox, ya_row + 1.05)], '#2B5B9E', .24, length=.82, radius=.4)

    wox = ox + 2.15
    arrow([(ox + 1.02, ya_row), (wox - .08, ya_row)], CONN, .25, length=.78)
    s.rect(wox, ya_row - mh_ / 2, 2.05, mh_, '#3364A6', ACC_DK, .18, r=.28)
    text(wox + 1.025, ya_row - mh_ / 2 - 1.55, '$W^O$', F, ACC_DK, 'bold', 'center')

    p1x = wox + 2.05 + 2.2
    arrow([(wox + 2.05 + .08, ya_row), (p1x - 1.05, ya_row)], CONN, .25, length=.80)
    op_circle(p1x, ya_row, '+', r=1.0, edge=INK)

    res_y = ey0 + .68
    s.circle(xin, res_y + .85, .28, INK)
    arrow([(xin, res_y + .85), (xin, res_y), (p1x, res_y), (p1x, ya_row - 1.05)], INK, .22, length=.80, radius=.4)

    ln1 = p1x + 2.0
    arrow([(p1x + 1.02, ya_row), (ln1 - .08, ya_row)], CONN, .25, length=.78)
    ln_box(ln1, ya_row)
    a_end = ln1 + 4.6

    # Row B: position-wise feed-forward, flowing back to the left
    bx_r = a_end + 1.45
    arrow([(a_end + .08, ya_row), (bx_r, ya_row), (bx_r, yb_row - .1)], CONN, .25, length=.82, radius=.45)

    w1r, w1l = bx_r - .6, bx_r - 6.6
    s.poly([(w1r, yb_row - 1.22), (w1r, yb_row + 1.22), (w1l, yb_row + 2.65), (w1l, yb_row - 2.65)],
           '#BCCEE8', ACC, .23)
    text((w1r + w1l) / 2 - .35, yb_row, '$W_1$', F, ACC_DK, 'bold', 'center', dy=-.12)

    gw = measure('GELU', SUB, 'bold') + 1.35
    gx1 = w1l - .85
    gx0 = gx1 - gw
    s.rect(gx0, yb_row - 1.2, gw, 2.4, WHITE, ACC, .23, r=.5)
    text((gx0 + gx1) / 2, yb_row, 'GELU', SUB, ACC_DK, 'bold', 'center')

    w2r, w2l = gx0 - .85, gx0 - 6.85
    s.poly([(w2r, yb_row - 2.65), (w2r, yb_row + 2.65), (w2l, yb_row + 1.22), (w2l, yb_row - 1.22)],
           '#BCCEE8', ACC, .23)
    text((w2r + w2l) / 2 + .35, yb_row, '$W_2$', F, ACC_DK, 'bold', 'center', dy=-.12)

    p2x = w2l - 2.2
    arrow([(w2l - .08, yb_row), (p2x + 1.05, yb_row)], CONN, .25, length=.80)
    op_circle(p2x, yb_row, '+', r=1.0, edge=INK)

    res2 = ya_row + hm / 2 + 1.65
    s.circle(bx_r, res2, .28, INK)
    arrow([(bx_r, res2), (p2x, res2), (p2x, yb_row - 1.05)], INK, .22, length=.80, radius=.4)

    ln2 = p2x - 2.0 - 4.6
    arrow([(p2x - 1.02, yb_row), (ln2 + 4.6 + .08, yb_row)], CONN, .25, length=.78)
    ln_box(ln2, yb_row)
    assert ln2 > xin + 1.2, ('row B runs into the input lane', ln2, xin)

    # Right side names each row with dark, legible ink
    ax = bx_r + 1.65
    avail = ex1 - .75 - ax
    text(ax, ya_row - 2.95, 'Multi-head self-attention', F, ACC_DK, 'bold', width=avail)
    text(ax, ya_row + .45, '$\\mathrm{softmax}(QK^{\\top}\\!/\\sqrt{d_k})\\,V$', F, INK, width=avail)
    text(ax, ya_row + 3.30, '12 heads, $d_k$ = 64', SUB, SUB_INK, width=avail)
    text(ax, yb_row - 1.40, 'Feed-forward', F, ACC_DK, 'bold', width=avail)
    text(ax, yb_row + 1.40, '768 → 3072 → 768', SUB, SUB_INK, width=avail)

    # Out of the 12 layers: H^(12), then the head on h_[CLS]
    arrow([(ln2, yb_row), (xin, yb_row), (xin, y_h - .12)], CONN, .25, length=.85, radius=.45)
    slab(y_h, '$H^{(12)} \\in \\mathbb{R}^{n \\times 768}$', None, ring_cls=True)

    # Classification head row: taller boxes (3.15 mm) and raised baselines for full subscript clearance
    cls_x = xs[0]
    hh = 3.15
    arrow([(cls_x, y_h + 3.15 + .42), (cls_x, hc - hh / 2 - .08)], INK, .27, length=.82)

    hx = px0 + 1.0
    dots_w = 4 * 1.12 + .7
    h_lbl_w = measure('$h_{[\\mathrm{CLS}]}$', MATH_F)
    pill_w = dots_w + h_lbl_w + 1.45
    s.rect(hx, hc - hh / 2, pill_w, hh, WHITE, INK, .24, r=1.55)
    for i in range(4):
        s.circle(hx + .95 + i * 1.10, hc, .48, (ACC_DK, ACC, ATTR, '#5A8CC8')[i])
    text(hx + dots_w + .35, hc, '$h_{[\\mathrm{CLS}]}$', MATH_F, INK, dy=-.28)

    x = hx + pill_w
    arrow([(x + .08, hc), (x + 2.05, hc)], ACC, .26, length=.80)
    x += 2.15
    wp_w = measure('$W_p$', MATH_F, 'bold') + measure('tanh', SUB, 'bold') + 2.65
    s.rect(x, hc - hh / 2, wp_w, hh, '#C2D3EC', ACC, .23, r=.5)
    w_wp = text(x + .80, hc, '$W_p$', MATH_F, ACC_DK, 'bold', dy=-.28)
    s.line(x + .80 + w_wp + .52, hc - 1.05, x + .80 + w_wp + .52, hc + 1.05, '#7894BD', .18)
    text(x + .80 + w_wp + 1.0, hc, 'tanh', SUB, SUB_INK, 'bold', dy=-.04)

    x += wp_w
    arrow([(x + .08, hc), (x + 2.05, hc)], ACC, .26, length=.80)
    x += 2.15
    wo_w = measure('$w_o$', MATH_F, 'bold') + 1.8
    s.rect(x, hc - hh / 2, wo_w, hh, '#C2D3EC', ACC, .23, r=.5)
    text(x + wo_w / 2, hc, '$w_o$', MATH_F, ACC_DK, 'bold', 'center', dy=-.18)

    x += wo_w
    arrow([(x + .08, hc), (x + 2.05, hc)], ACC, .26, length=.80)
    x += 2.15
    z_w = measure('$z_{\\theta_\\ell}$', MATH_F) + 1.85
    s.rect(x, hc - hh / 2, z_w, hh, '#EDF3FB', ACC, .23, r=1.55)
    text(x + z_w / 2, hc, '$z_{\\theta_\\ell}$', MATH_F, ACC_DK, 'bold', 'center', dy=-.28)

    x += z_w
    arrow([(x + .08, hc), (x + 2.05, hc)], ACC, .26, length=.80)
    sgx = x + 2.15 + 1.50
    s.circle(sgx, hc, 1.50, ACC, ACC_DK, .20)
    text(sgx, hc, '$\\sigma$', MATH_F, WHITE, 'bold', 'center', dy=-.04)

    # 3-seeds badge on the right of the seed plate
    seed_lab = '$\\times 3$ seeds ($\\ell = 1, 2, 3$)'
    seed_w = measure(seed_lab, SUB, 'bold') + 1.6
    seed_x = px1 - .9 - seed_w
    assert sgx + 1.50 + .85 < seed_x, ('head runs into seed badge', sgx + 1.50, seed_x)
    s.rect(seed_x, hc - 1.40, seed_w, 2.80, ACC_PALE, NAVY_EDGE, .20, r=.5)
    text(seed_x + seed_w / 2, hc, seed_lab, SUB, ACC_DK, 'bold', 'center', dy=-.06)

    # The three seeds are averaged; every recalled candidate gets its own pass
    chips = (('D07', 0.0, 'cos top-1'), ('D01', 1.0, None), ('D02', 1.0, None), ('+5', 0.0, None))
    gap = 1.2
    wide = measure('`D07`', F, 'bold') + .55 + measure('cos top-1', SUB, 'bold') + .75 + measure('0.00', F, 'bold') + 1.5
    cw_ = (X1 - X0 - 3 * gap - wide) / 3
    widths = (wide, cw_, cw_, cw_)
    y_m = py1 + 2.85
    y_c = py1 + 6.75
    d01_c = X0 + wide + gap + cw_ / 2
    mlab = 'mean over $\\ell$'
    mw = measure(mlab, F, 'bold') + 1.7
    arrow([(sgx, hc + 1.50 + .06), (sgx, y_m), (d01_c + mw / 2 + .1, y_m)], ACC, .27, length=.90, radius=.45)
    s.rect(d01_c - mw / 2, y_m - 1.28, mw, 2.56, ACC_PALE, ACC, .23, r=.5)
    text(d01_c, y_m, mlab, F, ACC_DK, 'bold', 'center', dy=-.04)
    arrow([(d01_c, y_m + 1.28 + .05), (d01_c, y_c - 1.5 - .08)], ACC, .27, length=.82)

    pair_note = 'each $m_i \\in \\mathcal{S}_k$ with its own pair'
    assert X1 - measure(pair_note, SUB) > max(sgx + 1.0, d01_c + mw / 2 + 1.0)
    text(X1, y_m + .05, pair_note, SUB, SUB_INK, align='right', dy=-.06)

    x0 = X0 - gap
    for k, (did, p, tag) in enumerate(chips):
        x0 += gap + (widths[k - 1] if k else 0)
        cw_ = widths[k]
        wrong = tag is not None
        hit = p >= .5
        fill = ACC if did == 'D01' else (RED_PALE if wrong else (ACC_PALE if hit else '#EEF1F5'))
        edge = RED if wrong else (ACC if hit else CARD_EDGE)
        sw = .26 if (wrong or hit) else .21
        s.rect(x0, y_c - 1.5, cw_, 3.0, fill, edge, sw, r=.6)
        ink = WHITE if did == 'D01' else (RED if wrong else (ACC_DK if hit else INK))
        lab = f'`{did}`' if did.startswith('D') else did
        e = x0 + .75 + text(x0 + .75, y_c, lab, F, ink, 'bold')
        if tag:
            text(e + .5, y_c, tag, SUB, RED, 'bold', dy=-.08)
        text(x0 + cw_ - .75, y_c, f'{p:.2f}', F, ink, 'bold' if (hit or wrong) else 'sans', 'right')
    assert y_c + 1.5 + .30 < YB + HB, ('(b) overflows', y_c + 1.5, YB + HB)


if __name__ == '__main__':
    for path in style.build(sys.modules[__name__]):
        print(path)
