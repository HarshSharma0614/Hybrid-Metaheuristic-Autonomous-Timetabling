"""
avatars.py - unique anime-style default avatars, drawn as SVG by code.

Every teacher gets a deterministic avatar built from their id: skin tone, hair
style, hair colour, eye colour, outfit colour (and sometimes glasses / a beard).
The traits are read from the id as digits of a mixed-radix number after multiplying
by a prime, so two different teachers of the same gender never share the same
combination (up to several thousand teachers).

No image files are needed and nothing is downloaded - the SVG is generated on request
by routes/media.py.
"""

SKINS = ["#ffe0cc", "#f6c9a6", "#e2a779", "#b9794d"]
HAIR_COLORS = ["#1f1a2e", "#4a2c1a", "#7a4a2b", "#a33b2a", "#c9ccd8", "#27407a",
               "#6b3fa0", "#1b8a8f", "#e6b84a"]
EYE_COLORS = [("#2e7bff", "#9fd0ff"), ("#1fa97a", "#a6f0cf"), ("#9a4bd8", "#e0b8ff"),
              ("#e0663a", "#ffc9a8"), ("#b8862b", "#ffe49a"), ("#d6407f", "#ffb3d1")]
OUTFITS = [("#2d3a8c", "#ffffff"), ("#7a1f3d", "#ffffff"), ("#1c6b5a", "#f4f1e6"),
           ("#3b3b4f", "#ffd24d"), ("#5b2d8c", "#ffffff"), ("#b34a1f", "#fff3e0"),
           ("#16587a", "#e8f6ff"), ("#444b57", "#ff8fb1")]
BACKGROUNDS = [("#ffd6e8", "#c9b8ff"), ("#c8f1ff", "#b9c4ff"), ("#d4f7c9", "#9fe3d8"),
               ("#ffe9b8", "#ffc2a8"), ("#e2d4ff", "#a8d4ff"), ("#ffd1d1", "#ffc9f0")]

RADIX = [9, 6, 6, 8, 4, 6]          # hair colour, hair style, eye colour, outfit, skin, background
PRODUCT = 1
for _n in RADIX:
    PRODUCT *= _n
_STRIDE = 7919                      # a prime that shares no factor with PRODUCT


def traits_for(teacher_id, gender="F"):
    """The (repeatable) look of one teacher."""
    n = (int(teacher_id) * _STRIDE + 11) % PRODUCT
    digits = []
    for base in RADIX:
        digits.append(n % base)
        n //= base
    hair_color, hair_style, eye, outfit, skin, bg = digits
    tid = int(teacher_id)
    return {
        "gender": "M" if gender == "M" else "F",
        "hair_color": HAIR_COLORS[hair_color], "hair_style": hair_style,
        "eye": EYE_COLORS[eye], "outfit": OUTFITS[outfit], "skin": SKINS[skin],
        "bg": BACKGROUNDS[bg],
        "glasses": (tid * 5 + 2) % 4 == 0,
        "beard": gender == "M" and (tid * 3 + 1) % 5 == 0,
        "blush": "#ff8fa3",
    }


def _darken(hex_color, factor=0.72):
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "#%02x%02x%02x" % (int(r * factor), int(g * factor), int(b * factor))


def _lighten(hex_color, amount=0.35):
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "#%02x%02x%02x" % tuple(int(c + (255 - c) * amount) for c in (r, g, b))


