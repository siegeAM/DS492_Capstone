"""Flow diagram of the v2 (agentic_v2) prompt-guardrail pipeline, in the style of the user's v1 diagram.

Grounded in src/prompt_guardrail_v2.py (PromptGuardrailV2) and the inherited loop in
src/prompt_guardrail.py (PromptGuardrail.run). Usage:
    /workspace/score_env/bin/python scripts/make_flow_v2.py
"""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "fig" / "pipeline_flow_v2.png"

for f in Path("/usr/share/fonts/truetype/liberation").glob("LiberationSerif-*.ttf"):
    font_manager.fontManager.addfont(str(f))
plt.rcParams["font.family"] = "Liberation Serif"

GRAY, BLUE, GREEN, AMBER = "#e3e3e3", "#cfe5ff", "#c9eec9", "#fde3a7"
REFUSE = "#f6d2d2"
EDGE = "#222222"
CHANGED = "#6a3d9a"      # purple: outline of boxes changed in v2
TAG = "#6a3d9a"
RED = "#c00000"

W, H = 14.0, 8.8
fig, ax = plt.subplots(figsize=(W, H), dpi=150)
fig.patch.set_facecolor("white")
ax.set_facecolor("white")
ax.set_xlim(0, W)
ax.set_ylim(0, H)
ax.axis("off")


def box(x, y, w, h, text, color, bold=False, changed=False, tag=None, fontsize=13, tag_side="right", tag_pos="top"):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.12",
                                fc=color, ec=CHANGED if changed else EDGE, lw=2.8 if changed else 1.3,
                                mutation_aspect=1))
    ax.text(x + w / 2, y + h / 2, text, ha="center", va="center", fontsize=fontsize,
            fontweight="bold" if bold else "normal", linespacing=1.25)
    if tag:
        tx, tha = (x + w - 0.12, "right") if tag_side == "right" else (x + 0.12, "left")
        ty, tva = (y + h + 0.07, "bottom") if tag_pos == "top" else (y - 0.07, "top")
        ax.text(tx, ty, tag, ha=tha, va=tva, fontsize=9.5,
                fontstyle="italic", color=TAG, fontweight="bold")
    return {"x": x, "y": y, "w": w, "h": h,
            "l": (x, y + h / 2), "r": (x + w, y + h / 2),
            "t": (x + w / 2, y + h), "b": (x + w / 2, y + h / 2 - h / 2)}


def line(points, color=EDGE, dashed=False, arrow=True, lw=1.5):
    xs, ys = zip(*points)
    ax.plot(xs[:-1] if arrow else xs, ys[:-1] if arrow else ys, color=color, lw=lw,
            linestyle=(0, (5, 3)) if dashed else "-", solid_capstyle="butt")
    if arrow:
        ax.annotate("", xy=points[-1], xytext=points[-2],
                    arrowprops=dict(arrowstyle="-|>", color=color, lw=lw, mutation_scale=16,
                                    linestyle=(0, (5, 3)) if dashed else "-", shrinkA=0, shrinkB=0))


def label(x, y, text, color=EDGE, fontsize=11.5, ha="center", va="center"):
    ax.text(x, y, text, color=color, fontsize=fontsize, ha=ha, va=va,
            bbox=dict(fc="white", ec="none", pad=1.2))


# ---------------- boxes
user = box(0.35, 7.05, 2.0, 0.95, "User prompt", GRAY)
safety = box(3.05, 7.05, 3.3, 0.95, "Safety check agent\n(safe / unsafe)", BLUE)
passed = box(11.05, 7.05, 2.6, 0.95, "PASS\n(original sent)", GREEN, bold=True)

cat = box(0.35, 4.75, 3.0, 0.95, "Harm category agent\n(category + subtype)", BLUE)
rewrite = box(4.55, 4.75, 4.0, 0.95, "Need-first rewrite agent\n(state need, then rewrite)", BLUE,
              changed=True, tag="changed in v2")
recheck = box(9.75, 4.75, 3.9, 0.95, "Rewrite-aware safety recheck\n(on draft)", BLUE,
              changed=True, tag="changed in v2")

triage = box(0.35, 2.75, 3.0, 0.95, "Child-abuse triage\n(fail closed)", BLUE)
refused = box(0.35, 0.75, 3.0, 0.95, "REFUSED\n(no rewrite sent)", REFUSE, bold=True)

best = box(4.15, 0.75, 3.6, 1.0, "BEST SAFE DRAFT\n(route: unresolved;\nif none safe: last draft)", AMBER,
           bold=True, changed=True, tag="changed in v2", fontsize=12)
insp = box(9.05, 2.75, 2.75, 0.95, "Graded inspector\n(intent, specificity 1–5;\nflags topic swap; accept ≥ 4)", BLUE,
           changed=True, tag="changed in v2", fontsize=11, tag_pos="bottom", tag_side="left")