# ---- hair: each style returns (behind-the-head svg, in-front-of-the-face svg) ----
def _hair_female(style, c):
    dark, light = _darken(c), _lighten(c, 0.3)
    fringe = (f'<path d="M57 92 C50 40 150 40 143 92 C139 78 131 68 120 64 C113 78 98 86 80 82 '
              f'C70 84 62 88 57 92 Z" fill="{c}"/>'
              f'<path d="M80 82 C92 70 106 56 120 64 C112 70 100 76 80 82 Z" fill="{light}" opacity=".55"/>')
    sides = (f'<path d="M58 90 C54 112 58 132 52 156 L66 152 C68 132 70 108 70 90 Z" fill="{c}"/>'
             f'<path d="M142 90 C146 112 142 132 148 156 L134 152 C132 132 130 108 130 90 Z" fill="{c}"/>')
    if style == 0:      # long straight
        back = f'<path d="M50 92 C42 34 158 34 150 92 L160 176 L40 176 Z" fill="{dark}"/>'
        return back, fringe + sides
    if style == 1:      # bob with straight bangs
        back = f'<path d="M52 98 C46 36 154 36 148 98 L146 134 C130 144 70 144 54 134 Z" fill="{dark}"/>'
        bangs = (f'<path d="M56 92 C52 40 148 40 144 92 L138 80 L128 92 L116 74 L104 90 L92 74 L80 92 L70 78 Z" fill="{c}"/>'
                 f'<path d="M58 90 L56 132 L68 128 L70 92 Z" fill="{c}"/><path d="M142 90 L144 132 L132 128 L130 92 Z" fill="{c}"/>')
        return back, bangs
    if style == 2:      # side ponytail
        back = (f'<path d="M132 66 C176 58 186 120 160 166 C160 138 150 116 132 104 Z" fill="{dark}"/>'
                f'<path d="M52 92 C46 38 154 38 148 92 Z" fill="{dark}"/>')
        tie = '<rect x="128" y="66" width="10" height="14" rx="4" fill="#ff5c8a"/>'
        return back, fringe + tie
    if style == 3:      # twin tails
        back = (f'<path d="M58 70 C20 66 14 130 34 172 C40 140 52 118 62 104 Z" fill="{dark}"/>'
                f'<path d="M142 70 C180 66 186 130 166 172 C160 140 148 118 138 104 Z" fill="{dark}"/>'
                f'<path d="M52 92 C46 38 154 38 148 92 Z" fill="{dark}"/>')
        ties = ('<circle cx="58" cy="72" r="6" fill="#ff5c8a"/><circle cx="142" cy="72" r="6" fill="#ff5c8a"/>')
        return back, fringe + ties
    if style == 4:      # bun
        back = f'<circle cx="100" cy="36" r="19" fill="{dark}"/><path d="M52 92 C46 38 154 38 148 92 Z" fill="{dark}"/>'
        bun_tie = '<rect x="88" y="48" width="24" height="6" rx="3" fill="#ffd24d"/>'
        return back, fringe + bun_tie
    # style 5: long wavy
    back = (f'<path d="M50 92 C40 32 160 32 150 92 C164 120 150 140 162 176 L40 176 '
            f'C52 140 36 120 50 92 Z" fill="{dark}"/>')
    waves = (f'<path d="M58 92 C48 116 62 130 50 156 C70 150 72 124 70 92 Z" fill="{c}"/>'
             f'<path d="M142 92 C152 116 138 130 150 156 C130 150 128 124 130 92 Z" fill="{c}"/>')
    return back, fringe + waves


def _hair_male(style, c):
    dark, light = _darken(c), _lighten(c, 0.3)
    if style == 0:      # spiky
        front = (f'<path d="M57 90 L54 58 L70 64 L72 38 L88 54 L100 30 L112 54 L128 38 L130 64 L146 58 L143 90 '
                 f'C138 72 126 64 112 66 C100 72 86 68 74 70 C66 72 61 80 57 90 Z" fill="{c}"/>')
        return f'<path d="M56 90 C52 48 148 48 144 90 Z" fill="{dark}"/>', front
    if style == 1:      # neat side part
        front = (f'<path d="M57 92 C50 38 150 38 143 92 C140 76 132 66 118 62 C100 74 80 72 66 80 C61 83 58 87 57 92 Z" fill="{c}"/>'
                 f'<path d="M66 78 C84 70 104 66 118 62 C100 56 76 62 66 78 Z" fill="{light}" opacity=".5"/>')
        return f'<path d="M56 92 C52 48 148 48 144 92 Z" fill="{dark}"/>', front
    if style == 2:      # messy
        front = (f'<path d="M56 92 C48 46 70 36 84 46 C92 34 112 34 118 46 C134 36 152 50 144 92 C140 74 130 68 120 70 '
                 f'L112 82 L104 68 L92 82 L84 70 C72 70 62 78 56 92 Z" fill="{c}"/>')
        return f'<path d="M56 92 C52 50 148 50 144 92 Z" fill="{dark}"/>', front
    if style == 3:      # short crop
        front = (f'<path d="M58 88 C52 42 148 42 142 88 C136 72 124 66 100 66 C76 66 64 72 58 88 Z" fill="{c}"/>')
        return f'<path d="M56 90 C52 48 148 48 144 90 Z" fill="{dark}"/>', front
    if style == 4:      # shaggy, longer sides
        back = f'<path d="M52 96 C46 42 154 42 148 96 L150 130 L134 118 L66 118 L50 130 Z" fill="{dark}"/>'
        front = (f'<path d="M57 92 C50 40 150 40 143 92 C138 80 128 72 116 70 L106 84 L96 70 L84 84 L74 72 C66 76 60 84 57 92 Z" fill="{c}"/>'
                 f'<path d="M58 90 L54 122 L66 112 L70 92 Z" fill="{c}"/><path d="M142 90 L146 122 L134 112 L130 92 Z" fill="{c}"/>')
        return back, front
    # style 5: slicked back
    front = (f'<path d="M58 90 C50 36 150 36 142 90 C140 70 130 56 100 54 C70 56 60 70 58 90 Z" fill="{c}"/>'
             f'<path d="M72 58 C90 48 112 50 128 60 C110 54 88 54 72 58 Z" fill="{light}" opacity=".6"/>')
    return f'<path d="M56 90 C52 44 148 44 144 90 Z" fill="{dark}"/>', front