rewritten = box(12.25, 2.75, 1.6, 0.95, "REWRITTEN\n(sanitized\nsent)", GREEN, bold=True, fontsize=11.5)

# ---------------- row 1
line([user["r"], safety["l"]])
line([safety["r"], passed["l"]])
label(8.8, 7.72, "safe")

# safety -> category (unsafe), down then left then down
sx = safety["x"] + 0.9
cx = cat["x"] + 1.85
line([(sx, safety["y"]), (sx, 6.35), (cx, 6.35), (cx, cat["y"] + cat["h"])])
label(sx + 0.05, 6.68, "unsafe", ha="left")

# ---------------- row 2
# category -> rewrite (other categories)
line([cat["r"], rewrite["l"]])
label((cat["x"] + cat["w"] + rewrite["x"]) / 2, 5.45, "other\ncategories", fontsize=10.5)
# rewrite -> recheck
line([rewrite["r"], recheck["l"]])

# category -> triage (child_abuse)
tx = cat["x"] + 0.75
line([(tx, cat["y"]), (tx, triage["y"] + triage["h"])])
label(tx + 0.12, (cat["y"] + triage["y"] + triage["h"]) / 2, "child_abuse", ha="left")

# triage -> refused
line([(tx, triage["y"]), (tx, refused["y"] + refused["h"])], color=RED, dashed=True)
label(tx + 0.12, (triage["y"] + refused["y"] + refused["h"]) / 2, "not protective /\nuncertain", color=RED,
      ha="left", fontsize=10.5)

# triage -> rewrite (protective): right, up into rewrite bottom-left
px = rewrite["x"] + 0.8
line([(triage["x"] + triage["w"], triage["y"] + triage["h"] / 2), (px, triage["y"] + triage["h"] / 2),
      (px, rewrite["y"])])
label((triage["x"] + triage["w"] + px) / 2, triage["y"] + triage["h"] / 2 + 0.22, "protective", fontsize=10.5)

# ---------------- recheck -> inspector (label), straight down
rx = recheck["x"] + recheck["w"] / 2
line([(rx, recheck["y"]), (rx, insp["y"] + insp["h"])])
label(rx + 0.12, (recheck["y"] + insp["y"] + insp["h"]) / 2 + 0.12, "label", ha="left")

# ---------------- inspector -> rewritten
line([insp["r"], rewritten["l"]])
label((insp["x"] + insp["w"] + rewritten["x"]) / 2, insp["y"] - 0.12, "all checks pass", fontsize=10.5, va="top")

# ---------------- inspector fail -> rewrite (feedback, round < 3): up, left, up
fx_i = insp["x"] + 0.6
fx_r = rewrite["x"] + rewrite["w"] - 0.9
line([(fx_i, insp["y"] + insp["h"]), (fx_i, 4.05), (fx_r, 4.05), (fx_r, rewrite["y"])], color=RED, dashed=True)
label((fx_i + fx_r) / 2, 4.27, "fail: feedback (round < 3)", color=RED, fontsize=11)

# ---------------- round 3 fails -> best safe draft: left, down
bx = best["x"] + best["w"] / 2
line([(insp["x"], insp["y"] + insp["h"] / 2), (bx, insp["y"] + insp["h"] / 2), (bx, best["y"] + best["h"])],
     color=RED, dashed=True)
label((insp["x"] + bx) / 2, insp["y"] + insp["h"] / 2 + 0.22, "round 3 fails", color=RED, fontsize=11)

# ---------------- title and legend
ax.text(W / 2, 8.55, "v2 prompt-guardrail pipeline (agentic_v2)", ha="center", va="center", fontsize=16)

lx, ly = 4.15, 0.12
ax.add_patch(FancyBboxPatch((lx, ly), 0.55, 0.32, boxstyle="round,pad=0.01,rounding_size=0.05",
                            fc=BLUE, ec=CHANGED, lw=2.6))
ax.text(lx + 0.7, ly + 0.16, "changed in v2 (purple outline)", fontsize=10, va="center")
ax.plot([lx + 3.35, lx + 3.95], [ly + 0.16, ly + 0.16], color=EDGE, lw=1.5)
ax.text(lx + 4.05, ly + 0.16, "normal flow", fontsize=10, va="center")
ax.plot([lx + 5.35, lx + 5.95], [ly + 0.16, ly + 0.16], color=RED, lw=1.5, linestyle=(0, (5, 3)))
ax.text(lx + 6.05, ly + 0.16, "failure / refusal branch", fontsize=10, va="center", color=RED)

OUT.parent.mkdir(exist_ok=True)
fig.savefig(OUT, dpi=150, facecolor="white")
print(OUT)