def _eye(cx, flip, iris, shine, lash):
    """One big anime eye centred at (cx, 100). flip = -1 for the left eye."""
    x = lambda dx: cx + dx * flip
    return (
        f'<ellipse cx="{cx}" cy="100" rx="12.5" ry="14.5" fill="#ffffff"/>'
        f'<ellipse cx="{cx}" cy="102" rx="9.6" ry="12.4" fill="{iris}"/>'
        f'<ellipse cx="{cx}" cy="106" rx="9.6" ry="7.5" fill="{shine}" opacity=".55"/>'
        f'<ellipse cx="{cx}" cy="102" rx="4.6" ry="6.4" fill="#14121f"/>'
        f'<circle cx="{x(-3.5)}" cy="96" r="3.6" fill="#ffffff"/>'
        f'<circle cx="{x(3.5)}" cy="107" r="1.8" fill="#ffffff"/>'
        f'<path d="M{x(-13.5)} 96 C{x(-9)} 84 {x(7)} 83 {x(13.5)} 93" fill="none" stroke="{lash}" stroke-width="3.4" stroke-linecap="round"/>'
        f'<path d="M{x(11)} 91.5 L{x(16)} 88" stroke="{lash}" stroke-width="2.6" stroke-linecap="round"/>'
    )


def build_svg(teacher_id, gender="F", size=None):
    t = traits_for(teacher_id, gender)
    skin, hair = t["skin"], t["hair_color"]
    skin_shadow = _darken(skin, 0.9)
    lash = _darken(hair, 0.45)
    iris, shine = t["eye"]
    suit, accent = t["outfit"]
    bg1, bg2 = t["bg"]
    if t["gender"] == "M":
        back, front = _hair_male(t["hair_style"] % 6, hair)
    else:
        back, front = _hair_female(t["hair_style"] % 6, hair)
    uid = f"a{int(teacher_id)}"

    glasses = ""
    if t["glasses"]:
        glasses = ('<g fill="none" stroke="#2b2b3a" stroke-width="2.4">'
                   '<rect x="66" y="86" width="32" height="28" rx="11" fill="#ffffff" fill-opacity=".14"/>'
                   '<rect x="102" y="86" width="32" height="28" rx="11" fill="#ffffff" fill-opacity=".14"/>'
                   '<path d="M98 98 L102 98"/><path d="M66 96 L58 92"/><path d="M134 96 L142 92"/></g>')
    beard = ""
    if t["beard"]:
        beard = (f'<path d="M72 124 C76 146 124 146 128 124 C120 132 112 134 100 134 C88 134 80 132 72 124 Z" '
                 f'fill="{_darken(hair, 0.8)}" opacity=".92"/>')

    size_attr = f' width="{size}" height="{size}"' if size else ""
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"{size_attr} role="img" aria-label="Teacher avatar">
<defs>
<linearGradient id="bg{uid}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{bg1}"/><stop offset="1" stop-color="{bg2}"/></linearGradient>
<clipPath id="clip{uid}"><rect width="200" height="200" rx="36"/></clipPath>
</defs>
<g clip-path="url(#clip{uid})">
<rect width="200" height="200" fill="url(#bg{uid})"/>
<circle cx="30" cy="34" r="22" fill="#ffffff" opacity=".28"/><circle cx="176" cy="150" r="30" fill="#ffffff" opacity=".18"/>
<path d="M150 22 l3 8 8 3 -8 3 -3 8 -3 -8 -8 -3 8 -3z" fill="#ffffff" opacity=".7"/>
{back}
<path d="M34 200 C38 160 66 150 100 150 C134 150 162 160 166 200 Z" fill="{suit}"/>
<path d="M82 150 L100 178 L118 150 Z" fill="{accent}"/>
<path d="M82 150 L92 154 L100 178 L84 172 Z" fill="{_darken(suit, 0.85)}" opacity=".5"/>
<rect x="88" y="128" width="24" height="26" rx="8" fill="{skin_shadow}"/>
<path d="M65 90 C65 52 135 52 135 90 C135 120 118 142 100 147 C82 142 65 120 65 90 Z" fill="{skin}"/>
<ellipse cx="62" cy="100" rx="5" ry="9" fill="{skin}"/><ellipse cx="138" cy="100" rx="5" ry="9" fill="{skin}"/>
{_eye(83, -1, iris, shine, lash)}{_eye(117, 1, iris, shine, lash)}
<path d="M72 80 C78 75 88 75 94 79" fill="none" stroke="{lash}" stroke-width="2.6" stroke-linecap="round"/>
<path d="M106 79 C112 75 122 75 128 80" fill="none" stroke="{lash}" stroke-width="2.6" stroke-linecap="round"/>
<ellipse cx="74" cy="118" rx="8" ry="4.4" fill="{t["blush"]}" opacity=".45"/><ellipse cx="126" cy="118" rx="8" ry="4.4" fill="{t["blush"]}" opacity=".45"/>
<path d="M99 113 L101 116" stroke="{skin_shadow}" stroke-width="2" stroke-linecap="round"/>
<path d="M91 127 C96 133 104 133 109 127" fill="none" stroke="#b34a5a" stroke-width="2.6" stroke-linecap="round"/>
{beard}{glasses}
{front}
</g>
</svg>'''
